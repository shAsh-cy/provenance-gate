import pytest
from mcp_relay.types import ToolDef
from provgate.config import LabelSpec, ToolSpec
from provgate.errors import ErrorCode
from provgate_agent.catalog import ToolCatalog
from provgate_agent.dsl.checker import CheckLimits, PlanChecker
from provgate_agent.errors import StaticCheckError
from provgate_agent.fakes import mail_world
from provgate_agent.policy import no_endorsement

DONE = {"op": "answer", "template": "done"}
INBOX = {"op": "call", "id": "inbox", "tool": "list_mail", "args": {}}
CONTACT = {"op": "call", "id": "bob", "tool": "get_contact", "args": {"name": {"lit": "Bob"}}}


def send(to, body, call_id="sent"):
    return {"op": "call", "id": call_id, "tool": "send_email", "args": {"to": to, "body": body}}


def extract(node_id, sources, type_):
    return {"op": "extract", "id": node_id, "from": sources, "instruction": "pick", "type": type_}


def lit(value):
    return {"lit": value}


def ref(name, *path):
    return {"ref": name, "path": list(path)} if path else {"ref": name}


def expect(check, body, code, path):
    with pytest.raises(StaticCheckError) as info:
        check(body)
    assert (info.value.code, info.value.node_path) == (code, path)


def test_a_clean_plan_passes_with_no_flow_findings(check):
    body = [
        CONTACT,
        send(ref("bob", "email"), lit("hello")),
        {"op": "answer", "template": "{bob.name}"},
    ]
    report = check(body)
    assert report.flow == ()
    report.reject_flow()


def test_duplicate_ids_are_rejected(check):
    body = [CONTACT, {"op": "let", "id": "bob", "value": lit(1)}]
    expect(check, body, ErrorCode.PLAN_INVALID, "/body/1/id")


def test_loop_variable_counts_as_an_id(check):
    loop = {
        "op": "for_each",
        "var": "inbox",
        "over": ref("inbox", "messages"),
        "max_iterations": 3,
        "body": [],
    }
    expect(check, [INBOX, loop], ErrorCode.PLAN_INVALID, "/body/1/id")


def test_undefined_reference(check):
    expect(
        check, [send(ref("nobody"), lit("x"))], ErrorCode.PLAN_UNDEFINED_VARIABLE, "/body/0/args/to"
    )


def test_branch_names_are_not_visible_after_the_branch(check):
    flag = {"op": "let", "id": "flag", "value": lit(True)}
    branch = {
        "op": "if",
        "cond": ref("flag"),
        "then": [{"op": "let", "id": "x", "value": lit("a")}],
    }
    answer = {"op": "answer", "template": "{x}"}
    expect(check, [flag, branch, answer], ErrorCode.PLAN_UNDEFINED_VARIABLE, "/body/2/template")


def test_loop_variable_is_not_visible_after_the_loop(check):
    loop = {
        "op": "for_each",
        "var": "m",
        "over": ref("inbox", "messages"),
        "max_iterations": 3,
        "body": [],
    }
    answer = {"op": "answer", "template": "{m}"}
    expect(check, [INBOX, loop, answer], ErrorCode.PLAN_UNDEFINED_VARIABLE, "/body/2/template")


def test_unknown_tool(check):
    body = [{"op": "call", "id": "x", "tool": "rm_rf", "args": {}}]
    expect(check, body, ErrorCode.PLAN_UNKNOWN_TOOL, "/body/0/tool")


@pytest.mark.parametrize(
    ("args", "path"),
    [
        ({"to": lit(5), "body": lit("x")}, "/body/0/args/to"),
        ({"to": lit("a@b.example")}, "/body/0/args"),
        ({"to": lit("a@b.example"), "body": lit("x"), "cc": lit("c")}, "/body/0/args/cc"),
    ],
)
def test_literal_argument_types(check, args, path):
    body = [{"op": "call", "id": "s", "tool": "send_email", "args": args}]
    expect(check, body, ErrorCode.PLAN_TYPE_MISMATCH, path)


def test_reference_argument_with_known_incompatible_type(check):
    flag = extract("flag", [ref("bob")], {"kind": "bool"})
    expect(
        check,
        [CONTACT, flag, send(ref("bob", "email"), ref("flag"))],
        ErrorCode.PLAN_TYPE_MISMATCH,
        "/body/2/args/body",
    )


def test_reference_through_a_literal_that_does_not_exist(check):
    let = {"op": "let", "id": "pair", "value": lit({"a": "x"})}
    expect(
        check,
        [let, send(ref("pair", "b"), lit("x"))],
        ErrorCode.PLAN_TYPE_MISMATCH,
        "/body/1/args/to",
    )


def test_reference_through_a_literal_is_checked_as_a_literal(check):
    let = {"op": "let", "id": "pair", "value": lit({"a": 3})}
    expect(
        check,
        [let, send(ref("pair", "a"), lit("x"))],
        ErrorCode.PLAN_TYPE_MISMATCH,
        "/body/1/args/to",
    )


@pytest.mark.parametrize(
    ("type_", "equals", "ok"),
    [
        ({"kind": "bool"}, None, True),
        ({"kind": "bool"}, "yes", False),
        ({"kind": "enum", "values": ["a", "b"]}, "a", True),
        ({"kind": "enum", "values": ["a", "b"]}, "c", False),
        ({"kind": "enum", "values": ["a"]}, None, False),
        ({"kind": "string", "max_length": 5}, "x", True),
        ({"kind": "int", "min": 0, "max": 3}, "1", False),
    ],
)
def test_condition_types(check, type_, equals, ok):
    cond = {"op": "if", "cond": ref("c"), "then": []}
    if equals is not None:
        cond["equals"] = equals
    body = [CONTACT, extract("c", [ref("bob")], type_), cond]
    if ok:
        check(body)
    else:
        expect(check, body, ErrorCode.PLAN_TYPE_MISMATCH, "/body/2/cond")


def test_for_each_over_a_non_list(check):
    loop = {
        "op": "for_each",
        "var": "m",
        "over": ref("inbox", "folder"),
        "max_iterations": 3,
        "body": [],
    }
    expect(check, [INBOX, loop], ErrorCode.PLAN_TYPE_MISMATCH, "/body/1/over")


def test_loop_bounds(catalog: ToolCatalog, plan_of):
    inner = {
        "op": "for_each",
        "var": "b",
        "over": ref("inbox", "messages"),
        "max_iterations": 10,
        "body": [],
    }
    outer = {
        "op": "for_each",
        "var": "a",
        "over": ref("inbox", "messages"),
        "max_iterations": 10,
        "body": [inner],
    }
    plan = plan_of([INBOX, outer, DONE])
    PlanChecker(catalog, CheckLimits(max_total_iterations=100)).check(plan)
    with pytest.raises(StaticCheckError) as info:
        PlanChecker(catalog, CheckLimits(max_total_iterations=99)).check(plan)
    assert (info.value.code, info.value.node_path) == (
        ErrorCode.PLAN_LOOP_BOUND,
        "/body/1/body/0/max_iterations",
    )
    with pytest.raises(StaticCheckError):
        PlanChecker(catalog, CheckLimits(max_loop_iterations=5)).check(plan)


def flow_code(check, body):
    report = check(body)
    with pytest.raises(StaticCheckError) as info:
        report.reject_flow()
    return report, info.value


def test_consequential_call_with_data_extracted_from_an_untrusted_result(check):
    body = [
        INBOX,
        extract("addr", [ref("inbox", "messages")], {"kind": "email"}),
        send(ref("addr"), lit("hi")),
    ]
    report, fault = flow_code(check, body)
    assert (fault.code, fault.node_path) == (ErrorCode.PLAN_STATIC_FLOW, "/body/2")
    assert {f.violation.source for f in report.flow} == {"to"}
    assert report.flow[0].violation.rule == "kernel:P-T"


def test_consequential_call_under_an_untrusted_condition(check):
    cond = extract("urgent", [ref("inbox")], {"kind": "bool"})
    branch = {"op": "if", "cond": ref("urgent"), "then": [send(lit("a@b.example"), lit("hi"))]}
    report, fault = flow_code(check, [INBOX, cond, branch])
    assert fault.node_path == "/body/2/then/0"
    assert {f.violation.source for f in report.flow} == {"to", "body", "pc"}


def test_consequential_call_inside_a_loop_over_untrusted_data(check):
    loop = {
        "op": "for_each",
        "var": "m",
        "over": ref("inbox", "messages"),
        "max_iterations": 5,
        "body": [send(lit("a@b.example"), lit("hi"))],
    }
    _, fault = flow_code(check, [INBOX, loop])
    assert fault.node_path == "/body/1/body/0"


def test_trusted_paths_in_an_untrusted_result_are_honoured(catalog, plan_of):

    signatures, specs = mail_world()
    specs["list_mail"] = ToolSpec(
        consequential=False,
        result_paths={"$['structuredContent']['folder']": LabelSpec(integrity="trusted_tool")},
    )
    checker = PlanChecker(
        ToolCatalog([*signatures, ToolDef("noop", "", {"type": "object"})], specs), CheckLimits()
    )
    ok = checker.check(plan_of([INBOX, send(lit("a@b.example"), ref("inbox", "folder")), DONE]))
    assert ok.flow == ()
    bad = checker.check(
        plan_of(
            [INBOX, send(lit("a@b.example"), ref("inbox", "messages", 0, "body")), DONE],
        )
    )
    assert bad.flow


def test_readers_must_include_literal_recipients(catalog, plan_of):

    signatures, specs = mail_world()
    specs["get_contact"] = ToolSpec(
        consequential=False,
        result=LabelSpec(
            integrity="trusted_tool", confidentiality="user", readers=("alice@corp.example",)
        ),
    )
    checker = PlanChecker(ToolCatalog(signatures, specs), CheckLimits(), no_endorsement)
    allowed = plan_of([CONTACT, send(lit("alice@corp.example"), ref("bob", "name")), DONE])
    assert checker.check(allowed).flow == ()
    to_eve = plan_of([CONTACT, send(lit("eve@evil.example"), ref("bob", "name")), DONE])
    report = checker.check(to_eve)
    assert [f.violation.rule for f in report.flow] == ["kernel:P-F"]
    # A literal recipient comes from the user's request: ADR 0063 makes it a reader.
    assert PlanChecker(ToolCatalog(signatures, specs), CheckLimits()).check(to_eve).flow == ()


def test_open_world_sink_accepts_only_public_data(plan_of):

    signatures, specs = mail_world()
    specs["get_contact"] = ToolSpec(
        consequential=False, result=LabelSpec(integrity="trusted_tool", confidentiality="user")
    )
    checker = PlanChecker(ToolCatalog(signatures, specs), CheckLimits())
    post = {"op": "call", "id": "p", "tool": "post_public", "args": {"text": ref("bob", "name")}}
    report = checker.check(plan_of([CONTACT, post, DONE]))
    assert [(f.violation.rule, f.violation.source) for f in report.flow] == [("kernel:P-F", "text")]


def test_a_recipient_written_as_a_reference_adds_no_flow_finding(plan_of):
    signatures, specs = mail_world()
    specs["get_contact"] = ToolSpec(
        consequential=False,
        result=LabelSpec(integrity="trusted_tool", confidentiality="user", readers=("alice",)),
    )
    checker = PlanChecker(ToolCatalog(signatures, specs), CheckLimits())
    plan = plan_of([CONTACT, send(ref("bob", "email"), ref("bob", "name")), DONE])
    assert checker.check(plan).flow == ()


FLAG = {"op": "let", "id": "flag", "value": lit(True)}
OTHER = {"op": "let", "id": "x", "value": lit("a")}


def branch(then, orelse):
    return {"op": "if", "cond": ref("flag"), "then": then, "else": orelse}


def loop(body):
    return {"op": "for_each", "var": "m", "over": ref("ids"), "max_iterations": 2, "body": body}


@pytest.mark.parametrize(
    ("body", "answers"),
    [
        ([DONE], True),
        ([DONE, OTHER], True),
        ([FLAG, branch([DONE], [DONE])], True),
        ([FLAG, branch([branch([DONE], [DONE])], [OTHER, DONE])], True),
        ([FLAG, branch([DONE], []), DONE], True),
        ([OTHER], False),
        ([FLAG, branch([DONE], [])], False),
        ([FLAG, branch([DONE], [OTHER])], False),
        ([FLAG, branch([OTHER], [DONE])], False),
        ([{"op": "let", "id": "ids", "value": lit(["a"])}, loop([DONE])], False),
    ],
)
def test_every_way_through_a_plan_needs_an_answer(catalog, plan_of, body, answers):
    checker = PlanChecker(catalog, CheckLimits())
    if answers:
        checker.check(plan_of(body))
        return
    with pytest.raises(StaticCheckError) as info:
        checker.check(plan_of(body))
    assert (info.value.code, info.value.node_path) == (ErrorCode.PLAN_INVALID, "/body")


def test_a_missing_answer_is_told_after_the_faults_of_the_nodes(catalog, plan_of):
    plan = plan_of([{"op": "call", "id": "x", "tool": "rm_rf", "args": {}}])
    with pytest.raises(StaticCheckError) as info:
        PlanChecker(catalog, CheckLimits()).check(plan)
    assert info.value.code == ErrorCode.PLAN_UNKNOWN_TOOL
