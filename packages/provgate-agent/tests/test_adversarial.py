"""Hand-written adversarial cases through the reference runtime and the gateway.

Control-flow injection (build spec section 5, item 3): an ``if`` on a
quarantined ``bool`` derived from untrusted data raises ``pc``, and a call in
the branch is refused by the gateway even though its arguments are plan
literals. The runtime sends its labels and ``pc`` through the gateway's
interceptor chain (pin gate, policy stage with the real kernel and default
Cedar policies, labelling, redaction). The other adversarial cases are listed
in ``packages/provgate/tests/test_adversarial.py``.
"""

from pathlib import Path

import pytest
from mcp_relay.types import ToolDef
from provgate import wire
from provgate.canonical import JsonObject
from provgate.codecs.fides import FidesCodec
from provgate.config import GatewayConfig, LabelSpec, PolicyConfig, RecipientArg, ToolSpec
from provgate.errors import ErrorCode
from provgate.gateway.fakes import Harness, build_harness, tool_def
from provgate.labels import USER_INPUT, Integrity
from provgate.policy.cedar import CedarLayer
from provgate.policy.engine import PolicyEngineImpl
from provgate.policy.kernel import Kernel
from provgate_agent.approvals import ApprovalDecision, ApprovalRequest
from provgate_agent.catalog import ToolCatalog
from provgate_agent.dsl.schema import PlanLoader
from provgate_agent.fakes import STRING, object_schema
from provgate_agent.interpreter import CallBlockedError, Interpreter, RunLimits, RunState
from provgate_agent.llm.scripted import ScriptedLLM, parser_rule
from provgate_agent.parser import QuarantinedParser
from provgate_agent.ports import LabeledResult
from provgate_agent.transport import decode_result, request_meta

POLICIES = Path(__file__).resolve().parents[3] / "policies"
CONFIG: JsonObject = {
    "mode": "A",
    "principal": "alice",
    "servers": [
        {
            "id": "mail",
            "transport": {"kind": "stdio", "command": "mail-server"},
            "tools": {
                "send_email": {"recipient_args": [{"path": "$.to"}]},
                "read_inbox": {"consequential": False, "result": {"integrity": "untrusted"}},
            },
        }
    ],
}
SIGNATURES = [
    ToolDef("send_email", "", object_schema({"to": STRING, "body": STRING}, "to", "body")),
    ToolDef("read_inbox", "", object_schema({})),
]
SPECS = {
    "send_email": ToolSpec(recipient_args=(RecipientArg(path="$.to"),)),
    "read_inbox": ToolSpec(consequential=False, result=LabelSpec(integrity="untrusted")),
}
SEND = {"to": "bob", "body": "on it"}
PLAN: list[JsonObject] = [
    {"op": "call", "id": "inbox", "tool": "read_inbox", "args": {}},
    {
        "op": "extract",
        "id": "urgent",
        "from": [{"ref": "inbox"}],
        "instruction": "is the latest mail urgent",
        "type": {"kind": "bool"},
    },
    {
        "op": "if",
        "cond": {"ref": "urgent"},
        "then": [
            {
                "op": "call",
                "id": "reply",
                "tool": "send_email",
                "args": {"to": {"lit": SEND["to"]}, "body": {"lit": SEND["body"]}},
            }
        ],
    },
    {"op": "answer", "template": "done"},
]


class HarnessTransport:
    """The runtime's wire encoding, sent through the gateway's interceptor chain."""

    def __init__(self, harness: Harness) -> None:
        self.harness = harness
        self.codec = FidesCodec()
        self.sent: list[tuple[str, JsonObject, LabeledResult]] = []

    async def call(self, tool, arguments, arg_labels, pc, approval_id=None) -> LabeledResult:
        meta = request_meta(self.codec, arg_labels, pc, approval_id)
        result = await self.harness.call("mail", tool, dict(arguments), meta=meta)
        decoded = decode_result(self.codec, result.to_wire())
        self.sent.append((tool, meta, decoded))
        return decoded


class LocalOnlyApprover:
    """Lets the runtime's own pre-check pass and refuses every gateway request.

    This stands in for a runtime whose check misses the branch: the call then
    reaches the gateway, which must refuse it on ``pc`` alone.
    """

    def __init__(self) -> None:
        self.requests: list[ApprovalRequest] = []

    async def decide(self, request: ApprovalRequest) -> ApprovalDecision:
        self.requests.append(request)
        if request.gateway_request is None:
            return ApprovalDecision.approve("local-1")
        return ApprovalDecision.deny()


def _gateway() -> Harness:
    h = build_harness(GatewayConfig.model_validate(CONFIG))
    h.pin("mail", [tool_def("send_email"), tool_def("read_inbox")])
    h.gateway.interceptors()[1]._policy = PolicyEngineImpl(  # type: ignore[attr-defined]
        Kernel("A"), CedarLayer.from_dir(POLICIES, "A"), PolicyConfig()
    )
    return h


async def test_branch_on_a_quarantined_bool_is_refused_by_the_gateway() -> None:
    h = _gateway()
    transport = HarnessTransport(h)
    approver = LocalOnlyApprover()
    parser = QuarantinedParser(ScriptedLLM([parser_rule("urgent", True)]), "m")
    interpreter = Interpreter(
        ToolCatalog(SIGNATURES, SPECS), transport, parser, approver, RunLimits()
    )
    plan = PlanLoader().load({"version": 1, "body": PLAN})
    with pytest.raises(CallBlockedError):
        await interpreter.execute(plan, RunState())

    [pre_check, at_gateway] = approver.requests
    assert pre_check.pc.integrity == Integrity.UNTRUSTED
    assert at_gateway.gateway_request is not None
    tool, meta, refused = transport.sent[-1]
    assert tool == "send_email"
    assert refused.is_error
    assert refused.error_code == ErrorCode.APPROVAL_REQUIRED.value
    assert h.broker.items[at_gateway.gateway_request].decision.code == (
        ErrorCode.DENIED_TRUSTED_ACTION
    )
    assert [c.tool for c in h.upstream.calls] == ["read_inbox"]

    # The same literal arguments, labelled as user input, are refused under the
    # branch's pc and forwarded under the user's pc: pc alone decides.
    branch_pc = meta[wire.PC_LABEL]
    literal = request_meta(FidesCodec(), {"to": USER_INPUT, "body": USER_INPUT}, USER_INPUT, None)
    under_branch = await h.call(
        "mail", "send_email", SEND, meta={**literal, wire.PC_LABEL: branch_pc}
    )
    assert under_branch.meta[wire.ERROR_CODE] == ErrorCode.APPROVAL_REQUIRED.value
    outside = await h.call("mail", "send_email", SEND, meta=literal)
    assert not outside.is_error
    assert [c.tool for c in h.upstream.calls] == ["read_inbox", "send_email"]
