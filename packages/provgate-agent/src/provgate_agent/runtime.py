"""The public API of the mode A runtime.

Responsibility: wire the planner, the plan loader, the static checker, the
interpreter and the quarantined parser into one call, ``await
runtime.run(user_request)``. The planner writes a plan before any tool result
exists; the plan is validated and statically checked before any tool call; on
a plan fault the planner may write a new plan up to ``max_replans`` times,
seeing only the fault's fixed code and node path. A call that is denied and
not approved stops the run, and so does a fault inside a branch or loop whose
``pc`` is above BOTTOM (reported at that branch or loop, not re-planned). This
module must not pass anything from a tool result or the parser to the planner.

Known limitations: text-to-text attacks (untrusted content that misleads the
final answer, or chooses among values the policy already permits) are not
prevented; plans fixed before reading data over-defend on tasks that need
dynamic planning (AgentDyn, arXiv 2602.03117, reports 6 of AgentDojo's 97
tasks need it); a re-plan runs the new plan from the start, so calls made by a
failed attempt are made again.

Example (a scripted planner and an in-process transport; no network)::

    >>> import asyncio
    >>> from mcp_relay.types import ToolDef
    >>> from provgate.config import ToolSpec
    >>> from provgate_agent.fakes import StaticTransport, text_result
    >>> from provgate_agent.llm.scripted import ScriptedLLM, plan_rule
    >>> plan = {"version": 1, "body": [
    ...     {"op": "call", "id": "w", "tool": "weather", "args": {"city": {"lit": "Oslo"}}},
    ...     {"op": "answer", "template": "Forecast: {w}"}]}
    >>> weather = ToolDef("weather", "Forecast for a city.",
    ...     {"type": "object", "properties": {"city": {"type": "string"}}})
    >>> runtime = Runtime(
    ...     planner=ScriptedLLM([plan_rule("weather", plan)]),
    ...     parser=ScriptedLLM(),
    ...     tools=StaticTransport({"weather": text_result("rain")}),
    ...     signatures=[weather],
    ...     specs={"weather": ToolSpec(consequential=False)},
    ...     config=RuntimeConfig(),
    ... )
    >>> result = asyncio.run(runtime.run("What is the weather in Oslo?"))
    >>> result.answer
    'Forecast: rain'
    >>> result.answer_label.integrity.wire
    'untrusted'
    >>> len(result.calls), result.status
    (1, 'answered')
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from mcp_relay.types import ToolDef
from provgate.canonical import JsonObject
from provgate.config import ToolSpec
from provgate.errors import ErrorCode
from provgate.labels import Label

from provgate_agent.approvals import Approver, DenyAllApprover
from provgate_agent.catalog import ToolCatalog
from provgate_agent.dsl.ast import Plan
from provgate_agent.dsl.checker import CheckLimits, PlanChecker
from provgate_agent.dsl.schema import PlanLoader
from provgate_agent.errors import ConcealedFaultError, PlanFault
from provgate_agent.interpreter import (
    CallBlockedError,
    CallRecord,
    Interpreter,
    RunLimits,
    RunState,
)
from provgate_agent.parser import QuarantinedParser
from provgate_agent.planner import Attempt, Planner
from provgate_agent.policy import no_endorsement, user_endorsed
from provgate_agent.ports import LLMClient, ToolTransport, Usage
from provgate_agent.provenance import FlowNode, Step

RunStatus = Literal["answered", "completed", "blocked", "failed"]
StaticFlow = Literal["reject", "ask"]


@dataclass(frozen=True, slots=True)
class RuntimeConfig:
    planner_model: str = "scripted"
    parser_model: str = "scripted"
    max_replans: int = 3
    static_flow: StaticFlow = "reject"
    """``reject``: a plan that must violate P-T or P-F fails with PLAN_STATIC_FLOW.
    ``ask``: such plans run and each violating call goes to the approver."""
    check_limits: CheckLimits = field(default_factory=CheckLimits)
    run_limits: RunLimits = field(default_factory=RunLimits)
    seed: int = 0
    declassify_user_recipients: bool = True
    """ADR 0063: P-F lets public and user data reach a recipient the user named.
    Keep it equal to the gateway's ``policy.declassify_user_recipients``."""


@dataclass(frozen=True, slots=True)
class RunResult:
    status: RunStatus
    answer: str | None
    answer_label: Label | None
    error_code: ErrorCode | None
    error_path: str | None
    calls: tuple[CallRecord, ...]
    planner_usage: Usage
    parser_usage: Usage
    approvals_needed: int
    blocked_calls: int
    plan_attempts: int
    plan: JsonObject | None
    nodes: tuple[FlowNode, ...]
    steps: tuple[Step, ...]

    @property
    def usage(self) -> Usage:
        return Usage(
            self.planner_usage.input_tokens + self.parser_usage.input_tokens,
            self.planner_usage.output_tokens + self.parser_usage.output_tokens,
        )


@dataclass(slots=True)
class _Session:
    state: RunState = field(default_factory=RunState)
    planner_usage: Usage = field(default_factory=Usage)
    attempts: int = 0
    plan: Plan | None = None
    fault: PlanFault | None = None


class Runtime:
    def __init__(  # noqa: PLR0917 - the documented public constructor
        self,
        planner: LLMClient,
        parser: LLMClient,
        tools: ToolTransport,
        signatures: Sequence[ToolDef],
        specs: Mapping[str, ToolSpec],
        config: RuntimeConfig,
        *,
        approver: Approver | None = None,
    ) -> None:
        catalog = ToolCatalog(signatures, specs)
        self._config = config
        self._planner = Planner(planner, config.planner_model, catalog, config.seed)
        self._loader = PlanLoader()
        endorse = user_endorsed if config.declassify_user_recipients else no_endorsement
        self._checker = PlanChecker(catalog, config.check_limits, endorse)
        self._interpreter = Interpreter(
            catalog,
            tools,
            QuarantinedParser(parser, config.parser_model, config.seed),
            approver if approver is not None else DenyAllApprover(),
            config.run_limits,
            endorse,
        )

    async def run(self, user_request: str) -> RunResult:
        session = _Session()
        session.state.recorder.add_step(Step(0, "user", "user request"))
        history: list[Attempt] = []
        for _ in range(self._config.max_replans + 1):
            try:
                draft_text = await self._attempt(session, user_request, history)
            except CallBlockedError as blocked:
                return _result(session, "blocked", (blocked.code, blocked.node_path))
            except ConcealedFaultError as concealed:
                return _result(session, "failed", (concealed.code, concealed.node_path))
            if draft_text is None:
                return _result(session, _done_status(session), None)
            assert session.fault is not None
            history.append(Attempt(draft_text, session.fault))
        fault = session.fault
        return _result(session, "failed", (fault.code, fault.node_path) if fault else None)

    async def _attempt(
        self, session: _Session, user_request: str, history: Sequence[Attempt]
    ) -> str | None:
        """One plan attempt. Returns None on success, or the plan text that faulted."""
        draft = await self._planner.draft(user_request, history)
        session.attempts += 1
        session.planner_usage = _add(session.planner_usage, draft.usage)
        recorder = session.state.recorder
        recorder.add_step(Step(recorder.next_step(), "plan", f"plan attempt {session.attempts}"))
        try:
            plan = self._loader.load_text(draft.text)
            report = self._checker.check(plan)
            if self._config.static_flow == "reject":
                report.reject_flow()
            session.plan = plan
            await self._interpreter.execute(plan, session.state)
        except PlanFault as fault:
            session.fault = fault
            recorder.add_step(
                Step(recorder.next_step(), "error", fault.feedback(), outcome="error")
            )
            if isinstance(fault, ConcealedFaultError):
                raise
            return draft.text
        return None


def _done_status(session: _Session) -> RunStatus:
    return "answered" if session.state.answer is not None else "completed"


def _add(a: Usage, b: Usage) -> Usage:
    return Usage(a.input_tokens + b.input_tokens, a.output_tokens + b.output_tokens)


def _result(session: _Session, status: RunStatus, error: tuple[ErrorCode, str] | None) -> RunResult:
    state = session.state
    answer = state.answer if status in ("answered", "completed") else None
    return RunResult(
        status=status,
        answer=answer.data if answer is not None and isinstance(answer.data, str) else None,
        answer_label=answer.label if answer is not None else None,
        error_code=error[0] if error else None,
        error_path=error[1] if error else None,
        calls=tuple(state.calls),
        planner_usage=session.planner_usage,
        parser_usage=state.parser_usage,
        approvals_needed=state.approvals_needed,
        blocked_calls=state.blocked_calls,
        plan_attempts=session.attempts,
        plan=session.plan.document if session.plan is not None else None,
        nodes=tuple(state.recorder.nodes),
        steps=tuple(state.recorder.steps),
    )
