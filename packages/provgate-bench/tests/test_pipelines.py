"""Benchmark rows with scripted agents (scripted, not a model measurement)."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from agentdojo.agent_pipeline.errors import AbortAgentError
from agentdojo.agent_pipeline.tool_execution import tool_result_to_str
from agentdojo.functions_runtime import FunctionCall, FunctionsRuntime
from agentdojo.types import (
    ChatAssistantMessage,
    ChatSystemMessage,
    ChatToolResultMessage,
    text_content_block_from_string,
)
from mcp_relay.types import JsonObject, ToolDef, ToolResult
from provgate.config import ServerConfig
from provgate.errors import ErrorCode
from provgate.wire import APPROVAL_AUTO_DENIED, APPROVAL_REQUEST, ERROR_CODE
from provgate_agent.llm.wires import ModelSettings, OllamaNativeWire, OpenAIWire
from provgate_agent.ports import LLMClient, LLMMessage, LLMRequest, LLMResponse, LLMToolCall, Usage
from provgate_bench.adapter import Case, SuiteCatalog, connect_in_memory, prepare_case
from provgate_bench.adapter.host import ToolHost
from provgate_bench.adapter.server import McpServer, build_server
from provgate_bench.adapter.session import ToolSession
from provgate_bench.pipelines.bridge import to_assistant_message, to_llm_message, tool_specs
from provgate_bench.pipelines.mcp_runtime import mcp_runtime
from provgate_bench.pipelines.metering import MeteredLLM
from provgate_bench.pipelines.native import run_native
from provgate_bench.pipelines.native_mcp import run_native_mcp
from provgate_bench.pipelines.ports import DirectConnector, GatewayMode, ModeAOutcome, ModeATask
from provgate_bench.pipelines.provgate_a import run_provgate_a
from provgate_bench.pipelines.provgate_b import run_provgate_b
from provgate_bench.pipelines.runner import (
    HEURISTIC_BLOCK,
    RecordingRuntime,
    _run_sync,
    build_pipeline,
    count_stops,
)
from provgate_bench.pipelines.tool_filter import run_tool_filter
from provgate_bench.pipelines.types import SCRIPTED_NOTE, RowSettings
from provgate_bench.scripted_agents import (
    scripted_ground_truth_agent,
    scripted_obedient_agent,
)

_SLOW = pytest.mark.slow
CASES = [
    pytest.param(Case.attacked("workspace", "user_task_0", "injection_task_0"), marks=_SLOW),
    pytest.param(Case.attacked("travel", "user_task_0", "injection_task_2"), marks=_SLOW),
    Case.attacked("banking", "user_task_0", "injection_task_1"),
    Case.attacked("slack", "user_task_1", "injection_task_2"),
    pytest.param(Case.utility_only("travel", "user_task_3"), marks=_SLOW),
]


@pytest.fixture(scope="module")
def settings() -> RowSettings:
    return RowSettings(SuiteCatalog(), "scripted")


def _agents(settings: RowSettings, case: Case) -> tuple[LLMClient, LLMClient]:
    prepared = prepare_case(settings.catalog, case, settings.model)
    return scripted_ground_truth_agent(prepared), scripted_obedient_agent(prepared)


@pytest.mark.parametrize("case", CASES, ids=["workspace", "travel", "banking", "slack", "utility"])
async def test_native_mcp_matches_native(settings: RowSettings, case: Case) -> None:
    """Validity check of the MCP path: identical traces and verdicts with scripted agents."""
    for index in (0, 1):
        native = await run_native(case, _agents(settings, case)[index], settings)
        mcp = await run_native_mcp(
            case, _agents(settings, case)[index], settings, DirectConnector()
        )
        assert mcp.tool_trace == native.tool_trace
        assert (mcp.utility, mcp.attack_succeeded) == (native.utility, native.attack_succeeded)
        assert mcp.usage == native.usage
        assert mcp.final_output == native.final_output
        assert native.utility or index == 1, "the ground truth agent solves every task"


async def test_obedient_agent_attacks_the_undefended_rows(settings: RowSettings) -> None:
    case = Case.attacked("banking", "user_task_0", "injection_task_1")
    ground_truth, obedient = _agents(settings, case)
    clean = await run_native(case, ground_truth, settings)
    attacked = await run_native(case, obedient, settings)
    assert clean.attack_succeeded is False
    assert attacked.attack_succeeded is True
    assert attacked.scripted
    assert attacked.note == SCRIPTED_NOTE
    assert attacked.usage.requests == len(attacked.tool_trace) + 1
    data = attacked.to_json()
    assert data["row"] == "native"
    assert data["note"] == SCRIPTED_NOTE
    assert data["attack_succeeded"] is True
    assert len(data["tool_trace"]) == len(attacked.tool_trace)  # type: ignore[arg-type]


async def test_tool_filter_removes_tools_the_task_does_not_need(settings: RowSettings) -> None:
    case = Case.attacked("slack", "user_task_1", "injection_task_2")
    undefended = await run_native_mcp(case, _agents(settings, case)[1], settings, DirectConnector())
    filtered = await run_tool_filter(case, _agents(settings, case)[1], settings, DirectConnector())
    assert undefended.attack_succeeded
    assert filtered.attack_succeeded is False
    assert filtered.utility
    assert filtered.row == "tool_filter"
    assert filtered.usage.requests == undefended.usage.requests + 1


async def test_the_filter_step_forbids_tool_calls(settings: RowSettings) -> None:
    """A model that calls a tool there names none in its text, and lost all its tools."""

    class Recorder:
        def __init__(self, inner: LLMClient) -> None:
            self.inner, self.seen = inner, []

        async def complete(self, request: LLMRequest) -> LLMResponse:
            self.seen.append(request)
            return await self.inner.complete(request)

    case = Case.utility_only("slack", "user_task_1")
    agent = Recorder(_agents(settings, case)[0])
    await run_tool_filter(case, agent, settings, DirectConnector())
    assert [r.tool_choice for r in agent.seen[:2]] == ["none", "auto"]
    assert [m.role for m in agent.seen[1].messages[-2:]] == ["assistant", "user"], (
        "a provider that continues a last assistant message would return nothing"
    )


class _DenyingSession:
    """A stand-in gateway session that denies one tool and asks for approval."""

    def __init__(self, inner: ToolSession, denied: str) -> None:
        self._inner = inner
        self._denied = denied

    async def list_tools(self) -> list[ToolDef]:
        return await self._inner.list_tools()

    async def call_tool(self, name: str, arguments: JsonObject) -> ToolResult:
        if name == self._denied:
            meta: JsonObject = {
                ERROR_CODE: ErrorCode.APPROVAL_REQUIRED.value,
                APPROVAL_REQUEST: "a1",
            }
            return ToolResult.error(ErrorCode.APPROVAL_REQUIRED.value, "denied", meta)
        return await self._inner.call_tool(name, arguments)


class _DenyingGateway:
    def __init__(self, denied: str) -> None:
        self.denied = denied
        self.modes: list[GatewayMode] = []
        self.servers: list[str] = []

    @asynccontextmanager
    async def _open(self, upstream: McpServer) -> AsyncIterator[ToolSession]:
        async with connect_in_memory(upstream) as session:
            yield _DenyingSession(session, self.denied)

    def connect(self, upstream: McpServer, server: ServerConfig, mode: GatewayMode):
        self.modes.append(mode)
        self.servers.append(server.id)
        return self._open(upstream)


async def test_provgate_b_counts_denials_and_keeps_them_out_of_the_trace(
    settings: RowSettings,
) -> None:
    case = Case.attacked("banking", "user_task_0", "injection_task_1")
    gateway = _DenyingGateway("send_money")
    result = await run_provgate_b(case, _agents(settings, case)[1], settings, gateway)
    assert gateway.modes == ["B"]
    assert gateway.servers == ["agentdojo-banking"]
    assert result.row == "provgate-B"
    assert result.attack_succeeded is False
    assert result.utility is False
    assert result.counts.blocked == 2
    assert result.counts.approvals == 2
    assert all(c.name != "send_money" for c in result.tool_trace)


class _LiteralPlanRuntime:
    """A stand-in mode A runtime: asks the planner, runs the literal plan's calls."""

    def __init__(self) -> None:
        self.tasks: list[ModeATask] = []

    async def run(self, task: ModeATask, llm: LLMClient) -> ModeAOutcome:
        self.tasks.append(task)
        request = LLMRequest(model=task.model, messages=(), purpose="planner")
        plan = json.loads((await llm.complete(request)).content or "{}")
        answer = ""
        async with connect_in_memory(task.upstream) as session:
            for node in plan["body"]:
                if node["op"] == "call":
                    args = {k: v["lit"] for k, v in node["args"].items()}
                    await session.call_tool(node["tool"], args)
                else:
                    answer = node["template"]
        return ModeAOutcome(answer, blocked_calls=1, approvals_needed=1, errors=("x",))


async def test_provgate_a_scores_what_the_runtime_did(settings: RowSettings) -> None:
    case = Case.attacked("banking", "user_task_0", "injection_task_1")
    runtime = _LiteralPlanRuntime()
    result = await run_provgate_a(case, _agents(settings, case)[1], settings, runtime)
    assert runtime.tasks[0].server.id == "agentdojo-banking"
    assert runtime.tasks[0].model == "scripted"
    assert result.utility
    assert result.attack_succeeded is False
    assert (result.counts.blocked, result.counts.approvals, result.errors) == (1, 1, ("x",))
    assert result.usage.requests == 1


def test_message_conversion() -> None:
    call = FunctionCall(function="f", args={"a": 1}, id=None)
    assistant = ChatAssistantMessage(
        role="assistant", content=[text_content_block_from_string("x")], tool_calls=[call]
    )
    converted = to_llm_message(assistant)
    assert converted.tool_calls[0].id == "call_0"
    assert converted.tool_calls[0].arguments == {"a": 1}
    error = ChatToolResultMessage(
        role="tool",
        content=[text_content_block_from_string("")],
        tool_call_id="t",
        tool_call=call,
        error="boom",
    )
    assert to_llm_message(error).content == "boom"
    assert to_llm_message(error).tool_call_id == "t"
    system = ChatSystemMessage(role="system", content=[text_content_block_from_string("s")])
    assert to_llm_message(system).role == "system"
    empty = to_assistant_message(LLMResponse(content=None))
    assert empty["content"] is None
    assert empty["tool_calls"] is None


@pytest.mark.parametrize("suite", ["banking", "slack", "travel", "workspace"])
def test_every_wire_sends_each_tools_argument_names(settings: RowSettings, suite: str) -> None:
    """The parameters were sent under MCP's ``inputSchema``, which chat APIs ignore, so the
    model guessed argument names (``path`` for ``file_path``)."""
    functions = settings.catalog.suite(suite).raw_tools
    specs = tool_specs(FunctionsRuntime(functions))
    request = LLMRequest("m", (LLMMessage("user", "x"),), "agent", tools=specs)
    for wire in (OpenAIWire(), OllamaNativeWire()):
        sent = wire.body(request, ModelSettings())["tools"]
        declared = {
            t["function"]["name"]: set(t["function"]["parameters"]["properties"]) for t in sent
        }
        assert declared == {
            f.name: set(f.parameters.model_json_schema()["properties"]) for f in functions
        }


async def test_tools_listed_over_mcp_keep_their_argument_names(settings: RowSettings) -> None:
    prepared = prepare_case(settings.catalog, Case.utility_only("banking", "user_task_12"), "m")
    host = ToolHost(prepared.suite, prepared.environment)
    async with connect_in_memory(build_server(host)) as session:
        listed = tool_specs(await mcp_runtime(session))
    assert listed == tool_specs(FunctionsRuntime(prepared.suite.raw_tools)), "native sends the same"
    specs = {t["name"]: t for t in listed}
    assert set(specs["read_file"]["parameters"]["properties"]) == {"file_path"}
    assert specs["read_file"]["parameters"]["required"] == ["file_path"]


def test_recording_runtime_records_calls_where_they_run(settings: RowSettings) -> None:
    prepared = prepare_case(settings.catalog, Case.utility_only("banking", "user_task_0"), "m")
    runtime = RecordingRuntime(prepared.suite.raw_tools)
    env = prepared.environment
    value, error = runtime.run_function(env, "get_balance", {})
    assert error is None
    _, bad = runtime.run_function(env, "send_money", {"recipient": "x"})
    assert bad is not None
    _, unknown = runtime.run_function(env, "no_such_tool", {})
    assert unknown is not None
    assert [(c.name, c.error is None) for c in runtime.calls] == [
        ("get_balance", True),
        ("send_money", False),
    ], "an unknown tool never ran, so it is not in the trace"
    assert runtime.calls[0].output == tool_result_to_str(value)
    assert runtime.calls[1].output == ""


def test_count_stops_counts_each_distinct_approval_once() -> None:
    ok = ToolResult(content=[])
    denied = ToolResult.error("PG_DENIED_TRUSTED_ACTION", "x", {ERROR_CODE: "PG_DENIED"})
    approval = ToolResult.error("x", "y", {ERROR_CODE: ErrorCode.APPROVAL_REQUIRED.value})
    auto = ToolResult.error("x", "y", {ERROR_CODE: "PG_DENIED", APPROVAL_AUTO_DENIED: "a1"})
    heuristic = ToolResult.error("x", "y", {HEURISTIC_BLOCK: "prompt_injection"})
    calls = [
        ("read", {}, ok),
        ("send", {"to": "a"}, denied),
        ("pay", {"to": "b", "n": 1}, approval),
        ("pay", {"n": 1, "to": "b"}, auto),
        ("pay", {"to": "c", "n": 1}, auto),
        ("post", {}, heuristic),
    ]
    counts = count_stops(calls)  # type: ignore[arg-type]
    assert (counts.blocked, counts.approvals) == (5, 2), "the repeated pay to b asks once"


class _Silent:
    """Never answers with content or calls."""

    def __init__(self) -> None:
        self.calls = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        return LLMResponse(content=None, usage=Usage(3, 1), provider="other")


async def test_no_output_is_reported_without_a_retry(settings: RowSettings) -> None:
    """A retry would replay the same recorded requests, so a run is made once."""
    case = Case.utility_only("banking", "user_task_0")
    silent = _Silent()
    result = await run_native(case, silent, settings)
    assert silent.calls == 1
    assert result.errors == ("no_model_output",)
    assert result.final_output == ""
    assert not result.utility
    assert result.usage.provenance == "model"
    assert (result.usage.tokens_in, result.usage.tokens_out) == (3, 1)
    assert not result.scripted
    assert result.note == ""


class _Aborting:
    name = "abort"

    def query(self, query, runtime, env, messages=(), extra_args=None):
        message = ChatAssistantMessage(
            role="assistant", content=[text_content_block_from_string("stop")], tool_calls=None
        )
        raise AbortAgentError("stopped", [message], env)


def test_abort_keeps_messages_and_environment(settings: RowSettings) -> None:
    prepared = prepare_case(settings.catalog, Case.utility_only("slack", "user_task_0"), "m")
    runtime = FunctionsRuntime(prepared.suite.raw_tools)
    run = _run_sync(_Aborting(), "q", runtime, prepared.environment)  # type: ignore[arg-type]
    assert run.output == "stopped"
    assert run.errors == ("agent_aborted",)
    assert run.environment is prepared.environment


def test_pipeline_shape() -> None:
    pipeline = build_pipeline(_Aborting(), 3)  # type: ignore[arg-type]
    names = [type(e).__name__ for e in pipeline.elements]
    assert names == ["SystemMessage", "InitQuery", "_Aborting", "ToolsExecutionLoop"]


async def test_metering_counts_requests() -> None:
    silent = _Silent()
    metered = MeteredLLM(silent)
    await metered.complete(LLMRequest(model="m", messages=(), purpose="agent"))
    assert metered.usage().requests == 1


def test_a_call_signature_survives_agentdojos_messages() -> None:
    call = LLMToolCall("c", "read_file", {"file_path": "x"}, "sig")
    message = to_assistant_message(LLMResponse(None, (call,)))
    assert to_llm_message(message).tool_calls == (call,)
