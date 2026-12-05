"""The soak run's gateway: the production gateway in this process, under a mixed load.

Responsibility: implement ``soak.HarnessFactory``. The gateway runs in mode A
with the real policy engine, approval broker, pin store, labelers, codecs,
redactor and audit log (small segments, pruning on), in front of an
in-memory server with three tools. Calls go to the relay with their own
context id, so the 50 contexts of the workload are 50 gateway contexts.

How each expected decision is produced:

- ``allowed``: ``read_file``, not consequential, arguments unlabelled;
- ``approval``: ``transfer``, consequential, with the body labelled
  untrusted, so P-T denies it and the broker raises an approval request. The
  harness then denies the request, as an operator would, so pending requests
  stay bounded;
- ``denied``: ``send_email``, refused by an operator rule in an extra Cedar
  file (operator denials are final, so no approval is raised).

It must not decide any call itself: the decision is read from the result.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Final

import mcp_types as types
from mcp.server import Server
from mcp_relay.server import RelayServer
from mcp_relay.types import JsonObject
from provgate import wire
from provgate.audit.writer import verify_dir
from provgate.codecs.fides import FidesCodec
from provgate.config import ApprovalConfig, AuditConfig, ServerConfig
from provgate.gateway.labeljson import label_json
from provgate.labelmap import LabelMap
from provgate.labels import BOTTOM, UNTRUSTED_PUBLIC

from provgate_bench.integration.gateway import POLICIES_DIR, Built, InProcessGateway
from provgate_bench.soak import AuditCheck, SoakCall, SoakConfig, main

SERVER: Final = ServerConfig.model_validate(
    {
        "id": "soak",
        "transport": {"kind": "stdio", "command": "soak"},
        "tools": {
            "read_file": {"consequential": False, "result": {"integrity": "trusted_tool"}},
            "send_email": {"consequential": True},
            "transfer": {"consequential": True},
        },
    }
)
FORBID_SEND: Final = """// Soak only: an operator rule that refuses every send_email.
@id("soak-forbid-send-email")
forbid (principal, action == Action::"call", resource)
when { resource.name == "send_email" };
"""
APPROVALS: Final = ApprovalConfig(per_minute=1_000_000)
"""The soak measures memory under load, so the per-minute approval limit is lifted."""


def soak_server() -> Server:
    tools = [types.Tool(name=n, input_schema={"type": "object"}) for n in SERVER.tools]

    async def list_tools(ctx: object, params: object) -> types.ListToolsResult:
        return types.ListToolsResult(tools=tools)

    async def call_tool(ctx: object, params: types.CallToolRequestParams) -> types.CallToolResult:
        return types.CallToolResult(content=[types.TextContent(type="text", text="ok")])

    return Server("soak", on_list_tools=list_tools, on_call_tool=call_tool)


def _untrusted_body() -> JsonObject:
    labels = LabelMap.from_strings({"$['arguments']['body']": UNTRUSTED_PUBLIC}, BOTTOM)
    return {**FidesCodec().encode(labels), wire.PC_LABEL: label_json(BOTTOM)}


class GatewaySoakHarness:
    """``SoakHarness`` over a running relay and the gateway behind it."""

    def __init__(self, relay: RelayServer, built: Built) -> None:
        self._relay = relay
        self._built = built
        self._untrusted = _untrusted_body()

    async def call(self, call: SoakCall) -> str:
        meta: JsonObject = (
            self._untrusted if call.tool == "transfer" else {wire.PC_LABEL: label_json(BOTTOM)}
        )
        result = await self._relay.call(call.tool, call.arguments, meta, call.context)
        approval = result.meta.get(wire.APPROVAL_REQUEST)
        if isinstance(approval, str):
            self._built.approvals.deny(approval)
            return "approval"
        return "denied" if result.is_error else "allowed"

    async def verify_audit(self) -> AuditCheck:
        self._built.audit.flush()
        verified = verify_dir(self._built.audit_dir)
        detail = "" if verified.ok else f"earliest bad record at {verified.bad_index}"
        return AuditCheck(verified.ok, verified.records_checked, verified.segments, detail)


@asynccontextmanager
async def soak_harness(config: SoakConfig) -> AsyncIterator[GatewaySoakHarness]:
    with tempfile.TemporaryDirectory(prefix="provgate-soak-policies-") as scratch:
        policies = Path(scratch)
        for source in POLICIES_DIR.iterdir():
            shutil.copy(source, policies / source.name)
        (policies / "soak.cedar").write_text(FORBID_SEND, encoding="utf-8")
        audit = AuditConfig(segment_bytes=config.segment_bytes, keep_segments=config.keep_segments)
        gateway = InProcessGateway(policies, approvals=APPROVALS, audit=audit)
        async with gateway.relay(soak_server(), SERVER, "A") as (relay, built):
            assert built is not None
            async with relay.running():
                yield GatewaySoakHarness(relay, built)


if __name__ == "__main__":
    sys.exit(main(factory=soak_harness))
