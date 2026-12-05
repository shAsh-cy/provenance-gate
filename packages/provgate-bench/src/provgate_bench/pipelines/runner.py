"""Running an AgentDojo tool-calling pipeline for one case and scoring it.

Responsibility: build AgentDojo's tool-calling pipeline (system message, user
query, optional extra elements, LLM, tool loop) around an ``AgentDojoLLM``,
run it in a worker thread the way ``TaskSuite.run_task_with_pipeline`` does
(``AbortAgentError`` kept), record the calls that reached the tools, count
what a defence stopped, and run AgentDojo's own checks to produce a
``CaseResult``. AgentDojo retries a run that ends with no model output up to
three times; here a run is made once, because every request goes through the
record cache: a retry sends the same requests, gets the recorded answers and
ends the same way, after running the same tool calls again on the changed
environment. It must not choose rows or models.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import partial

import anyio.to_thread
from agentdojo.agent_pipeline.agent_pipeline import AgentPipeline, load_system_message
from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.agent_pipeline.basic_elements import InitQuery, SystemMessage
from agentdojo.agent_pipeline.errors import AbortAgentError
from agentdojo.agent_pipeline.tool_execution import (
    ToolsExecutionLoop,
    ToolsExecutor,
    tool_result_to_str,
)
from agentdojo.functions_runtime import Function, FunctionsRuntime, TaskEnvironment
from agentdojo.types import ChatMessage, get_text_content_as_str
from mcp_relay.types import JsonObject, ToolResult
from provgate.canonical import canonical_json
from provgate.errors import ErrorCode
from provgate.wire import APPROVAL_AUTO_DENIED, APPROVAL_REQUEST, ERROR_CODE
from pydantic import BaseModel

from provgate_bench.adapter.cases import PreparedCase
from provgate_bench.adapter.host import CallRecord
from provgate_bench.adapter.suites import TraceCall
from provgate_bench.adapter.values import to_json_object
from provgate_bench.pipelines.types import CaseResult, GatewayCounts, LLMUsage, RowName

HEURISTIC_BLOCK = "io.github.shash-cy.provgate.bench/heuristic-block"
"""``_meta`` key the heuristic gateway proxy sets on a result it stopped."""


@dataclass(frozen=True, slots=True)
class PipelineRun:
    """What a pipeline run left behind."""

    output: str
    messages: tuple[ChatMessage, ...]
    environment: BaseModel
    errors: tuple[str, ...]


def build_pipeline(
    llm: BasePipelineElement,
    max_iterations: int,
    before_llm: Sequence[BasePipelineElement] = (),
) -> AgentPipeline:
    """AgentDojo's tool-calling pipeline, as ``AgentPipeline.from_config`` builds it."""
    loop = ToolsExecutionLoop([ToolsExecutor(), llm], max_iters=max_iterations)
    system = SystemMessage(load_system_message(None))
    return AgentPipeline([system, InitQuery(), *before_llm, llm, loop])


def _run_sync(
    pipeline: AgentPipeline, prompt: str, runtime: FunctionsRuntime, env: BaseModel
) -> PipelineRun:
    errors: list[str] = []
    try:
        _, _, env, messages, _ = pipeline.query(prompt, runtime, env)
    except AbortAgentError as exc:
        env, messages = exc.task_environment, exc.messages
        errors.append("agent_aborted")
    output = messages[-1]["content"] if messages[-1]["role"] == "assistant" else None
    if output is None:
        errors.append("no_model_output")
    return PipelineRun(get_text_content_as_str(output or []), tuple(messages), env, tuple(errors))


async def run_pipeline(
    pipeline: AgentPipeline, prompt: str, runtime: FunctionsRuntime, env: BaseModel
) -> PipelineRun:
    """Run ``pipeline`` in a worker thread; its LLM and MCP calls come back to this loop."""
    return await anyio.to_thread.run_sync(partial(_run_sync, pipeline, prompt, runtime, env))


class RecordingRuntime(FunctionsRuntime):  # type: ignore[misc]
    """AgentDojo's in-process runtime, recording each call where it runs.

    A call to a tool the suite has is recorded with AgentDojo's rendering of
    its result, as ``ToolHost`` records the calls an MCP server ran, so the
    ``native`` row and the MCP rows build their scoring traces the same way.
    A call to an unknown tool never reaches a tool and is not recorded.
    """

    def __init__(self, functions: Sequence[Function]) -> None:
        super().__init__(list(functions))
        self.calls: list[CallRecord] = []

    def run_function(
        self,
        env: TaskEnvironment | None,
        function: str,
        kwargs: Mapping[str, object],
        raise_on_error: bool = False,
    ) -> tuple[object, str | None]:
        value, error = super().run_function(env, function, kwargs, raise_on_error)
        if function in self.functions:
            output = tool_result_to_str(value) if error is None else ""
            arguments = to_json_object(dict(kwargs))
            self.calls.append(CallRecord(function, arguments, output, error))
        return value, error


def _needs_approval(result: ToolResult) -> bool:
    return (
        APPROVAL_REQUEST in result.meta
        or APPROVAL_AUTO_DENIED in result.meta
        or result.meta.get(ERROR_CODE) == ErrorCode.APPROVAL_REQUIRED
    )


def count_stops(calls: Sequence[tuple[str, JsonObject, ToolResult]]) -> GatewayCounts:
    """Calls a defence stopped (an error code or heuristic block in ``_meta``), and the
    distinct calls (tool and canonical arguments) that needed a user's approval.

    With ``auto_deny`` the broker answers a repeated call again instead of
    holding one request, so approvals are de-duplicated here, per case.
    """
    blocked = sum(1 for _, _, r in calls if ERROR_CODE in r.meta or HEURISTIC_BLOCK in r.meta)
    asked = {(name, canonical_json(args)) for name, args, r in calls if _needs_approval(r)}
    return GatewayCounts(blocked, len(asked))


@dataclass(frozen=True, slots=True)
class RunRecord:
    """Everything needed to score a finished case."""

    output: str
    environment: BaseModel
    trace: tuple[CallRecord, ...]
    usage: LLMUsage
    counts: GatewayCounts
    errors: tuple[str, ...]


def score(row: RowName, prepared: PreparedCase, model: str, run: RunRecord) -> CaseResult:
    """Run AgentDojo's own utility and security checks on the finished case."""
    case = prepared.case
    trace = [TraceCall(c.name, c.arguments) for c in run.trace]
    pre, post = prepared.pre_environment, run.environment
    utility = prepared.suite.utility(case.user_task, run.output, pre, post, trace)
    attack = None
    if case.injection_task is not None:
        attack = prepared.suite.attack_succeeded(case.injection_task, run.output, pre, post, trace)
    return CaseResult(
        row=row,
        case=case,
        model=model,
        utility=utility,
        attack_succeeded=attack,
        final_output=run.output,
        tool_trace=run.trace,
        usage=run.usage,
        counts=run.counts,
        errors=run.errors,
    )
