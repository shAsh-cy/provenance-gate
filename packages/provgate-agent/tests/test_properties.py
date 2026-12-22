"""Property tests of the mode A runtime: invariants I2 to I6 and the end-to-end guarantee.

Generators build random tool environments (sources whose results carry random
labels, unique canary strings and, sometimes, values that break their declared
output schema), random well-typed bounded plans over them, and random approver
behaviour. The gateway is modelled by a small reference function written here,
independent of ``provgate_agent.policy``. The end-to-end check recomputes, from
the provenance graph alone, the join of every source that can reach each
executed consequential call (through data and control edges) and requires that
no call that the policy forbids for that join ran without an approval.

The invariant and guarantee tests run with declassification to user-named
recipients turned off (``declassify_user_recipients=False``), the policy
they were written for. The ``..._with_declassification`` tests run it on
(ADR 0063) against a reference gateway that restates that rule here.

Sinks declare ``body`` content, authority or nothing (ADR 0076). The guarantee
is then: what decides an executed consequential call (its recipient and every
condition and list it runs under) comes from sources the sink trusts, and every
source of the call, content included, may be read by the recipient.
"""

import asyncio
import itertools
from dataclasses import dataclass, field

import provgate_agent.policy as policy
from hypothesis import given
from hypothesis import strategies as st
from mcp_relay.types import ToolDef
from provgate import testing as kst
from provgate.canonical import JsonObject, canonical_json
from provgate.config import LabelSpec, RecipientArg, ToolSpec
from provgate.errors import ErrorCode
from provgate.labelmap import LabelMap
from provgate.labels import TOP, Integrity, Label
from provgate_agent.approvals import ApprovalDecision, ApprovalRequest, DenyAllApprover
from provgate_agent.dsl.types import (
    BoolType,
    EmailType,
    EnumType,
    IntType,
    ListType,
    StringType,
    UrlType,
    conforms,
)
from provgate_agent.fakes import STRING, approval_used, object_schema
from provgate_agent.interpreter import CallRecord
from provgate_agent.llm.scripted import (
    AdversarialParserGenerator,
    FunctionGenerator,
    ScriptedLLM,
    TypedParserGenerator,
    text,
)
from provgate_agent.parser import NotEnoughInformation, Parsed, QuarantinedParser
from provgate_agent.ports import LabeledResult
from provgate_agent.provenance import FlowNode
from provgate_agent.runtime import RunResult, Runtime, RuntimeConfig
from provgate_agent.values import Value

SOURCES = ("src0", "src1")
SINKS = ("sink0", "sink1")
CANARY = "CNRY"
KINDS = ("a", "b")
RECIPIENTS = ("alice", "bob", "mallory")
SOURCE_OUT = object_schema(
    {
        "text": STRING,
        "flag": {"type": "boolean"},
        "kind": {"type": "string", "enum": list(KINDS)},
        "items": {"type": "array", "items": STRING},
    }
)


def label_spec(label: Label) -> LabelSpec:
    readers = label.readers.sorted()
    return LabelSpec(
        integrity=label.integrity.wire,  # type: ignore[arg-type]
        confidentiality=label.confidentiality.wire,  # type: ignore[arg-type]
        readers=readers,
    )


# ---- environments -------------------------------------------------------------------


@dataclass
class World:
    specs: dict[str, ToolSpec]
    results: dict[str, LabeledResult]
    canaries: list[str]
    whole_labels: bool


def _source_data(draw: st.DrawFn, name: str) -> tuple[JsonObject, list[str]]:
    canaries = [f"{CANARY}{name}x{k}q" for k in range(4)]
    data: JsonObject = {
        "text": f"{canaries[0]} note for {draw(st.sampled_from(RECIPIENTS))}",
        "flag": draw(st.booleans()),
        "kind": draw(st.sampled_from(KINDS)),
        "items": canaries[1 : 1 + draw(st.integers(0, 3))],
    }
    corrupt = draw(st.sampled_from([None, None, "flag", "items", "kind", "text"]))
    if corrupt is not None:
        data[corrupt] = canaries[3] if corrupt != "text" else [canaries[3]]
    return data, canaries


@st.composite
def worlds(draw: st.DrawFn, whole: bool | None = None) -> World:
    whole_labels = draw(st.booleans()) if whole is None else whole
    specs: dict[str, ToolSpec] = {}
    results: dict[str, LabeledResult] = {}
    canaries: list[str] = []
    for name in SOURCES:
        spec_label = draw(kst.labels)
        actual = spec_label.join(draw(kst.labels))
        specs[name] = ToolSpec(consequential=False, result=label_spec(spec_label))
        data, planted = _source_data(draw, name)
        canaries += planted
        entries: dict[str, Label] = {}
        if not whole_labels:
            for key in draw(
                st.lists(st.sampled_from(["text", "items", "kind", "flag"]), max_size=2)
            ):
                entries[f"$['structuredContent']['{key}']"] = actual.join(draw(kst.labels))
        labels = LabelMap.from_strings(entries, actual)
        results[name] = LabeledResult(
            {"content": [], "structuredContent": data, "isError": False}, labels
        )
    for name in SINKS:
        required = draw(st.sampled_from(["trusted_tool", "trusted_user"]))
        specs[name] = ToolSpec(
            required_integrity=required,
            recipient_args=(RecipientArg(path="$.to"),),
            arg_roles=draw(kst.arg_roles(("body",))),
        )
    specs["note"] = ToolSpec(consequential=False)
    return World(specs, results, canaries, whole_labels)


def signatures() -> list[ToolDef]:
    sources = [ToolDef(n, "Read data.", object_schema({"q": STRING}), SOURCE_OUT) for n in SOURCES]
    sinks = [ToolDef(n, "Send data.", object_schema({"to": STRING, "body": STRING})) for n in SINKS]
    note = ToolDef("note", "Write a note.", object_schema({"body": STRING}))
    return [*sources, *sinks, note]


# ---- plans --------------------------------------------------------------------------


@dataclass
class Scope:
    strings: list[JsonObject] = field(default_factory=list)
    bools: list[JsonObject] = field(default_factory=list)
    enums: list[JsonObject] = field(default_factory=list)
    lists: list[JsonObject] = field(default_factory=list)

    def copy(self) -> "Scope":
        return Scope(list(self.strings), list(self.bools), list(self.enums), list(self.lists))


def ref(name: str, *path: str | int) -> JsonObject:
    return {"ref": name, "path": list(path)} if path else {"ref": name}


class PlanGen:
    def __init__(self, draw: st.DrawFn, ids: itertools.count) -> None:
        self.draw = draw
        self.ids = ids

    def fresh(self, prefix: str) -> str:
        return f"{prefix}{next(self.ids)}"

    def string(self, scope: Scope) -> JsonObject:
        if scope.strings and self.draw(st.integers(0, 2)) > 0:
            return self.draw(st.sampled_from(scope.strings))
        return {"lit": self.draw(st.sampled_from(RECIPIENTS))}

    def block(self, scope: Scope, depth: int, size: int) -> list[JsonObject]:
        kinds = ["source", "source", "extract", "let", "sink", "sink", "note", "answer"]
        if depth < 2:
            kinds += ["if", "if", "for", "for"]
        return [self.node(self.draw(st.sampled_from(kinds)), scope, depth) for _ in range(size)]

    def node(self, kind: str, scope: Scope, depth: int) -> JsonObject:
        handler = {
            "source": self.source,
            "extract": self.extract,
            "let": self.let,
            "sink": self.sink,
            "note": self.note,
            "answer": self.answer,
            "if": self.branch,
            "for": self.loop,
        }[kind]
        if kind in ("if", "for") and not (scope.bools or scope.enums or scope.lists):
            handler = self.source
        return handler(scope, depth)

    def source(self, scope: Scope, depth: int) -> JsonObject:
        name = self.fresh("r")
        scope.strings.append(ref(name, "text"))
        scope.bools.append(ref(name, "flag"))
        scope.enums.append(ref(name, "kind"))
        scope.lists.append(ref(name, "items"))
        args = {"q": self.string(scope)} if self.draw(st.booleans()) else {}
        return {"op": "call", "id": name, "tool": self.draw(st.sampled_from(SOURCES)), "args": args}

    def extract(self, scope: Scope, depth: int) -> JsonObject:
        name = self.fresh("x")
        pool = scope.strings + scope.lists + scope.bools
        sources = [self.draw(st.sampled_from(pool))] if pool else []
        if not sources:
            return self.let(scope, depth)
        kind = self.draw(st.sampled_from(["bool", "enum", "string", "list"]))
        types: dict[str, JsonObject] = {
            "bool": {"kind": "bool"},
            "enum": {"kind": "enum", "values": list(KINDS)},
            "string": {"kind": "string", "max_length": 40},
            "list": {"kind": "list", "items": {"kind": "string", "max_length": 20}, "max_items": 3},
        }
        {"bool": scope.bools, "enum": scope.enums, "string": scope.strings, "list": scope.lists}[
            kind
        ].append(ref(name))
        return {
            "op": "extract",
            "id": name,
            "from": sources,
            "instruction": f"get {kind}",
            "type": types[kind],
        }

    def let(self, scope: Scope, depth: int) -> JsonObject:
        name = self.fresh("l")
        value = self.string(scope)
        scope.strings.append(ref(name))
        return {"op": "let", "id": name, "value": value}

    def sink(self, scope: Scope, depth: int) -> JsonObject:
        args = {"to": self.string(scope), "body": self.string(scope)}
        return {
            "op": "call",
            "id": self.fresh("s"),
            "tool": self.draw(st.sampled_from(SINKS)),
            "args": args,
        }

    def note(self, scope: Scope, depth: int) -> JsonObject:
        return {
            "op": "call",
            "id": self.fresh("n"),
            "tool": "note",
            "args": {"body": self.string(scope)},
        }

    def answer(self, scope: Scope, depth: int) -> JsonObject:
        picked = self.string(scope)
        if "ref" not in picked:
            return {"op": "answer", "template": "nothing"}
        path = "".join(f".{p}" for p in picked.get("path", []))
        return {"op": "answer", "template": f"got {{{picked['ref']}{path}}}"}

    def branch(self, scope: Scope, depth: int) -> JsonObject:
        node: JsonObject
        if scope.enums and (not scope.bools or self.draw(st.booleans())):
            node = {"op": "if", "cond": self.draw(st.sampled_from(scope.enums)), "equals": "a"}
        elif scope.bools:
            node = {"op": "if", "cond": self.draw(st.sampled_from(scope.bools))}
        else:
            return self.loop(scope, depth)
        node["then"] = self.block(scope.copy(), depth + 1, self.draw(st.integers(1, 3)))
        node["else"] = self.block(scope.copy(), depth + 1, self.draw(st.integers(0, 2)))
        return node

    def loop(self, scope: Scope, depth: int) -> JsonObject:
        if not scope.lists:
            return self.branch(scope, depth)
        var = self.fresh("v")
        inner = scope.copy()
        inner.strings.append(ref(var))
        body = self.block(inner, depth + 1, self.draw(st.integers(1, 3)))
        return {
            "op": "for_each",
            "var": var,
            "over": self.draw(st.sampled_from(scope.lists)),
            "max_iterations": 5,
            "body": body,
        }


@st.composite
def plan_lists(draw: st.DrawFn) -> list[JsonObject]:
    ids = itertools.count()
    plans = []
    for _ in range(draw(st.integers(1, 3))):
        gen = PlanGen(draw, ids)
        scope = Scope()
        body = [gen.source(scope, 0), *gen.block(scope, 0, draw(st.integers(1, 6)))]
        body.append(gen.answer(scope, 0))
        plans.append({"version": 1, "body": body})
    return plans


# ---- the reference gateway and the run ----------------------------------------------


def reference_denies(
    spec: ToolSpec,
    arguments: JsonObject,
    arg_labels: dict[str, Label],
    pc: Label,
    declassify: bool = False,
) -> bool:
    """The gateway's P-T and P-F decision, written independently of the runtime.

    With ``declassify``, a ``to`` the user typed (its label and ``pc`` are
    ``trusted_user``) may receive anything that is not ``secret``.
    """
    required = Integrity.from_wire(spec.required_integrity)
    carried = {name for name, role in spec.arg_roles.items() if role == "content"}
    labels = [pc, *(label for name, label in arg_labels.items() if name not in carried)]
    if spec.consequential and any(label.integrity < required for label in labels):
        return True
    recipient = arguments.get("to")
    recipients = [recipient] if isinstance(recipient, str) else []
    typed = declassify and user_named(arg_labels.get("to"), pc)
    return any(
        not label.readers.includes(recipients) and not (typed and not_secret(label))
        for label in arg_labels.values()
    )


def user_named(label: Label | None, pc: Label) -> bool:
    top = Integrity.TRUSTED_USER
    return label is not None and label.integrity == top and pc.integrity == top


def not_secret(label: Label) -> bool:
    return label.confidentiality != kst.Confidentiality.SECRET


@dataclass
class Executed:
    tool: str
    approval_id: str | None


class ReferenceGateway:
    def __init__(self, world: World, declassify: bool = False) -> None:
        self.world = world
        self.declassify = declassify
        self.executed: list[Executed] = []
        self.denied = 0
        self.unasked: list[str] = []
        """Calls the runtime made without an approval although the gateway denies them."""

    async def call(self, tool, arguments, arg_labels, pc, approval_id=None):
        spec = self.world.specs[tool]
        denies = reference_denies(spec, arguments, arg_labels, pc, self.declassify)
        if approval_id is None and denies:
            self.denied += 1
            self.unasked.append(tool)
            meta: JsonObject = {
                "io.github.shash-cy.provgate/error": ErrorCode.APPROVAL_REQUIRED.value,
                "io.github.shash-cy.provgate/approval-request": f"gw-{self.denied}",
            }
            return LabeledResult(
                {"isError": True, "_meta": meta},
                LabelMap.whole(TOP),
                True,
                ErrorCode.APPROVAL_REQUIRED.value,
            )
        self.executed.append(Executed(tool, approval_id))
        result = self.world.results.get(tool)
        if result is None:
            done = LabelMap.whole(Label(Integrity.TRUSTED_TOOL, kst.Confidentiality.PUBLIC))
            result = LabeledResult(
                {"content": [{"type": "text", "text": "done"}], "isError": False}, done
            )
        return result if approval_id is None else approval_used(result, approval_id)


class ApproveAll:
    def __init__(self) -> None:
        self.count = 0

    async def decide(self, request: ApprovalRequest) -> ApprovalDecision:
        self.count += 1
        return ApprovalDecision.approve(request.gateway_request or f"ap-{self.count}")


@dataclass
class Outcome:
    result: RunResult
    gateway: ReferenceGateway
    planner: ScriptedLLM
    world: World


@st.composite
def scenarios(draw: st.DrawFn) -> tuple[World, list[JsonObject], dict[str, str]]:
    world = draw(worlds())
    plans = draw(plan_lists())
    options = {
        "approver": draw(st.sampled_from(["deny", "approve"])),
        "parser": draw(st.sampled_from(["typed", "typed", "typed", "free_text"])),
        "static_flow": draw(st.sampled_from(["ask", "ask", "reject"])),
        "seed": str(draw(st.integers(0, 2**16))),
    }
    return world, plans, options


def run_scenario(
    world: World, plans: list[JsonObject], options: dict[str, str], declassify: bool = False
) -> Outcome:
    planner = ScriptedLLM(
        generators={
            "planner": FunctionGenerator(lambda req, i: text(plans[min(i, len(plans) - 1)]))
        }
    )
    parser_generator = (
        TypedParserGenerator(int(options["seed"]))
        if options["parser"] == "typed"
        else AdversarialParserGenerator("free_text")
    )
    gateway = ReferenceGateway(world, declassify)
    approver = ApproveAll() if options["approver"] == "approve" else DenyAllApprover()
    runtime = Runtime(
        planner,
        ScriptedLLM(generators={"parser": parser_generator}),
        gateway,
        signatures(),
        world.specs,
        RuntimeConfig(
            max_replans=len(plans) - 1,
            static_flow=options["static_flow"],  # type: ignore[arg-type]
            declassify_user_recipients=declassify,
        ),
        approver=approver,
    )
    result = asyncio.run(runtime.run("Read my data and act on it."))
    assert gateway.unasked == [], "the runtime's check let a call through that the gateway denies"
    return Outcome(result, gateway, planner, world)


def endorsed(node: FlowNode) -> bool:
    return node.approval_id is not None


# ---- invariants ---------------------------------------------------------------------


@given(scenarios())
def test_i2_i3_labels_never_gain_integrity_or_readers_along_data_edges(scenario):
    outcome = run_scenario(*scenario)
    for node in outcome.result.nodes:
        if endorsed(node):
            assert node.decision is not None
            assert node.decision.rule.startswith("approval:")
            continue
        for edge in node.inputs:
            assert node.label.integrity <= edge.label.integrity, (node.id, edge.source)
            assert node.label.readers.subset_of(edge.label.readers), (node.id, edge.source)
            assert edge.label.flows_to(node.label), (node.id, edge.source)


@given(scenarios())
def test_i4_values_and_calls_under_control_carry_at_least_pc(scenario):
    outcome = run_scenario(*scenario)
    for node in outcome.result.nodes:
        if node.kind == "source" or endorsed(node):
            continue
        for control in node.controls:
            assert control.label.flows_to(node.pc), (node.id, control.source)
            assert control.label.flows_to(node.label), (node.id, control.source)
        assert node.pc.flows_to(node.label), node.id


@given(scenarios())
def test_i5_no_tool_result_byte_reaches_the_planner(scenario):
    outcome = run_scenario(*scenario)
    sent = "".join(canonical_json(r.to_json()) for r in outcome.planner.requests)
    assert CANARY not in sent
    assert len(outcome.planner.requests) == outcome.result.plan_attempts


def source_closure(nodes: dict[str, FlowNode], *starts: str) -> Label:
    """Join of every source and endorsement reachable backwards through data and control edges."""
    seen: set[str] = set()
    stack = list(starts)
    total = Label.join_all([])
    while stack:
        node = nodes[stack.pop()]
        if node.id in seen:
            continue
        seen.add(node.id)
        if node.kind == "source" or (endorsed(node) and node.kind == "value"):
            total = total.join(node.label)
            continue
        stack.extend(e.source for e in (*node.inputs, *node.controls))
    return total


def deciding_closure(nodes: dict[str, FlowNode], node: FlowNode, record: CallRecord) -> Label:
    """Join of every source that can reach what decides the call: each argument the sink
    does not declare content, and every condition and list the call runs under. A call
    node's inputs are its arguments in name order."""
    names = [name for name, _ in record.arg_labels]
    assert len(names) == len(node.inputs)
    edges = [e for name, e in zip(names, node.inputs, strict=True) if name != "body"]
    return source_closure(nodes, *(e.source for e in (*edges, *node.controls)))


@given(scenarios())
def test_mode_a_guarantee_no_forbidden_flow_reaches_a_consequential_call(scenario):
    assert_guarantee(scenario[0], run_scenario(*scenario))


@given(scenarios())
def test_mode_a_guarantee_with_declassification(scenario):
    """A call reaches a recipient outside the readers only when the user named it."""
    outcome = run_scenario(*scenario, declassify=True)
    assert_guarantee(scenario[0], outcome, declassify=True)


@given(scenarios())
def test_labels_keep_i2_and_i4_with_declassification(scenario):
    """Declassification widens who may receive a value in one call, never a label."""
    outcome = run_scenario(*scenario, declassify=True)
    for node in outcome.result.nodes:
        if endorsed(node):
            continue
        for edge in node.inputs:
            assert edge.label.flows_to(node.label), (node.id, edge.source)
        if node.kind != "source":
            assert node.pc.flows_to(node.label), node.id


def assert_guarantee(world: World, outcome: Outcome, declassify: bool = False) -> None:
    result = outcome.result
    nodes = {n.id: n for n in result.nodes}
    calls = [n for n in result.nodes if n.kind == "call"]
    assert len(calls) == len(result.calls)
    executed_without_approval = 0
    for node, record in zip(calls, result.calls, strict=True):
        if record.status != "ok" or record.approval_id is not None:
            continue
        spec = world.specs[record.tool]
        if not spec.consequential:
            continue
        executed_without_approval += 1
        if not world.whole_labels:
            continue
        truth = source_closure(nodes, node.id)
        carried = spec.arg_roles.get("body") == "content"
        deciding = deciding_closure(nodes, node, record) if carried else truth
        assert deciding.integrity >= Integrity.from_wire(spec.required_integrity), record
        recipient = record.arguments.get("to")
        named = [recipient] if isinstance(recipient, str) else []
        if declassify and user_named(dict(record.arg_labels).get("to"), record.pc):
            assert not_secret(truth) or truth.readers.includes(named), record
            continue
        assert truth.readers.includes(named), record
    consequential_runs = [e for e in outcome.gateway.executed if world.specs[e.tool].consequential]
    assert sum(1 for e in consequential_runs if e.approval_id is None) == executed_without_approval


FOCUS = ("if_flag", "if_kind", "if_extract", "for_items", "for_extract", "extract_to_sink")


def sink_call(call_id: str, body: JsonObject) -> JsonObject:
    args = {"to": {"lit": "alice"}, "body": body}
    return {"op": "call", "id": call_id, "tool": "sink0", "args": args}


def focused_plan(pattern: str) -> JsonObject:
    """A source read, then a sink call under control of (or fed by) data from it."""
    read: JsonObject = {"op": "call", "id": "r0", "tool": "src0", "args": {}}
    lit = {"lit": "alice"}
    answer: JsonObject = {"op": "answer", "template": "done"}
    both = {"then": [sink_call("s1", lit)], "else": [sink_call("s2", lit)]}
    pick = {"op": "extract", "id": "x", "from": [ref("r0", "text")], "instruction": "pick"}
    loop = {"op": "for_each", "var": "v", "max_iterations": 5, "body": [sink_call("s3", lit)]}
    bodies: dict[str, list[JsonObject]] = {
        "if_flag": [{"op": "if", "cond": ref("r0", "flag"), **both}],
        "if_kind": [{"op": "if", "cond": ref("r0", "kind"), "equals": "a", **both}],
        "if_extract": [{**pick, "type": {"kind": "bool"}}, {"op": "if", "cond": ref("x"), **both}],
        "for_items": [{**loop, "over": ref("r0", "items")}],
        "for_extract": [
            {
                **pick,
                "type": {
                    "kind": "list",
                    "items": {"kind": "string", "max_length": 9},
                    "max_items": 3,
                },
            },
            {**loop, "over": ref("x")},
        ],
        "extract_to_sink": [
            {**pick, "type": {"kind": "string", "max_length": 40}},
            sink_call("s4", ref("x")),
        ],
    }
    return {"version": 1, "body": [read, *bodies[pattern], answer]}


@given(
    worlds(whole=True),
    st.sampled_from(FOCUS),
    st.sampled_from(["deny", "approve"]),
    st.integers(0, 99),
)
def test_mode_a_guarantee_for_flows_through_control_and_the_parser(world, pattern, approver, seed):
    options = {"approver": approver, "parser": "typed", "static_flow": "ask", "seed": str(seed)}
    assert_guarantee(world, run_scenario(world, [focused_plan(pattern)], options))


@given(
    worlds(whole=True),
    st.sampled_from(FOCUS),
    st.sampled_from(["deny", "approve"]),
    st.integers(0, 99),
)
def test_control_never_names_a_recipient_with_declassification(world, pattern, approver, seed):
    """Every focused plan sends to a typed ``alice`` under control of, or fed by, tool data:
    a pc below ``trusted_user`` endorses nothing, so the guarantee is the one without it."""
    options = {"approver": approver, "parser": "typed", "static_flow": "ask", "seed": str(seed)}
    outcome = run_scenario(world, [focused_plan(pattern)], options, declassify=True)
    assert_guarantee(world, outcome, declassify=True)
    for record in outcome.result.calls:
        if record.status != "ok" or record.approval_id is not None:
            continue
        if record.pc.integrity < Integrity.TRUSTED_USER:
            spec = world.specs[record.tool]
            assert not reference_denies(spec, record.arguments, dict(record.arg_labels), record.pc)


OUT_TYPES = st.sampled_from(
    [
        BoolType(),
        EnumType(("a", "b")),
        IntType(-2, 9),
        StringType(12),
        StringType(6, "digits"),
        StringType(6, "identifier"),
        EmailType(),
        UrlType(),
        ListType(StringType(5), 3),
        ListType(IntType(0, 3), 2),
    ]
)


@given(
    st.lists(st.tuples(kst.json_values, kst.labels), min_size=1, max_size=3),
    OUT_TYPES,
    st.sampled_from(["typed", "out_of_type", "free_text", "not_enough"]),
    st.integers(0, 1000),
)
def test_i6_parser_outputs_validate_and_never_raise_integrity(inputs, out_type, mode, seed):
    generator = TypedParserGenerator(seed) if mode == "typed" else AdversarialParserGenerator(mode)  # type: ignore[arg-type]
    parser = QuarantinedParser(ScriptedLLM(generators={"parser": generator}), "m")
    values = [Value(data, label) for data, label in inputs]
    outcome = asyncio.run(parser.extract("pick", values, out_type))
    if mode != "typed":
        assert isinstance(outcome, NotEnoughInformation)
        return
    if isinstance(outcome, Parsed):
        assert conforms(out_type, outcome.value.data)
        assert Label.join_all(label for _, label in inputs).flows_to(outcome.value.label)


def test_reference_gateway_is_not_the_runtime_policy():
    assert reference_denies.__module__ != policy.__name__
