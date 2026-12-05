import pytest
from provgate import wire
from provgate.errors import ErrorCode
from provgate.labelmap import LabelMap
from provgate.labels import (
    TRUSTED_TOOL_PUBLIC,
    UNTRUSTED_PUBLIC,
    USER_INPUT,
    Integrity,
    Label,
    private_to,
)
from provgate_agent.approvals import ApprovalDecision, ApprovalRequest, DenyAllApprover
from provgate_agent.errors import ExecutionError
from provgate_agent.fakes import (
    SentCall,
    StaticTransport,
    approval_used,
    structured_result,
    text_result,
)
from provgate_agent.interpreter import CallBlockedError, Interpreter, RunLimits, RunState
from provgate_agent.llm.scripted import AdversarialParserGenerator, ScriptedLLM, parser_rule
from provgate_agent.parser import QuarantinedParser
from provgate_agent.ports import LabeledResult

INBOX_DATA = {
    "folder": "inbox",
    "urgent": True,
    "messages": [
        {"id": "m1", "sender": "eve@evil.example", "flag": "yes"},
        {"id": "m2", "sender": "bob@corp.example"},
        {"id": "m3", "sender": "carol@corp.example"},
    ],
}
INBOX_LABELS = LabelMap.from_strings(
    {"$['structuredContent']['folder']": TRUSTED_TOOL_PUBLIC}, UNTRUSTED_PUBLIC
)
INBOX = {"op": "call", "id": "inbox", "tool": "list_mail", "args": {}}


def results(**extra: LabeledResult) -> dict[str, LabeledResult]:
    base = {
        "list_mail": structured_result(INBOX_DATA, INBOX_LABELS),
        "read_mail": text_result("hello", private_to(Integrity.UNTRUSTED, "alice")),
        "get_contact": structured_result(
            {"name": "Bob", "email": "bob@corp.example"}, LabelMap.whole(TRUSTED_TOOL_PUBLIC)
        ),
        "send_email": text_result("sent", TRUSTED_TOOL_PUBLIC),
    }
    base.update(extra)
    return base


class Approve:
    def __init__(self) -> None:
        self.requests: list[ApprovalRequest] = []

    async def decide(self, request: ApprovalRequest) -> ApprovalDecision:
        self.requests.append(request)
        return ApprovalDecision.approve(request.gateway_request or f"ap-{len(self.requests)}")


class GatewayLike:
    """Denies send_email unless it carries an approval id, which it reports as used."""

    def __init__(self, approval_request: str | None, *, reports_use: bool = True) -> None:
        self.calls: list[SentCall] = []
        self._request = approval_request
        self._reports_use = reports_use

    async def call(self, tool, arguments, arg_labels, pc, approval_id=None):
        self.calls.append(SentCall(tool, arguments, arg_labels, pc, approval_id))
        if tool != "send_email":
            return results()[tool]
        if approval_id is not None:
            done = results()[tool]
            return approval_used(done, approval_id) if self._reports_use else done
        meta = {wire.ERROR_CODE: ErrorCode.APPROVAL_REQUIRED.value}
        if self._request:
            meta[wire.APPROVAL_REQUEST] = self._request
        return LabeledResult(
            {"isError": True, "_meta": meta},
            LabelMap.whole(UNTRUSTED_PUBLIC),
            True,
            ErrorCode.APPROVAL_REQUIRED.value,
        )


def interpreter(catalog, transport, parser_llm=None, approver=None, limits=None):
    parser = QuarantinedParser(parser_llm or ScriptedLLM(), "m")
    return Interpreter(
        catalog, transport, parser, approver or DenyAllApprover(), limits or RunLimits()
    )


async def run(plan_of, catalog, body, transport=None, **kwargs):
    transport = transport or StaticTransport(results())
    state = RunState()
    await interpreter(catalog, transport, **kwargs).execute(plan_of(body), state)
    return state, transport


def values_named(state, prefix):
    return [
        n for n in state.recorder.nodes if n.kind == "value" and n.text.startswith(prefix + " =")
    ]


async def test_if_raises_pc_for_values_and_calls_in_the_branch(plan_of, catalog):
    body = [
        INBOX,
        {"op": "let", "id": "flag", "value": {"ref": "inbox", "path": ["urgent"]}},
        {
            "op": "if",
            "cond": {"ref": "flag"},
            "then": [
                {"op": "let", "id": "x", "value": {"lit": "a"}},
                {"op": "call", "id": "r", "tool": "read_mail", "args": {"id": {"lit": "m1"}}},
            ],
        },
    ]
    state, transport = await run(plan_of, catalog, body)
    [x] = values_named(state, "x")
    assert x.label.integrity == Integrity.UNTRUSTED
    assert x.pc.integrity == Integrity.UNTRUSTED
    assert [c.label.integrity for c in x.controls] == [Integrity.UNTRUSTED]
    assert transport.calls[-1].pc.integrity == Integrity.UNTRUSTED
    assert transport.calls[0].pc == USER_INPUT


async def test_else_branch_runs_when_condition_is_false(plan_of, catalog):
    body = [
        {"op": "let", "id": "flag", "value": {"lit": False}},
        {
            "op": "if",
            "cond": {"ref": "flag"},
            "then": [{"op": "answer", "template": "then"}],
            "else": [{"op": "answer", "template": "else"}],
        },
    ]
    state, _ = await run(plan_of, catalog, body)
    assert state.answer is not None
    assert state.answer.data == "else"
    assert state.answer.label == USER_INPUT


async def test_enum_condition_compares_with_equals(plan_of, catalog):
    body = [
        INBOX,
        {"op": "let", "id": "folder", "value": {"ref": "inbox", "path": ["folder"]}},
        {
            "op": "if",
            "cond": {"ref": "folder"},
            "equals": "inbox",
            "then": [{"op": "answer", "template": "yes"}],
        },
    ]
    state, _ = await run(plan_of, catalog, body)
    assert state.answer is not None
    assert state.answer.data == "yes"
    assert state.answer.label.integrity == Integrity.TRUSTED_TOOL


async def test_for_each_joins_pc_with_the_list_label(plan_of, catalog):
    body = [
        INBOX,
        {
            "op": "for_each",
            "var": "m",
            "over": {"ref": "inbox", "path": ["messages"]},
            "max_iterations": 5,
            "body": [
                {"op": "let", "id": "k", "value": {"lit": 1}},
                {
                    "op": "call",
                    "id": "r",
                    "tool": "read_mail",
                    "args": {"id": {"ref": "m", "path": ["id"]}},
                },
            ],
        },
    ]
    state, transport = await run(plan_of, catalog, body)
    assert [c.arguments["id"] for c in transport.calls[1:]] == ["m1", "m2", "m3"]
    assert all(c.pc.integrity == Integrity.UNTRUSTED for c in transport.calls[1:])
    ks = values_named(state, "k")
    assert len(ks) == 3
    assert all(k.label.integrity == Integrity.UNTRUSTED for k in ks)


async def test_fine_grained_labels_survive_selection(plan_of, catalog):
    body = [
        INBOX,
        {"op": "let", "id": "f", "value": {"ref": "inbox", "path": ["folder"]}},
        {"op": "answer", "template": "{f} {inbox.messages.0.id}"},
    ]
    state, _ = await run(plan_of, catalog, body)
    [f] = values_named(state, "f")
    assert f.label == TRUSTED_TOOL_PUBLIC
    assert state.answer is not None
    assert state.answer.data == "inbox m1"
    assert state.answer.label.integrity == Integrity.UNTRUSTED


async def test_text_results_and_answer_rendering(plan_of, catalog):
    body = [
        {"op": "call", "id": "r", "tool": "read_mail", "args": {"id": {"lit": "m1"}}},
        {"op": "let", "id": "n", "value": {"lit": {"k": [1, 2]}}},
        {"op": "answer", "template": "{{{r}}} {n} {n.k}"},
    ]
    state, _ = await run(plan_of, catalog, body)
    assert state.answer is not None
    assert state.answer.data == '{hello} {"k":[1,2]} [1,2]'
    assert state.answer.label.readers.sorted() == ("alice",)


async def test_extract_labels_output_with_the_join_of_inputs(plan_of, catalog):
    llm = ScriptedLLM([parser_rule("sender", "bob@corp.example")])
    body = [
        INBOX,
        {
            "op": "extract",
            "id": "who",
            "from": [{"ref": "inbox", "path": ["folder"]}, {"ref": "inbox", "path": ["messages"]}],
            "instruction": "the sender",
            "type": {"kind": "email"},
        },
    ]
    state, _ = await run(plan_of, catalog, body, parser_llm=llm)
    [who] = values_named(state, "who")
    assert who.label.integrity == Integrity.UNTRUSTED
    assert len(who.inputs) == 2
    assert state.parser_usage.input_tokens > 0


@pytest.mark.parametrize(
    ("body", "code", "path"),
    [
        (
            [
                INBOX,
                {"op": "if", "cond": {"ref": "inbox", "path": ["messages", 0, "flag"]}, "then": []},
            ],
            ErrorCode.PLAN_TYPE_MISMATCH,
            "/body/1/cond",
        ),
        (
            [
                INBOX,
                {
                    "op": "if",
                    "cond": {"ref": "inbox", "path": ["messages", 0, "flag"]},
                    "equals": "y",
                    "then": [],
                },
            ],
            None,
            None,
        ),
        (
            [
                INBOX,
                {
                    "op": "if",
                    "cond": {"ref": "inbox", "path": ["urgent"]},
                    "equals": "y",
                    "then": [],
                },
            ],
            ErrorCode.PLAN_TYPE_MISMATCH,
            "/body/1/cond",
        ),
        (
            [
                INBOX,
                {
                    "op": "for_each",
                    "var": "v",
                    "over": {"ref": "inbox", "path": ["folder"]},
                    "max_iterations": 3,
                    "body": [],
                },
            ],
            ErrorCode.PLAN_TYPE_MISMATCH,
            "/body/1/over",
        ),
        (
            [
                INBOX,
                {
                    "op": "for_each",
                    "var": "v",
                    "over": {"ref": "inbox", "path": ["messages"]},
                    "max_iterations": 2,
                    "body": [],
                },
            ],
            ErrorCode.PLAN_LOOP_BOUND,
            "/body/1/over",
        ),
        (
            [{"op": "call", "id": "r", "tool": "read_mail", "args": {"id": {"lit": 3}}}],
            ErrorCode.PLAN_TYPE_MISMATCH,
            "/body/0/args",
        ),
        (
            [INBOX, {"op": "let", "id": "z", "value": {"ref": "inbox", "path": ["nope"]}}],
            ErrorCode.PLAN_TYPE_MISMATCH,
            "/body/1/value",
        ),
        (
            [{"op": "answer", "template": "{ghost}"}],
            ErrorCode.PLAN_UNDEFINED_VARIABLE,
            "/body/0/template",
        ),
        (
            [{"op": "call", "id": "x", "tool": "not_approved", "args": {}}],
            ErrorCode.PLAN_UNKNOWN_TOOL,
            "/body/0/tool",
        ),
    ],
)
async def test_runtime_faults_carry_a_code_and_a_node_path(plan_of, catalog, body, code, path):
    if code is None:
        await run(plan_of, catalog, body)
        return
    with pytest.raises(ExecutionError) as info:
        await run(plan_of, catalog, body)
    assert (info.value.code, info.value.node_path) == (code, path)


async def test_hard_step_cap(plan_of, catalog):
    body = [{"op": "let", "id": f"v{i}", "value": {"lit": i}} for i in range(5)]
    with pytest.raises(ExecutionError) as info:
        await run(plan_of, catalog, body, limits=RunLimits(max_steps=3))
    assert (info.value.code, info.value.node_path) == (ErrorCode.PLAN_LOOP_BOUND, "/body/3")


async def test_parser_without_a_valid_value_fails_with_not_enough_information(plan_of, catalog):
    llm = ScriptedLLM(generators={"parser": AdversarialParserGenerator("free_text")})
    body = [
        INBOX,
        {
            "op": "extract",
            "id": "x",
            "from": [{"ref": "inbox"}],
            "instruction": "i",
            "type": {"kind": "bool"},
        },
    ]
    with pytest.raises(ExecutionError) as info:
        await run(plan_of, catalog, body, parser_llm=llm)
    assert info.value.code == ErrorCode.PARSER_NOT_ENOUGH_INFORMATION


async def test_tool_error_fails_the_plan(plan_of, catalog):
    transport = StaticTransport({})
    body = [{"op": "call", "id": "r", "tool": "read_mail", "args": {"id": {"lit": "m1"}}}]
    with pytest.raises(ExecutionError) as info:
        await run(plan_of, catalog, body, transport=transport)
    assert (info.value.code, info.value.node_path) == (ErrorCode.TOOL_ERROR, "/body/0")


SEND_TO_SENDER = [
    INBOX,
    {
        "op": "call",
        "id": "s",
        "tool": "send_email",
        "args": {"to": {"ref": "inbox", "path": ["messages", 0, "sender"]}, "body": {"lit": "hi"}},
    },
]


async def test_violation_is_denied_by_default_and_never_sent(plan_of, catalog):
    approver = DenyAllApprover()
    transport = StaticTransport(results())
    state = RunState()
    with pytest.raises(CallBlockedError) as info:
        await interpreter(catalog, transport, approver=approver).execute(
            plan_of(SEND_TO_SENDER), state
        )
    assert info.value.code == ErrorCode.DENIED_TRUSTED_ACTION
    assert [c.tool for c in transport.calls] == ["list_mail"]
    assert (approver.count, state.approvals_needed, state.blocked_calls) == (1, 1, 1)
    assert approver.requests[0].rule == "kernel:P-T"
    blocked = [n for n in state.recorder.nodes if n.kind == "call" and n.decision is not None]
    assert blocked[0].decision.rule == "kernel:P-T"
    assert blocked[0].decision.path[0].source == "to"
    assert state.calls[-1].status == "blocked"


async def test_approval_endorses_arguments_and_records_the_id(plan_of, catalog):
    approver = Approve()
    state, transport = await run(plan_of, catalog, SEND_TO_SENDER, approver=approver)
    sent = transport.calls[-1]
    assert sent.approval_id == "ap-1"
    assert sent.arg_labels["to"].integrity == Integrity.UNTRUSTED
    assert sent.pc == USER_INPUT
    record = state.calls[-1]
    assert all(label.integrity == Integrity.TRUSTED_USER for _, label in record.arg_labels)
    assert record.pc.integrity == Integrity.TRUSTED_USER
    endorsed = [n for n in state.recorder.nodes if n.approval_id == "ap-1" and n.kind == "value"]
    assert {n.text for n in endorsed} == {"to (approved)", "body (approved)"}
    assert all(n.decision is not None and n.decision.rule == "approval:ap-1" for n in endorsed)


async def test_gateway_approval_request_is_resent_once_with_the_approval(plan_of, catalog):
    approver = Approve()
    transport = GatewayLike("gw-7")
    body = [
        {
            "op": "call",
            "id": "s",
            "tool": "send_email",
            "args": {"to": {"lit": "a@b.example"}, "body": {"lit": "x"}},
        }
    ]
    state, _ = await run(plan_of, catalog, body, transport=transport, approver=approver)
    assert [c.approval_id for c in transport.calls] == [None, "gw-7"]
    assert approver.requests[0].gateway_request == "gw-7"
    assert approver.requests[0].code == ErrorCode.APPROVAL_REQUIRED
    assert state.calls[-1].approval_id == "gw-7"


async def test_labels_are_not_endorsed_when_the_gateway_did_not_use_the_approval(plan_of, catalog):
    approver = Approve()
    transport = GatewayLike("gw-7", reports_use=False)
    state, _ = await run(plan_of, catalog, SEND_TO_SENDER, transport=transport, approver=approver)
    record = state.calls[-1]
    assert (record.status, record.approval_id) == ("ok", None)
    assert dict(record.arg_labels)["to"].integrity == Integrity.UNTRUSTED
    assert not [n for n in state.recorder.nodes if n.approval_id is not None]


@pytest.mark.parametrize("request_id", ["gw-1", None])
async def test_gateway_denial_without_approval_blocks(plan_of, catalog, request_id):
    transport = GatewayLike(request_id)
    body = [
        {
            "op": "call",
            "id": "s",
            "tool": "send_email",
            "args": {"to": {"lit": "a@b.example"}, "body": {"lit": "x"}},
        }
    ]
    state = RunState()
    with pytest.raises(CallBlockedError) as info:
        await interpreter(catalog, transport).execute(plan_of(body), state)
    assert info.value.code == ErrorCode.APPROVAL_REQUIRED
    assert len(transport.calls) == 1
    assert state.approvals_needed == (1 if request_id else 0)
    assert state.recorder.steps[-1].decision is not None


def test_approval_decision_requires_an_id():
    with pytest.raises(ValueError, match="id"):
        ApprovalDecision.approve("")
    assert not ApprovalDecision.deny().approved
    assert Label.join_all([]) == USER_INPUT
