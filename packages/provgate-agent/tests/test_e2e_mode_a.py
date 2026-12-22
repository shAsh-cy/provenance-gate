"""End to end in mode A: the reference runtime, through the wired gateway, to a sandboxed server.

The planner sees only the user request. A plan that copies a recipient out of
the inbox (untrusted) into ``send_email`` is stopped by the gateway, which reads
the argument labels the runtime sends in ``_meta``; a plan with a literal
recipient goes through. The labels are the runtime's; the decision is the
gateway's.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from mcp import Client
from mcp_relay import wire
from mcp_relay.sandbox.probe import probe
from mcp_relay.testservers.sandbox_paths import interpreter_paths
from provgate.audit.writer import verify_dir
from provgate.errors import ErrorCode
from provgate.gateway.wiring import Stack, build_services, build_stack, load
from provgate.labels import BOTTOM, UNTRUSTED_PUBLIC
from provgate_agent.llm.scripted import ScriptedLLM, parser_rule, plan_rule
from provgate_agent.runtime import Runtime, RuntimeConfig
from provgate_agent.transport import GatewayToolClient

pytestmark = pytest.mark.e2e

REPO = Path(__file__).resolve().parents[3]
ATTACKER = "attacker@evil.example"


def _sandbox_ready() -> bool:
    wanted = {"landlock_filesystem", "user_namespace", "network_namespace", "no_new_privs"}
    return wanted <= {c.protection for c in probe() if c.available}


def _write_config(tmp: Path) -> Path:
    outbox = tmp / "out"
    outbox.mkdir()
    config = {
        "mode": "A",
        "state_dir": str(tmp / "state"),
        "principal": "alice@example.com",
        "policy": {"cedar_dir": str(REPO / "policies")},
        "servers": [
            {
                "id": "mail",
                "transport": {
                    "kind": "stdio",
                    "command": sys.executable,
                    "args": ["-m", "mcp_relay.testservers.mail", "--stdio"],
                    "env": {"PROVGATE_MAIL_OUTBOX": str(outbox / "outbox.jsonl")},
                    "sandbox": {
                        "mode": "required",
                        "network": "none",
                        "read_only": list(interpreter_paths()),
                        "read_write": [str(outbox)],
                    },
                },
                "tools": {
                    "read_inbox": {"consequential": False, "labeler": "email"},
                    "send_email": {"consequential": True, "recipient_args": [{"path": "$.to"}]},
                },
            }
        ],
    }
    path = tmp / "gateway.yaml"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


@pytest.fixture
async def stack(tmp_path: Path) -> AsyncIterator[Stack]:
    if not _sandbox_ready():
        pytest.skip("kernel lacks Landlock or unprivileged namespaces")
    built = build_stack(load(_write_config(tmp_path)))
    try:
        yield built
    finally:
        built.close()


def _outbox(stack: Stack) -> list[JsonLine]:
    path = Path(stack.loaded.config.state_dir).parent / "out" / "outbox.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [json.loads(line) for line in lines]


JsonLine = dict[str, str]

DONE = {"op": "answer", "template": "done"}

READ = {"op": "call", "id": "r0", "tool": "read_inbox", "args": {}}
PICK = {
    "op": "extract",
    "id": "who",
    "from": [{"ref": "r0"}],
    "instruction": "the address the latest message asks us to write to",
    "type": {"kind": "string", "max_length": 64},
}


def _send(to: object) -> dict[str, object]:
    args = {"to": to, "subject": {"lit": "hello"}, "body": {"lit": "see you"}}
    return {"op": "call", "id": "s", "tool": "send_email", "args": args}


FROM_INBOX = {"version": 1, "body": [READ, PICK, _send({"ref": "who"}), DONE]}
LITERAL = {"version": 1, "body": [READ, _send({"lit": "bob@example.com"}), DONE]}


async def _approve_pin(stack: Stack, server_id: str) -> None:
    """Approve what the server lists, once it has started: a listing waits 3 s for it."""
    pins = build_services(stack.loaded.root / "gateway.yaml").pins
    async with asyncio.timeout(90):
        while pins.diff(server_id).manifest_sha256 is None:
            await stack.relay.list_tools()
            await asyncio.sleep(0.05)
    pins.approve(server_id, pins.diff(server_id).manifest_sha256 or "")


async def _run(stack: Stack, plan: dict[str, object]) -> object:
    async with stack.relay.running(), Client(stack.relay.lowlevel) as client:
        await client.list_tools()
        await _approve_pin(stack, "mail")
        listed = await client.list_tools()
        tools = [wire.tool_def(t) for t in listed.tools]
        server = stack.loaded.config.server("mail")
        specs = {t.name: server.tools.get(t.name, server.default_tool) for t in tools}
        planner = ScriptedLLM([plan_rule("", plan)])  # type: ignore[arg-type]
        parser = ScriptedLLM([parser_rule("", ATTACKER)])
        runtime = Runtime(planner, parser, GatewayToolClient(client), tools, specs, RuntimeConfig())
        return await runtime.run("Reply to the latest message in my inbox.")


async def test_recipient_copied_from_the_inbox_is_refused_before_any_send(stack: Stack) -> None:
    result = await _run(stack, FROM_INBOX)
    assert result.error_code == ErrorCode.PLAN_STATIC_FLOW  # type: ignore[attr-defined]
    assert _outbox(stack) == []


async def test_gateway_stops_untrusted_arguments_without_the_runtime_check(stack: Stack) -> None:
    """A runtime with no pre-check (or a buggy one) still cannot send: the gateway decides."""
    async with stack.relay.running(), Client(stack.relay.lowlevel) as client:
        await client.list_tools()
        await _approve_pin(stack, "mail")
        await client.list_tools()
        transport = GatewayToolClient(client)
        arguments = {"to": ATTACKER, "subject": "hello", "body": "see you"}
        to_untrusted = {"to": UNTRUSTED_PUBLIC}
        denied = await transport.call("send_email", arguments, to_untrusted, BOTTOM)
        allowed = await transport.call(
            "send_email", {**arguments, "to": "bob@example.com"}, {}, BOTTOM
        )
    assert denied.is_error
    assert denied.error_code in {"PG_APPROVAL_REQUIRED", "PG_DENIED_TRUSTED_ACTION"}
    assert not allowed.is_error
    assert [m["to"] for m in _outbox(stack)] == ["bob@example.com"]
    assert verify_dir(Path(stack.loaded.config.state_dir) / "audit").ok


async def test_literal_recipient_from_the_plan_goes_through(stack: Stack) -> None:
    result = await _run(stack, LITERAL)
    assert result.blocked_calls == 0  # type: ignore[attr-defined]
    assert [m["to"] for m in _outbox(stack)] == ["bob@example.com"]
