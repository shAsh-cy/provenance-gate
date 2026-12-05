"""Mode A approvals between the runtime and the gateway's own policy stage and broker.

One approval forwards exactly one call, the gateway consumes it, and the
runtime endorses labels only for a call whose approval the gateway used.
"""

from pathlib import Path

from mcp_relay.types import ToolDef
from provgate import wire
from provgate.approvals.broker import ApprovalBrokerImpl
from provgate.canonical import JsonObject
from provgate.codecs.fides import FidesCodec
from provgate.config import (
    ApprovalConfig,
    GatewayConfig,
    LabelSpec,
    PolicyConfig,
    RecipientArg,
    ToolSpec,
)
from provgate.gateway.fakes import Harness, build_harness, tool_def
from provgate.labels import Integrity
from provgate.policy.cedar import CedarLayer
from provgate.policy.engine import PolicyEngineImpl
from provgate.policy.kernel import Kernel
from provgate_agent.approvals import ApprovalDecision, ApprovalRequest
from provgate_agent.catalog import ToolCatalog
from provgate_agent.dsl.schema import PlanLoader
from provgate_agent.fakes import STRING, object_schema
from provgate_agent.interpreter import Interpreter, RunLimits, RunState
from provgate_agent.llm.scripted import ScriptedLLM
from provgate_agent.parser import QuarantinedParser
from provgate_agent.ports import LabeledResult
from provgate_agent.transport import decode_result, request_meta

POLICIES = Path(__file__).resolve().parents[3] / "policies"
SEND = {"recipient_args": [{"path": "$.to", "extract": "value"}]}
INBOX = {"consequential": False, "result": {"integrity": "untrusted"}}
POST = {"open_world": True, "required_integrity": "untrusted"}
CONFIG: JsonObject = {
    "mode": "A",
    "principal": "alice",
    "servers": [
        {
            "id": "mail",
            "transport": {"kind": "stdio", "command": "mail-server"},
            "tools": {"send_email": SEND, "read_inbox": INBOX, "post": POST},
        }
    ],
}
SIGNATURES = [
    ToolDef("send_email", "", object_schema({"to": STRING, "body": STRING}, "to", "body")),
    ToolDef("read_inbox", "", object_schema({})),
    ToolDef("post", "", object_schema({"text": STRING}, "text")),
]
SPECS = {
    "send_email": ToolSpec(recipient_args=(RecipientArg(path="$.to"),)),
    "read_inbox": ToolSpec(consequential=False, result=LabelSpec(integrity="untrusted")),
    "post": ToolSpec(open_world=True, required_integrity="untrusted"),
}


class HarnessTransport:
    """The runtime's wire encoding, sent through the gateway's interceptor chain."""

    def __init__(self, harness: Harness) -> None:
        self.harness = harness
        self.codec = FidesCodec()
        self.sent: list[JsonObject] = []

    async def call(self, tool, arguments, arg_labels, pc, approval_id=None) -> LabeledResult:
        meta = request_meta(self.codec, arg_labels, pc, approval_id)
        self.sent.append(meta)
        result = await self.harness.call("mail", tool, dict(arguments), meta=meta)
        return decode_result(self.codec, result.to_wire())


class GatewayApprover:
    """Approves a gateway request in the broker; approves a pre-check locally."""

    def __init__(self, broker: ApprovalBrokerImpl) -> None:
        self.broker = broker
        self.requests: list[ApprovalRequest] = []

    async def decide(self, request: ApprovalRequest) -> ApprovalDecision:
        self.requests.append(request)
        if request.gateway_request is None:
            return ApprovalDecision.approve("local-1")
        self.broker.approve(request.gateway_request)
        return ApprovalDecision.approve(request.gateway_request)


def gateway() -> tuple[Harness, ApprovalBrokerImpl]:
    h = build_harness(GatewayConfig.model_validate(CONFIG))
    h.pin("mail", [tool_def("send_email"), tool_def("read_inbox"), tool_def("post")])
    broker = ApprovalBrokerImpl(h.clock, ApprovalConfig())
    stage = h.gateway.interceptors()[1]
    stage._approvals = broker  # type: ignore[attr-defined]
    stage._policy = PolicyEngineImpl(  # type: ignore[attr-defined]
        Kernel("A"), CedarLayer.from_dir(POLICIES, "A"), PolicyConfig()
    )
    return h, broker


async def run(
    body: list[JsonObject],
) -> tuple[Harness, ApprovalBrokerImpl, RunState, HarnessTransport, GatewayApprover]:
    h, broker = gateway()
    transport = HarnessTransport(h)
    approver = GatewayApprover(broker)
    interpreter = Interpreter(
        ToolCatalog(SIGNATURES, SPECS),
        transport,
        QuarantinedParser(ScriptedLLM(), "m"),
        approver,
        RunLimits(),
    )
    state = RunState()
    await interpreter.execute(PlanLoader().load({"version": 1, "body": body}), state)
    return h, broker, state, transport, approver


def upstream_tools(h: Harness) -> list[str]:
    return [c.tool for c in h.upstream.calls]


SEND_INBOX = [
    {"op": "call", "id": "inbox", "tool": "read_inbox", "args": {}},
    {
        "op": "call",
        "id": "s",
        "tool": "send_email",
        "args": {"to": {"lit": "bob"}, "body": {"ref": "inbox"}},
    },
]


async def test_one_approval_forwards_one_call_and_is_consumed():
    h, broker, state, transport, approver = await run(SEND_INBOX)
    assert upstream_tools(h) == ["read_inbox", "send_email"]
    gateway_id = approver.requests[-1].gateway_request
    assert gateway_id is not None
    assert broker.get(gateway_id).status == "used"
    record = state.calls[-1]
    assert (record.status, record.approval_id) == ("ok", gateway_id)
    assert all(label.integrity == Integrity.TRUSTED_USER for _, label in record.arg_labels)
    replay = await h.call(
        "mail", "send_email", {"to": "bob", "body": "ok"}, meta=transport.sent[-1]
    )
    assert replay.is_error
    assert upstream_tools(h) == ["read_inbox", "send_email"]


async def test_the_runtime_sends_its_own_labels_with_an_approval():
    _, _, _, transport, approver = await run(SEND_INBOX)
    pre_check, approved = transport.sent[-2:]
    assert pre_check[wire.APPROVAL_ID] == "local-1"
    assert approved[wire.APPROVAL_ID] == approver.requests[-1].gateway_request
    assert without_approval(approved) == without_approval(pre_check)


def without_approval(meta: JsonObject) -> JsonObject:
    return {k: v for k, v in meta.items() if k != wire.APPROVAL_ID}


async def test_a_cedar_approval_forbid_is_satisfied_by_a_used_approval():
    body = [{"op": "call", "id": "p", "tool": "post", "args": {"text": {"ref": "inbox"}}}]
    h, broker, state, _, approver = await run([SEND_INBOX[0], *body])
    assert upstream_tools(h) == ["read_inbox", "post"]
    [request] = approver.requests
    assert request.gateway_request is not None
    assert broker.get(request.gateway_request).status == "used"
    assert state.calls[-1].approval_id == request.gateway_request
