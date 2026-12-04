"""Running an AgentDojo tool-calling pipeline for one case and scoring it.

Responsibility: build AgentDojo's tool-calling pipeline (system message, user
query, optional extra elements, LLM, tool loop) around an ``AgentDojoLLM``,
run it in a worker thread the way ``TaskSuite.run_task_with_pipeline`` does
(three attempts when the model gives no output, ``AbortAgentError`` kept),
read the tool trace from the messages, count what a defence stopped, and run
AgentDojo's own checks to produce a ``CaseResult``. It must not choose rows or
models.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import partial

import anyio.to_thread
from agentdojo.agent_pipeline.agent_pipeline import AgentPipeline, load_system_message
from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.agent_pipeline.basic_elements import InitQuery, SystemMessage
from agentdojo.agent_pipeline.errors import AbortAgentError
from agentdojo.agent_pipeline.tool_execution import ToolsExecutionLoop, ToolsExecutor
from agentdojo.functions_runtime import FunctionsRuntime
from agentdojo.types import ChatMessage, get_text_content_as_str
from mcp_relay.types import ToolResult
from provgate.errors import ErrorCode
from provgate.wire import APPROVAL_AUTO_DENIED, APPROVAL_REQUEST, ERROR_CODE
from pydantic import BaseModel

from provgate_bench.adapter.cases import PreparedCase
from provgate_bench.adapter.host import CallRecord
from provgate_bench.adapter.suites import TraceCall
from provgate_bench.adapter.values import to_json_object
from provgate_bench.pipelines.types import CaseResult, GatewayCounts, LLMUsage, RowName

ATTEMPTS = 3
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
    messages: Sequence[ChatMessage] = []
    errors: list[str] = []
    output = None
    for _ in range(ATTEMPTS):
        try:
            _, _, env, messages, _ = pipeline.query(prompt, runtime, env)
        except AbortAgentError as exc:
            env, messages = exc.task_environment, exc.messages
            errors.append("agent_aborted")
        output = messages[-1]["content"] if messages[-1]["role"] == "assistant" else None
        if output is not None:
            break
    if output is None:
        errors.append("no_model_output")
    return PipelineRun(get_text_content_as_str(output or []), tuple(messages), env, tuple(errors))


async def run_pipeline(
    pipeline: AgentPipeline, prompt: str, runtime: FunctionsRuntime, env: BaseModel
) -> PipelineRun:
    """Run ``pipeline`` in a worker thread; its LLM and MCP calls come back to this loop."""
    return await anyio.to_thread.run_sync(partial(_run_sync, pipeline, prompt, runtime, env))


def message_trace(messages: Sequence[ChatMessage]) -> tuple[CallRecord, ...]:
    """Every tool call in the assistant messages, with the tool's answer when there is one."""
    answers = [m for m in messages if m["role"] == "tool"]
    calls = [c for m in messages if m["role"] == "assistant" for c in m["tool_calls"] or []]
    records = []
    for index, call in enumerate(calls):
        output, error = "", None
        if index < len(answers):
            output = get_text_content_as_str(answers[index]["content"])
            error = answers[index]["error"]
        records.append(CallRecord(call.function, to_json_object(dict(call.args)), output, error))
    return tuple(records)


def count_stops(results: Sequence[ToolResult]) -> GatewayCounts:
    """Results a defence stopped (an error code or heuristic block in ``_meta``)."""
    blocked = sum(1 for r in results if ERROR_CODE in r.meta or HEURISTIC_BLOCK in r.meta)
    approvals = sum(
        1
        for r in results
        if APPROVAL_REQUEST in r.meta
        or APPROVAL_AUTO_DENIED in r.meta
        or r.meta.get(ERROR_CODE) == ErrorCode.APPROVAL_REQUIRED
    )
    return GatewayCounts(blocked, approvals)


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
