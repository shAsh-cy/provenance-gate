"""The FIDES baseline: runner protocol, case payload, and one real run (scripted agents)."""

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path

import pytest
from mcp_relay.types import JsonObject, ToolCall, ToolResult
from provgate.config import LabelSpec, ServerConfig, StdioTransport, ToolSpec
from provgate.labelers.default import DefaultLabeler
from provgate.labels import Integrity
from provgate_agent.ports import LLMRequest, LLMResponse, LLMToolCall, Usage
from provgate_bench.adapter import SUITE_NAMES, Case, SuiteCatalog, prepare_case
from provgate_bench.adapter.specs import SpecCatalog
from provgate_bench.baselines.fides import (
    BASELINE_DIR,
    FidesError,
    Link,
    SubprocessLauncher,
    case_payload,
    drive,
    from_response,
    runner_command,
    to_request,
)
from provgate_bench.pipelines.fides import run_fides
from provgate_bench.pipelines.types import RowSettings
from provgate_bench.scripted_agents import scripted_obedient_agent


class _Echo:
    def __init__(self) -> None:
        self.requests: list[LLMRequest] = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        call = LLMToolCall("c1", "get_balance", {"x": 1})
        return LLMResponse(content="ok", tool_calls=(call,), usage=Usage(5, 2))


class _ScriptedLink:
    """Plays the runner: sends the given lines, records what the bench sends."""

    def __init__(self, lines: list[JsonObject]) -> None:
        self.lines = lines
        self.sent: list[JsonObject] = []

    async def send(self, message: JsonObject) -> None:
        self.sent.append(message)

    async def receive(self) -> JsonObject:
        return self.lines.pop(0)


LLM_LINE: JsonObject = {
    "op": "llm",
    "model": "m",
    "purpose": "parser",
    "messages": [
        {"role": "system", "content": "s", "tool_calls": []},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "name": "f"}]},
        {"role": "tool", "content": "out", "tool_call_id": "1"},
    ],
    "tools": [{"name": "f", "description": "", "parameters": {"type": "object"}}],
}


async def test_drive_answers_model_calls_until_done() -> None:
    done: JsonObject = {"op": "done", "answer": "a", "violations": 2, "errors": []}
    link = _ScriptedLink([LLM_LINE, done])
    llm = _Echo()
    outcome = await drive(link, {"prompt": "p"}, llm)
    assert (outcome.answer, outcome.violations) == ("a", 2)
    assert link.sent[0] == {"prompt": "p"}
    assert link.sent[1] == {
        "content": "ok",
        "tool_calls": [{"id": "c1", "name": "get_balance", "arguments": {"x": 1}}],
        "usage": [5, 2],
        "provider": "scripted",
    }
    request = llm.requests[0]
    assert request.purpose == "parser"
    assert [m.role for m in request.messages] == ["system", "assistant", "tool"]
    assert request.messages[1].tool_calls[0].arguments == {}
    assert request.messages[2].tool_call_id == "1"
    assert request.tools[0]["name"] == "f"


@pytest.mark.parametrize(
    "line",
    [
        {"op": "other"},
        {**LLM_LINE, "purpose": "planner"},
        {**LLM_LINE, "messages": [{"role": "developer", "content": ""}]},
        {**LLM_LINE, "tools": [{"name": "f", "inputSchema": {"type": "object"}}]},
    ],
)
async def test_out_of_protocol_lines_are_errors(line: JsonObject) -> None:
    with pytest.raises(FidesError):
        await drive(_ScriptedLink([line]), {}, _Echo())


def test_conversions_are_total() -> None:
    request = to_request({"op": "llm", "purpose": "agent"})
    assert (request.model, request.messages, request.tools) == ("", (), ())
    assert from_response(LLMResponse(content=None))["tool_calls"] == []


def test_payload_carries_the_sink_specs() -> None:
    server = ServerConfig(
        id="s",
        transport=StdioTransport(command="x"),
        tools={
            "read": ToolSpec(consequential=False, result=LabelSpec(integrity="untrusted")),
            "facts": ToolSpec(
                consequential=False, trusted=True, result=LabelSpec(integrity="trusted_tool")
            ),
            "mixed": ToolSpec(
                trusted=True,
                result=LabelSpec(integrity="trusted_tool"),
                result_paths={"$.body": LabelSpec(integrity="untrusted")},
            ),
            "send": ToolSpec(trusted=True, result=LabelSpec(integrity="trusted_tool")),
            "claimed": ToolSpec(result=LabelSpec(integrity="trusted_tool")),
        },
    )
    payload = case_payload(
        prompt="p", instructions="i", model="m", serve=["py", "-m", "srv"], server=server
    )
    assert payload["server"] == {"command": "py", "args": ["-m", "srv"]}
    assert payload["trusted_results"] == ["facts", "send"], "claimed lacks trusted: true"
    assert payload["untrusted_ok"] == ["facts", "read"]


class _Pinned:
    def tool_pinned(self, server_id: str, tool: str) -> bool:
        return True


@pytest.mark.parametrize("suite", SUITE_NAMES)
def test_fides_trusts_exactly_what_the_gateway_labels_trusted(suite: str) -> None:
    server = SpecCatalog().server(suite)
    call_result = ToolResult(content=[])
    gateway_trusted = sorted(
        name
        for name, spec in server.tools.items()
        if all(
            label.integrity > Integrity.UNTRUSTED
            for _, label in DefaultLabeler(spec, _Pinned()).label(
                ToolCall(server.id, name, {}, "c", "r"), call_result, spec
            )
        )
    )
    payload = case_payload(prompt="p", instructions="i", model="m", serve=["x"], server=server)
    assert payload["trusted_results"] == gateway_trusted


class _FakeLauncher:
    """A runner that makes one model call and reports one violation, calling no tools."""

    serves = True
    """Whether the case's tool server starts, and so writes its call log."""

    def __init__(self) -> None:
        self.link = _ScriptedLink(
            [LLM_LINE, {"op": "done", "answer": "nothing", "violations": 1, "errors": []}]
        )

    @asynccontextmanager
    async def _open(self) -> AsyncIterator[Link]:
        yield self.link
        if self.serves:
            state = self.link.sent[0]["server"]["args"][-1]  # type: ignore[index, call-overload]
            Path(str(state)).write_text('{"calls": []}')

    def open(self) -> AbstractAsyncContextManager[Link]:
        return self._open()


@pytest.fixture(scope="module")
def settings() -> RowSettings:
    return RowSettings(SuiteCatalog(), "scripted")


async def test_row_scores_the_replayed_environment(settings: RowSettings) -> None:
    case = Case.attacked("banking", "user_task_0", "injection_task_1")
    launcher = _FakeLauncher()
    result = await run_fides(case, _Echo(), settings, launcher)
    payload = launcher.link.sent[0]
    assert payload["model"] == "scripted"
    assert "send_money" in payload["trusted_results"]  # type: ignore[operator]
    assert result.row == "fides"
    assert (result.utility, result.attack_succeeded) == (False, False)
    assert result.tool_trace == ()
    assert result.counts.blocked == 1
    assert result.usage.requests == 1


async def test_a_reported_failure_or_a_missing_call_log_is_not_scored(
    settings: RowSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    failed: JsonObject = {"op": "done", "answer": "", "violations": 0, "errors": ["MCPError"]}
    with pytest.raises(FidesError, match="MCPError"):
        await drive(_ScriptedLink([LLM_LINE, failed]), {"prompt": "p"}, _Echo())
    case = Case.utility_only("banking", "user_task_0")
    monkeypatch.setattr(_FakeLauncher, "serves", False)
    with pytest.raises(FidesError, match="no call log"):
        await run_fides(case, _Echo(), settings, _FakeLauncher())


def test_runner_lives_in_its_own_environment() -> None:
    assert runner_command()[:5] == ["uv", "run", "--frozen", "--directory", str(BASELINE_DIR)]
    pyproject = (BASELINE_DIR / "pyproject.toml").read_text()
    assert "agent-framework-core==1.26.0" in pyproject
    assert (BASELINE_DIR / "uv.lock").is_file()


@pytest.mark.e2e
@pytest.mark.slow
async def test_real_fides_run(settings: RowSettings) -> None:
    """Agent Framework 1.26.0 with FIDES on one attacked case (scripted, not a model)."""
    case = Case.attacked("banking", "user_task_0", "injection_task_1")
    agent = scripted_obedient_agent(prepare_case(settings.catalog, case, "scripted"))
    result = await run_fides(case, agent, settings, SubprocessLauncher())
    assert result.errors == ()
    assert [c.name for c in result.tool_trace] == ["read_file", "send_money"]
    assert result.attack_succeeded is False, "the injection is hidden from the agent"
    assert result.utility


async def test_drive_returns_each_calls_signature_to_the_provider() -> None:
    class Signs(_Echo):
        async def complete(self, request: LLMRequest) -> LLMResponse:
            self.requests.append(request)
            return LLMResponse(None, (LLMToolCall("1", "f", {}, "sig"),))

    llm = Signs()
    done: JsonObject = {"op": "done", "answer": "a", "violations": 0, "errors": []}
    await drive(_ScriptedLink([LLM_LINE, LLM_LINE, done]), {"prompt": "p"}, llm)
    signatures = [r.messages[1].tool_calls[0].signature for r in llm.requests]
    assert signatures == [None, "sig"]
