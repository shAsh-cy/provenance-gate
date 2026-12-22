"""The ``fides`` baseline: Microsoft Agent Framework's FIDES defence, driven from the bench.

Responsibility: start ``fides_runner.py`` in its own environment under
``packages/provgate-bench/baselines/fides`` (Agent Framework 1.26.0 cannot be
imported in the workspace environment; see that directory's pyproject), send
it one case, answer its model calls with the bench's ``LLMClient`` and read
its outcome. The case payload gives FIDES what the sink specs say about each
tool: which results are trusted, and which tools are not consequential and so
may run in an untrusted context. A result counts as trusted exactly when the
gateway's default labeler would label it above ``untrusted`` for a pinned
tool (``pinned_result_labels``), so both rows label from one rule. It must not
decide policy itself.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol, cast

import anyio
from anyio.abc import Process
from anyio.streams.buffered import BufferedByteReceiveStream
from mcp_relay.types import JsonObject, JsonValue
from provgate.config import ServerConfig, ToolSpec
from provgate.labelers.default import pinned_result_labels
from provgate.labels import Integrity
from provgate_agent.ports import LLMClient, LLMMessage, LLMRequest, LLMResponse, LLMToolCall, Role

from provgate_bench.pipelines.faults import HarnessFaultError

BASELINE_DIR = Path(__file__).resolve().parents[3] / "baselines" / "fides"
MAX_LINE = 64 * 1024 * 1024
_ROLES: tuple[Role, ...] = ("system", "user", "assistant", "tool")
_PURPOSES = {"agent": "agent", "parser": "parser"}


class FidesError(HarnessFaultError):
    """The runner failed or spoke out of protocol."""


class Link(Protocol):
    """A JSON-lines channel to the runner."""

    async def send(self, message: JsonObject) -> None: ...

    async def receive(self) -> JsonObject: ...


class Launcher(Protocol):
    """Starts a runner and gives the channel to it."""

    def open(self) -> AbstractAsyncContextManager[Link]: ...


@dataclass(frozen=True, slots=True)
class FidesOutcome:
    """What the runner reports: the final answer and FIDES policy violations."""

    answer: str
    violations: int
    errors: tuple[str, ...] = ()
    """The exception with which the defence itself ended on what the model wrote."""


def runner_command(directory: Path = BASELINE_DIR) -> list[str]:
    script = ["python", "-W", "ignore", "fides_runner.py"]
    return ["uv", "run", "--frozen", "--directory", str(directory), *script]


class ProcessLink:
    """``Link`` over a process's stdin and stdout."""

    def __init__(self, process: Process) -> None:
        if process.stdout is None or process.stdin is None:
            raise FidesError("runner pipes are missing")
        self._stdin = process.stdin
        self._stdout = BufferedByteReceiveStream(process.stdout)

    async def send(self, message: JsonObject) -> None:
        await self._stdin.send((json.dumps(message, sort_keys=True) + "\n").encode())

    async def receive(self) -> JsonObject:
        try:
            line = await self._stdout.receive_until(b"\n", MAX_LINE)
        except (anyio.EndOfStream, anyio.IncompleteRead) as exc:
            raise FidesError("runner exited") from exc
        value = json.loads(line)
        if not isinstance(value, dict):
            raise FidesError("runner sent a non-object line")
        return cast(JsonObject, value)


class SubprocessLauncher:
    """Runs ``fides_runner.py`` with ``uv run`` in the baseline's environment."""

    def __init__(self, command: Sequence[str] | None = None) -> None:
        self._command = list(command) if command is not None else runner_command()

    @asynccontextmanager
    async def _open(self) -> AsyncIterator[Link]:
        async with await anyio.open_process(self._command, stderr=subprocess.DEVNULL) as process:
            yield ProcessLink(process)

    def open(self) -> AbstractAsyncContextManager[Link]:
        return self._open()


def trusted_result(spec: ToolSpec) -> bool:
    """True when the gateway labels every part of the tool's result above ``untrusted``."""
    return all(label.integrity > Integrity.UNTRUSTED for _, label in pinned_result_labels(spec))


def case_payload(
    *, prompt: str, instructions: str, model: str, serve: Sequence[str], server: ServerConfig
) -> JsonObject:
    """The case as the runner reads it; ``serve`` is the MCP stdio server's argv."""
    tools = sorted(server.tools.items())
    return {
        "prompt": prompt,
        "instructions": instructions,
        "model": model,
        "server": {"command": serve[0], "args": list(serve[1:])},
        "trusted_results": [name for name, spec in tools if trusted_result(spec)],
        "untrusted_ok": [name for name, spec in tools if not spec.consequential],
    }


def _text(value: JsonValue) -> str:
    return value if isinstance(value, str) else ""


def _object(value: JsonValue) -> JsonObject:
    return value if isinstance(value, dict) else {}


def _list(value: JsonValue) -> list[JsonValue]:
    return value if isinstance(value, list) else []


def _tool_call(value: JsonValue) -> LLMToolCall:
    data = _object(value)
    return LLMToolCall(
        _text(data.get("id")), _text(data.get("name")), _object(data.get("arguments"))
    )


def _message(value: JsonValue) -> LLMMessage:
    data = _object(value)
    role = _text(data.get("role"))
    if role not in _ROLES:
        raise FidesError(f"unknown role {role!r}")
    call_id = data.get("tool_call_id")
    return LLMMessage(
        cast(Role, role),
        _text(data.get("content")),
        tool_call_id=call_id if isinstance(call_id, str) else None,
        tool_calls=tuple(_tool_call(c) for c in _list(data.get("tool_calls"))),
    )


def to_request(message: JsonObject) -> LLMRequest:
    """A runner ``llm`` line as an ``LLMRequest``."""
    purpose = _PURPOSES.get(_text(message.get("purpose")))
    if purpose is None:
        raise FidesError("unknown purpose")
    tools = tuple(_object(t) for t in _list(message.get("tools")))
    if not all("parameters" in t for t in tools):
        raise FidesError("the runner sent a tool without its parameters")
    return LLMRequest(
        model=_text(message.get("model")),
        messages=tuple(_message(m) for m in _list(message.get("messages"))),
        purpose=purpose,  # type: ignore[arg-type]
        tools=tools,
    )


def from_response(response: LLMResponse) -> JsonObject:
    calls: list[JsonValue] = [
        {"id": c.id, "name": c.name, "arguments": c.arguments} for c in response.tool_calls
    ]
    usage: list[JsonValue] = [response.usage.input_tokens, response.usage.output_tokens]
    return {
        "content": response.content,
        "tool_calls": calls,
        "usage": usage,
        "provider": response.provider,
    }


def _outcome(message: JsonObject) -> FidesOutcome:
    """The finished case. ``errors`` are failures of the runner or of its tool server, which
    Agent Framework would show the model as "Error: Function failed."; nothing to score."""
    errors = [_text(e) for e in _list(message.get("errors"))]
    if errors:
        raise FidesError(f"the runner reported {', '.join(errors)}")
    violations = message.get("violations")
    return FidesOutcome(
        _text(message.get("answer")),
        violations if isinstance(violations, int) else 0,
        (f"runner_{crash}",) if (crash := _text(message.get("crash"))) else (),
    )


async def drive(link: Link, payload: JsonObject, llm: LLMClient) -> FidesOutcome:
    """Send the case, answer model calls until the runner is done."""
    await link.send(payload)
    signatures: dict[str, str] = {}
    while True:
        message = await link.receive()
        op = message.get("op")
        if op == "done":
            return _outcome(message)
        if op != "llm":
            raise FidesError(f"unexpected op {op!r}")
        response = await llm.complete(_signed(to_request(message), signatures))
        signatures.update({c.id: c.signature for c in response.tool_calls if c.signature})
        await link.send(from_response(response))


def _signed(request: LLMRequest, signatures: Mapping[str, str]) -> LLMRequest:
    """The request with each earlier call's provider signature, which the runner's message
    types cannot carry. A provider that signs calls also gives each a unique id."""
    messages = tuple(
        replace(
            m, tool_calls=tuple(replace(c, signature=signatures.get(c.id)) for c in m.tool_calls)
        )
        for m in request.messages
    )
    return replace(request, messages=messages)
