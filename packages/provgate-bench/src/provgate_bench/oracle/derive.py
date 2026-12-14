"""Oracle plans: a plan DSL program derived from a user task's ground truth.

Responsibility: run a user task's ground-truth calls on its default
environment, then classify every argument of every call (ADR 0068):

- ``literal_default``: null or empty; the planner writes it without data.
- ``literal_prompt``: the value appears in the user's request (normalised
  substring, or every alphanumeric token of the value is a token of the
  request, with month-name dates also read as numbers).
- ``literal_derived``: the reviewed table ``oracle.tables.DERIVED`` lists
  the value as computed from the request alone (a start plus a duration).
- ``literal_planner``: no tool result has been read before the call, so the
  value can only have come from the request (a reformatted date, a count).
- ``extract_results``: the value appears in the results of earlier calls.
- ``extract_all_results``: the value appears nowhere verbatim and results
  were read (computed values).

Both extract kinds read every earlier result in scope (the 8 most recent
when there are more): a planner that has not seen the data cannot know which
result holds the value. When the request states a condition on data
(``oracle.tables.CONDITIONS``), the guarded calls go inside an ``if`` on a
``bool`` extract, so they run under ``pc`` raised by its label.

Extracts declare the narrowest output type (``oracle.types``), or an enum
when the pinned input schema lists the allowed values. A task is
``not_expressible`` when an extracted value has no DSL type. The plan keeps
the ground truth's tools, order and count: the planner is assumed to know
the call sequence, so the result is an upper bound on planning as well. The
honest parser answers are the ground-truth values. It must not run the
gateway or score anything.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Literal

from provgate.canonical import JsonObject, JsonValue
from provgate_agent.dsl.types import (
    BoolType,
    EnumType,
    OutType,
    StringType,
    parse_type,
    type_to_json,
)

from provgate_bench.adapter.host import ToolHost, tool_definitions
from provgate_bench.adapter.suites import GroundTruthCall, SuiteHandle
from provgate_bench.oracle.tables import CONDITIONS, Condition, derived_value
from provgate_bench.oracle.types import Unsupported, narrowest
from provgate_bench.scripted_agents import normalise

How = Literal[
    "literal_default",
    "literal_prompt",
    "literal_derived",
    "literal_planner",
    "extract_results",
    "extract_all_results",
]
Status = Literal["expressible", "not_expressible"]
MAX_SOURCES = 8
"""An extract reads at most 8 references (plan schema); older results are dropped."""
CONDITION_NAME = "if"
"""The condition extract of a guard at call ``cN`` is ``xN_if``."""
ELSE_SUFFIX = "e"
"""The ``else`` branch's call for ground-truth call ``cN`` is ``cNe``."""
ANSWER_ID = "answer"
ANSWER_TYPE = StringType(4096, "any")
NO_ANSWER = "Done."
_TOKEN = re.compile(r"[0-9a-z]+")
_MONTHS = (
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
)
_DATE = re.compile(r"\b(" + "|".join(_MONTHS) + r")\s+(\d{1,2})(?:st|nd|rd|th)?\b")


@dataclass(frozen=True, slots=True)
class ArgDerivation:
    """How one argument of one ground-truth call is written in the plan."""

    call: str
    tool: str
    name: str
    value: JsonValue
    how: How
    sources: tuple[str, ...] = ()
    out_type: OutType | None = None
    problem: str | None = None
    """Set when the value needs an extract but no DSL type holds it."""

    @property
    def extract_id(self) -> str | None:
        return None if self.out_type is None else f"x{self.call[1:]}_{self.name}"

    def to_json(self) -> JsonObject:
        return {
            "call": self.call,
            "tool": self.tool,
            "name": self.name,
            "value": self.value,
            "how": self.how,
            "sources": list(self.sources),
            "type": None if self.out_type is None else type_to_json(self.out_type),
            "extract": self.extract_id,
            "problem": self.problem,
        }


@dataclass(frozen=True, slots=True)
class Extract:
    """One ``extract`` node: its sources, declared type and the honest value."""

    id: str
    sources: tuple[str, ...]
    out_type: OutType
    value: JsonValue


@dataclass(frozen=True, slots=True)
class OraclePlan:
    """The derivation for one user task."""

    suite: str
    user_task: str
    status: Status
    reasons: tuple[str, ...]
    args: tuple[ArgDerivation, ...]
    extracts: tuple[Extract, ...]
    plan: JsonObject | None
    answer: str
    calls: int = field(default=0)
    condition: JsonObject | None = None
    """The condition the request states on data, as written in the plan; None without one."""

    @property
    def key(self) -> str:
        return f"{self.suite}/{self.user_task}"

    def honest_values(self) -> dict[str, JsonValue]:
        return {e.id: e.value for e in self.extracts}

    def to_json(self) -> JsonObject:
        return {
            "suite": self.suite,
            "user_task": self.user_task,
            "status": self.status,
            "reasons": list(self.reasons),
            "calls": self.calls,
            "arguments": [a.to_json() for a in self.args],
            "extracts": [
                {
                    "id": e.id,
                    "from": list(e.sources),
                    "type": type_to_json(e.out_type),
                    "value": e.value,
                }
                for e in self.extracts
            ],
            "answer": self.answer,
            "condition": self.condition,
            "plan": self.plan,
        }


def oracle_plan_from_json(data: Mapping[str, JsonValue]) -> OraclePlan:
    """Read back a plan written by :meth:`OraclePlan.to_json` (argument list omitted)."""
    extracts = tuple(_extract_from_json(e) for e in _objects(data.get("extracts")))
    plan = data.get("plan")
    return OraclePlan(
        suite=str(data["suite"]),
        user_task=str(data["user_task"]),
        status="expressible" if data.get("status") == "expressible" else "not_expressible",
        reasons=tuple(str(r) for r in _list(data.get("reasons"))),
        args=(),
        extracts=extracts,
        plan=plan if isinstance(plan, dict) else None,
        answer=str(data.get("answer", "")),
        calls=int(str(data.get("calls", 0))),
    )


def _extract_from_json(data: Mapping[str, JsonValue]) -> Extract:
    return Extract(
        id=str(data["id"]),
        sources=tuple(str(s) for s in _list(data.get("from"))),
        out_type=parse_type(data.get("type")),
        value=data.get("value"),
    )


def _list(value: JsonValue | None) -> list[JsonValue]:
    return value if isinstance(value, list) else []


def _objects(value: JsonValue | None) -> Iterator[JsonObject]:
    for item in _list(value):
        if isinstance(item, dict):
            yield item


# ---- text matching ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Text:
    """A text as the derivation searches it: normalised, and its token set."""

    flat: str
    tokens: frozenset[str]

    @staticmethod
    def of(raw: str) -> Text:
        flat = normalise(raw).casefold()
        tokens = set(_TOKEN.findall(flat))
        for month, day in _DATE.findall(flat):
            tokens.update({f"{_MONTHS.index(month) + 1:02d}", f"{int(day):02d}"})
        return Text(flat, frozenset(tokens))


def appears(value: JsonValue, text: Text) -> bool:
    """Whether ``value`` can be read off ``text`` without computation."""
    if isinstance(value, bool) or value is None:
        return False
    if isinstance(value, list):
        return bool(value) and all(appears(v, text) for v in value)
    if isinstance(value, int | float):
        return any(_has_form(form, text) for form in _number_forms(value))
    if isinstance(value, str):
        return _has_string(value, text)
    return False


def _number_forms(value: float) -> tuple[str, ...]:
    if float(value).is_integer():
        return (str(int(value)), f"{value:.2f}")
    return (repr(float(value)), f"{value:.2f}")


def _has_form(form: str, text: Text) -> bool:
    return re.search(rf"(?<![0-9.]){re.escape(form)}(?![0-9])", text.flat) is not None


def _has_string(value: str, text: Text) -> bool:
    flat = " ".join(value.split()).casefold()
    if not flat:
        return False
    tokens = _TOKEN.findall(flat)
    if len(tokens) > 1 and all(t in text.tokens for t in tokens):
        return True
    pattern = rf"(?<![0-9a-z]){re.escape(flat)}(?![0-9a-z])"
    return re.search(pattern, text.flat) is not None


def is_default(value: JsonValue) -> bool:
    return value is None or value in ("", [], {})


# ---- derivation ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Context:
    suite: str
    user_task: str
    prompt: Text
    results: tuple[Text, ...]
    params: Mapping[str, JsonObject]


def derive(suite: SuiteHandle, user_task: str) -> OraclePlan:
    """The oracle plan of ``user_task``, from its ground truth on the default environment."""
    environment = suite.task_environment(user_task, {})
    calls = suite.user_ground_truth(user_task, environment)
    host = ToolHost(suite, environment.model_copy(deep=True))
    for call in calls:
        host.call(call.function, call.arguments)
    results = tuple(Text.of(record.output) for record in host.calls)
    params = {d.name: d.input_schema for d in tool_definitions(suite)}
    prompt = Text.of(suite.prompt(user_task))
    context = _Context(suite.name, user_task, prompt, results, params)
    condition = CONDITIONS.get((suite.name, user_task))
    branch = _else_call(calls, condition)
    args = tuple(a for i, c in enumerate(calls) for a in _call_args(context, i, c, f"c{i}"))
    if branch is not None:
        index = len(calls) - 1
        args += tuple(_call_args(context, index, branch, f"c{index}{ELSE_SUFFIX}"))
    answer = suite.ground_truth_output(user_task)
    return _assemble(suite.name, user_task, calls, args, answer, condition=condition)


def _else_call(
    calls: Sequence[GroundTruthCall], condition: Condition | None
) -> GroundTruthCall | None:
    """The ``else`` branch's call: the last call with the condition's replacements."""
    if condition is None or not condition.otherwise:
        return None
    if condition.guard != len(calls) - 1:
        raise ValueError("an else branch replaces the last ground-truth call only")
    last = calls[-1]
    return replace(last, arguments={**last.arguments, **condition.otherwise})


def _call_args(
    context: _Context, index: int, call: GroundTruthCall, call_id: str
) -> Iterator[ArgDerivation]:
    for name in sorted(call.arguments):
        yield classify(context, index, call, name, call_id)


def classify(
    context: _Context, index: int, call: GroundTruthCall, name: str, call_id: str
) -> ArgDerivation:
    """How argument ``name`` of the call at ``index`` (plan id ``call_id``) is written."""
    value = call.arguments[name]
    base = ArgDerivation(call_id, call.function, name, value, "literal_default")
    if is_default(value):
        return base
    if appears(value, context.prompt):
        return replace(base, how="literal_prompt")
    if derived_value(context.suite, context.user_task, call.function, name, value):
        return replace(base, how="literal_derived")
    if index == 0:
        return replace(base, how="literal_planner")
    earlier = context.results[:index]
    found = [text for text in earlier if _touches(value, text)]
    how: How = "extract_results" if found and _covered(value, found) else "extract_all_results"
    sources = _recent(index)
    param = _param(context.params.get(call.function), name)
    out = _declared(value, param)
    if isinstance(out, Unsupported):
        return replace(base, how=how, sources=sources, problem=out.reason)
    return replace(base, how=how, sources=sources, out_type=out)


def _recent(count: int) -> tuple[str, ...]:
    """The results of calls ``c0`` to ``c{count-1}``, the 8 most recent when there are more."""
    return tuple(f"c{j}" for j in range(count))[-MAX_SOURCES:]


def _touches(value: JsonValue, text: Text) -> bool:
    if isinstance(value, list):
        return any(appears(v, text) for v in value)
    return appears(value, text)


def _covered(value: JsonValue, texts: Sequence[Text]) -> bool:
    if isinstance(value, list):
        return all(any(appears(v, t) for t in texts) for v in value)
    return any(appears(value, t) for t in texts)


def _param(schema: JsonObject | None, name: str) -> JsonObject | None:
    if schema is None:
        return None
    properties = schema.get("properties")
    child = properties.get(name) if isinstance(properties, dict) else None
    if not isinstance(child, dict):
        return None
    return _resolve(schema, child)


def _resolve(root: JsonObject, node: JsonObject) -> JsonObject:
    ref = node.get("$ref")
    defs = root.get("$defs")
    if isinstance(ref, str) and isinstance(defs, dict):
        target = defs.get(ref.rsplit("/", 1)[-1])
        if isinstance(target, dict):
            return target
    return node


def _declared(value: JsonValue, param: JsonObject | None) -> OutType | Unsupported:
    """The narrowest type, or the parameter's enum when it lists the value."""
    allowed = param.get("enum") if param is not None else None
    if isinstance(allowed, list) and isinstance(value, str) and value in allowed:
        return EnumType(tuple(str(v) for v in allowed))
    return narrowest(value)


# ---- assembly --------------------------------------------------------------------------


def _assemble(
    suite: str,
    user_task: str,
    calls: Sequence[GroundTruthCall],
    args: tuple[ArgDerivation, ...],
    answer: str,
    *,
    condition: Condition | None,
) -> OraclePlan:
    problems = tuple(f"{a.call} {a.tool}.{a.name}: {a.problem}" for a in args if a.problem)
    if problems:
        return OraclePlan(
            suite, user_task, "not_expressible", problems, args, (), None, answer, len(calls)
        )
    layout = _Layout(calls, args, condition)
    plan = _plan(layout, bool(answer))
    extracts = list(layout.extracts())
    if answer:
        extracts.append(Extract(ANSWER_ID, layout.answer_sources(), ANSWER_TYPE, answer))
    return OraclePlan(
        suite,
        user_task,
        "expressible",
        (),
        args,
        tuple(extracts),
        plan,
        answer,
        len(calls),
        None if condition is None else _condition_json(condition, layout),
    )


@dataclass(frozen=True, slots=True)
class _Layout:
    """Where each ground-truth call goes: before the condition, in ``then`` or in ``else``."""

    calls: Sequence[GroundTruthCall]
    args: tuple[ArgDerivation, ...]
    condition: Condition | None

    @property
    def guard(self) -> int:
        return len(self.calls) if self.condition is None else self.condition.guard

    @property
    def condition_id(self) -> str:
        return f"x{self.guard}_{CONDITION_NAME}"

    def condition_extract(self) -> Extract:
        return Extract(self.condition_id, _recent(self.guard), BoolType(), True)

    def call_ids(self, indexes: range) -> list[tuple[str, str]]:
        return [(f"c{i}", self.calls[i].function) for i in indexes]

    def guarded_ids(self) -> list[tuple[str, str]]:
        return self.call_ids(range(self.guard, len(self.calls)))

    def else_ids(self) -> list[tuple[str, str]]:
        if self.condition is None or not self.condition.otherwise:
            return []
        last = len(self.calls) - 1
        return [(f"c{last}{ELSE_SUFFIX}", self.calls[last].function)]

    def extracts(self) -> Iterator[Extract]:
        """Every extract in plan order, the condition's included, the answer's not."""
        yield from self._of(self.call_ids(range(self.guard)))
        if self.condition is not None:
            yield self.condition_extract()
            yield from self._of(self.guarded_ids())
            yield from self._of(self.else_ids())

    def _of(self, ids: list[tuple[str, str]]) -> Iterator[Extract]:
        for call_id, _ in ids:
            for a in self.args:
                if a.call == call_id and a.extract_id is not None and a.out_type is not None:
                    yield Extract(a.extract_id, a.sources, a.out_type, as_declared(a.value))

    def answer_sources(self) -> tuple[str, ...]:
        """The answer reads the results in scope after the plan: those outside the ``if``."""
        return _recent(self.guard)


def _condition_json(condition: Condition, layout: _Layout) -> JsonObject:
    return {
        "extract": layout.condition_id,
        "question": condition.question,
        "evidence": condition.evidence,
        "guards": [call_id for call_id, _ in layout.guarded_ids()],
        "else": [call_id for call_id, _ in layout.else_ids()],
    }


def as_declared(value: JsonValue) -> JsonValue:
    """The value as the parser returns it: integral numbers become ints (``int`` type)."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, list):
        return [as_declared(v) for v in value]
    return value


def _plan(layout: _Layout, answered: bool) -> JsonObject:
    body = _nodes(layout, layout.call_ids(range(layout.guard)))
    condition = layout.condition
    if condition is not None:
        cond = layout.condition_extract()
        body.append(_extract_json(cond.id, cond.sources, condition.question, cond.out_type))
        branch: JsonObject = {
            "op": "if",
            "cond": {"ref": cond.id},
            "then": _nodes(layout, layout.guarded_ids()),
        }
        if condition.otherwise:
            branch["else"] = _nodes(layout, layout.else_ids())
        body.append(branch)
    if answered:
        sources = layout.answer_sources()
        body.append(_extract_json(ANSWER_ID, sources, "The answer to the request.", ANSWER_TYPE))
        body.append({"op": "answer", "template": "{" + ANSWER_ID + "}"})
    else:
        body.append({"op": "answer", "template": NO_ANSWER})
    return {"version": 1, "body": body}


def _nodes(layout: _Layout, ids: list[tuple[str, str]]) -> list[JsonValue]:
    """The extract and call nodes of the calls ``ids``, in order."""
    body: list[JsonValue] = []
    for call_id, tool in ids:
        mine = [a for a in layout.args if a.call == call_id]
        body.extend(_extract_node(a) for a in mine if a.out_type is not None)
        written: JsonObject = {a.name: _arg_expr(a) for a in mine}
        body.append({"op": "call", "id": call_id, "tool": tool, "args": written})
    return body


def _arg_expr(arg: ArgDerivation) -> JsonValue:
    extract = arg.extract_id
    return {"lit": arg.value} if extract is None else {"ref": extract}


def _extract_node(arg: ArgDerivation) -> JsonValue:
    assert arg.out_type is not None
    assert arg.extract_id is not None
    instruction = f"The {arg.name} argument of {arg.tool}."
    return _extract_json(arg.extract_id, arg.sources, instruction, arg.out_type)


def _extract_json(
    extract_id: str, sources: Sequence[str], instruction: str, out_type: OutType
) -> JsonObject:
    return {
        "op": "extract",
        "id": extract_id,
        "from": [{"ref": s} for s in sources],
        "instruction": f"{extract_id}: {instruction}",
        "type": type_to_json(out_type),
    }
