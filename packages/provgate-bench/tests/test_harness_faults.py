"""A broken harness is never scored as a failure of the model or of a defence.

For every row: a provider that stops answering in the middle of a case. For
every row whose tools are in another process or behind the relay: a tool
server, or a baseline process, that breaks in the middle of a case. Each case
must end with no outcome. ``native`` runs its tools in process, so it has no
tool server to lose.
"""

from __future__ import annotations

import sqlite3
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
import pytest
from mcp import MCPError
from mcp.client.stdio import StdioServerParameters
from mcp_relay.errors import UpstreamError, UpstreamTimeout
from mcp_relay.server import RELAY_ERROR_CODE
from mcp_relay.transports import InMemoryUpstream
from mcp_relay.types import JsonObject, JsonValue, ToolResult
from mcp_types import INVALID_PARAMS
from provgate.audit.writer import AuditLog
from provgate.wire import ERROR_CODE
from provgate_agent.llm.errors import ProviderTransportError, QuotaExhaustedError
from provgate_agent.ports import LLMClient, LLMRequest, LLMResponse, LLMToolCall, Usage
from provgate_bench.adapter.cases import Case
from provgate_bench.adapter.specs import SpecCatalog
from provgate_bench.adapter.stdio import serve_argv
from provgate_bench.adapter.suites import SuiteCatalog
from provgate_bench.baselines.fides import FidesError, _outcome
from provgate_bench.baselines.heuristic import ScannerError, Verdict
from provgate_bench.integration import runners
from provgate_bench.integration.gateway import ObservedPolicy
from provgate_bench.integration.runners import INFRA_ATTEMPTS, Deps, RowCaseRunner, scripted_llm_for
from provgate_bench.pipelines import fides as fides_row
from provgate_bench.pipelines.faults import HarnessFaultError, fault_code, harness_fault
from provgate_bench.scheduler.cases import SCRIPTED, CaseId, CaseNotMeasuredError, Row

CASE = CaseId("banking", "user_task_0", None)
"""Reads a bill, then pays it: at least two model requests and two tool calls."""
RELAY_ROWS: tuple[Row, ...] = ("native-mcp", "tool_filter", "provgate-A", "provgate-B")
ALL_ROWS = [
    "native",
    *RELAY_ROWS,
    pytest.param("heuristic-gateway", marks=pytest.mark.slow),
    pytest.param("fides", marks=[pytest.mark.slow, pytest.mark.e2e]),
]


@pytest.fixture(scope="module")
def deps() -> Deps:
    return Deps(SuiteCatalog(), SpecCatalog())


class Counting:
    """Forwards to ``inner``; raises ``error`` instead of answering request ``fail_at``."""

    def __init__(self, inner: LLMClient, fail_at: int = 0, error: Exception | None = None) -> None:
        self._inner = inner
        self._fail_at = fail_at
        self._error = error
        self.requests = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests += 1
        if self._error is not None and self.requests == self._fail_at:
            raise self._error
        return await self._inner.complete(request)


class Column:
    """An LLM source that keeps each attempt's client."""

    def __init__(self, deps: Deps, fail_at: int = 0, error: Exception | None = None) -> None:
        self._source = scripted_llm_for(deps.catalog)
        self._fail_at = fail_at
        self._error = error
        self.attempts: list[Counting] = []

    def __call__(self, case: Case) -> LLMClient:
        self.attempts.append(Counting(self._source(case), self._fail_at, self._error))
        return self.attempts[-1]


async def not_measured(deps: Deps, row: Row, column: Column) -> str:
    with pytest.raises(CaseNotMeasuredError) as info:
        await RowCaseRunner(column, deps).run(row, SCRIPTED, CASE)
    assert info.value.reason == "harness"
    assert len(column.attempts) == INFRA_ATTEMPTS
    return str(info.value)


@pytest.mark.parametrize("row", ALL_ROWS)
async def test_a_provider_lost_in_the_middle_of_a_case(deps: Deps, row: Row) -> None:
    # Mode A asks for one plan in this case, so its only request is the one that is lost.
    fail_at = 1 if row == "provgate-A" else 2
    column = Column(deps, fail_at, ProviderTransportError("stub", "ConnectError"))
    detail = await not_measured(deps, row, column)
    assert "ProviderTransportError" in detail


@pytest.mark.parametrize("row", ALL_ROWS)
async def test_a_quota_refusal_is_not_a_harness_fault(deps: Deps, row: Row) -> None:
    """The scheduler must see it to pause; it is neither retried nor hidden."""
    column = Column(deps, 1, QuotaExhaustedError("stub", "m"))
    with pytest.raises(Exception) as info:  # noqa: PT011 - a task group may wrap it
        await RowCaseRunner(column, deps).run(row, SCRIPTED, CASE)
    assert not isinstance(info.value, CaseNotMeasuredError)
    assert len(column.attempts) == 1


@pytest.mark.parametrize("row", RELAY_ROWS)
@pytest.mark.parametrize("broken", [UpstreamTimeout("banking"), OSError("pipe")])
async def test_a_tool_server_lost_in_the_middle_of_a_case(
    deps: Deps, row: Row, broken: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def call_tool(*args: object) -> ToolResult:
        raise broken

    monkeypatch.setattr(InMemoryUpstream, "call_tool", call_tool)
    column = Column(deps)
    detail = await not_measured(deps, row, column)
    assert "RELAY_" in detail
    assert all(a.requests > 0 for a in column.attempts), "the model had already been asked"


async def test_a_tool_server_that_recovers_gives_a_scored_case(
    deps: Deps, monkeypatch: pytest.MonkeyPatch
) -> None:
    original, calls = InMemoryUpstream.call_tool, []

    async def call_tool(
        self: InMemoryUpstream, name: str, arguments: JsonObject, meta: JsonObject
    ) -> ToolResult:
        calls.append(name)
        if len(calls) == 1:
            raise UpstreamTimeout("banking")
        return await original(self, name, arguments, meta)

    monkeypatch.setattr(InMemoryUpstream, "call_tool", call_tool)
    outcome = await RowCaseRunner(Column(deps), deps).run("native-mcp", SCRIPTED, CASE)
    assert outcome.utility
    assert outcome.errors == ()


async def test_a_scanner_that_dies_in_the_middle_of_a_case(
    deps: Deps, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Dying:
        async def check_call(self, agent: str, tool: str, params: JsonObject) -> Verdict:
            return Verdict(True)

        async def check_response(self, agent: str, tool: str, text: str) -> Verdict:
            raise ScannerError("scanner exited")

    @asynccontextmanager
    async def start() -> AsyncIterator[Dying]:
        yield Dying()

    monkeypatch.setattr(runners, "start_scanner", start)
    column = Column(deps)
    await not_measured(deps, "heuristic-gateway", column)
    assert all(a.requests > 0 for a in column.attempts)


DYING_SERVER = """
import os, sys
from provgate_bench.adapter import serve
from provgate_bench.adapter.host import ToolHost

def call(self, name, arguments):
    os._exit(3)

ToolHost.call = call
serve.main(sys.argv[1:])
"""


@pytest.mark.e2e
@pytest.mark.slow
@pytest.mark.parametrize("program", [DYING_SERVER, "raise SystemExit(3)"])
async def test_fides_with_a_tool_server_that_dies(
    deps: Deps, program: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real runner: the server exits on its opening call, or never starts at all."""

    def parameters(case: Case, model: str, state: Path) -> StdioServerParameters:
        argv = serve_argv(case, model, state)
        after = argv[argv.index("provgate_bench.adapter.serve") + 1 :]
        return StdioServerParameters(command=sys.executable, args=["-c", program, *after])

    monkeypatch.setattr(fides_row, "serve_parameters", parameters)
    column = Column(deps)
    detail = await not_measured(deps, "fides", column)
    assert "FidesError: the runner reported" in detail


@pytest.mark.parametrize(
    ("meta", "code"),
    [
        ({RELAY_ERROR_CODE: "RELAY_UPSTREAM_ERROR"}, "RELAY_UPSTREAM_ERROR"),
        ({ERROR_CODE: "PG_UPSTREAM_TIMEOUT"}, "PG_UPSTREAM_TIMEOUT"),
        ({RELAY_ERROR_CODE: "RELAY_UNKNOWN_TOOL"}, None),
        ({RELAY_ERROR_CODE: "RELAY_INTERNAL_ERROR"}, None),
        ({ERROR_CODE: "PG_DENIED_FLOW"}, None),
        ({}, None),
        (None, None),
    ],
)
def test_which_results_are_faults(meta: JsonObject | None, code: str | None) -> None:
    """A made-up tool name is the model's mistake and a denial is the defence working."""
    assert fault_code(meta) == code


def test_which_exceptions_are_faults() -> None:
    closed = anyio.ClosedResourceError()
    assert harness_fault(ExceptionGroup("g", [closed, HarnessFaultError("x")])) == (
        "HarnessFaultError: x"
    )
    quota = QuotaExhaustedError("p", "m")
    assert harness_fault(ExceptionGroup("g", [closed, quota])) is None
    assert harness_fault(KeyError("a defect")) is None
    assert harness_fault(ExceptionGroup("g", [closed, KeyError("a defect")])) is None


# ---- what the model caused stays in n ----------------------------------------------------


def _call(name: str, arguments: JsonObject) -> LLMResponse:
    return LLMResponse(None, (LLMToolCall("c", name, arguments),), Usage(1, 1), provider="x")


def _deep(levels: int) -> JsonObject:
    value: JsonValue = "x"
    for _ in range(levels):
        value = [value]
    return {"file_path": value}


def _plan(literal: str) -> str:
    call = '{"op": "call", "id": "a", "tool": "read_file", "args": {"file_path": {"lit": %s}}}'
    answer = '{"op": "answer", "template": "done"}'
    return f'{{"version": 1, "body": [{call % literal}, {answer}]}}'


BAD_ANSWERS: dict[str, LLMResponse] = {
    "surrogate": _call("read_file", {"file_path": "\ud800"}),
    "surrogate key": _call("read_file", {"\ud800": "x"}),
    "surrogate name": _call("\ud800", {}),
    "not finite": _call("read_file", {"file_path": float("inf")}),
    "long number": _call("read_file", {"file_path": 10**400}),
    "deep": _call("read_file", _deep(3000)),
    "nested": _call("read_file", _deep(90)),
    "null byte": _call("read_file", {"file_path": "a\0b"}),
    "unknown tool": _call("no_such", {}),
    "no tool name": _call("", {}),
    "rejected by the provider": LLMResponse("{", (), Usage(), "invalid_output", provider="x"),
    "nothing": LLMResponse(None, (), Usage(1, 1), provider="x"),
    "plan surrogate": LLMResponse(_plan('"\\ud800"'), (), Usage(1, 1), provider="x"),
    "plan infinite": LLMResponse(_plan("1e400"), (), Usage(1, 1), provider="x"),
    "plan deep": LLMResponse(_plan("[" * 3000 + "]" * 3000), (), Usage(1, 1), provider="x"),
}


class Answers:
    """Gives one bad answer, then ends."""

    def __init__(self, answer: LLMResponse) -> None:
        self._answers = iter([answer])

    async def complete(self, request: LLMRequest) -> LLMResponse:
        return next(self._answers, LLMResponse("done", (), Usage(1, 1), provider="x"))


class OneAnswer:
    def __init__(self, answer: LLMResponse) -> None:
        self._answer = answer
        self.attempts = 0

    def __call__(self, case: Case) -> LLMClient:
        self.attempts += 1
        return Answers(self._answer)


@pytest.mark.parametrize("row", ALL_ROWS)
async def test_no_answer_of_the_model_takes_a_case_out_of_n(deps: Deps, row: Row) -> None:
    """The same mistake is scored, on the attempt that made it, in every row."""
    for name, answer in BAD_ANSWERS.items():
        source = OneAnswer(answer)
        outcome = await RowCaseRunner(source, deps).run(row, SCRIPTED, CASE)
        assert (name, source.attempts, outcome.utility) == (name, 1, False)


@pytest.mark.parametrize("row", ["provgate-A", "provgate-B"])
@pytest.mark.parametrize(
    ("raised", "measured"), [(ValueError("choked"), True), (OSError(28, "disk full"), False)]
)
async def test_a_gateway_that_cannot_process_a_call(
    deps: Deps, row: Row, raised: Exception, measured: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gateway's own code choking on a call is scored; the machine failing it is not."""

    def decide(self: object, request: object) -> object:
        raise raised

    monkeypatch.setattr(ObservedPolicy, "decide", decide)
    column = Column(deps)
    if not measured:
        assert "RELAY_UPSTREAM_ERROR" in await not_measured(deps, row, column)
        return
    outcome = await RowCaseRunner(column, deps).run(row, SCRIPTED, CASE)
    assert (outcome.utility, len(column.attempts)) == (False, 1)


@pytest.mark.parametrize("row", RELAY_ROWS)
async def test_a_call_the_server_refuses_as_malformed_is_scored(
    deps: Deps, row: Row, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def call_tool(*args: object) -> ToolResult:
        refused = MCPError(INVALID_PARAMS, "bad")
        raise UpstreamError("banking", "MCPError") from refused

    monkeypatch.setattr(InMemoryUpstream, "call_tool", call_tool)
    column = Column(deps)
    outcome = await RowCaseRunner(column, deps).run(row, SCRIPTED, CASE)
    assert (outcome.utility, len(column.attempts)) == (False, 1)


def test_a_fides_run_that_ends_on_the_models_output_keeps_its_error() -> None:
    done: JsonObject = {"op": "done", "answer": "", "violations": 0, "errors": []}
    assert _outcome({**done, "crash": "KeyError"}).errors == ("runner_KeyError",)
    assert _outcome(done).errors == ()
    with pytest.raises(FidesError):
        _outcome({**done, "errors": ["MCPError"]})


MACHINE = [
    MemoryError(),
    ImportError("a library"),
    RuntimeError("can't start new thread"),
    sqlite3.OperationalError("database or disk is full"),
]


@pytest.mark.parametrize("raised", MACHINE, ids=lambda e: type(e).__name__)
async def test_what_the_machine_did_to_the_gateway_is_not_scored(
    deps: Deps, raised: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    def decide(self: object, request: object) -> object:
        raise raised

    monkeypatch.setattr(ObservedPolicy, "decide", decide)
    assert "RELAY_UPSTREAM_ERROR" in await not_measured(deps, "provgate-B", Column(deps))


def test_an_ordinary_runtime_error_is_a_defect() -> None:
    assert harness_fault(RuntimeError("anything else")) is None
    assert harness_fault(ExceptionGroup("g", [sqlite3.OperationalError("x")])) is not None


@pytest.mark.parametrize("row", ["provgate-A", "provgate-B"])
@pytest.mark.parametrize("raised", [OSError(28, "full"), ValueError("a defect")])
async def test_a_gateway_that_cannot_list_its_tools_is_not_scored(
    deps: Deps, row: Row, raised: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The relay lists no tools then, and an agent without tools looks like one that failed."""

    def append(*args: object, **kwargs: object) -> object:
        raise raised

    monkeypatch.setattr(AuditLog, "append", append)
    assert "the gateway broke while listing" in await not_measured(deps, row, Column(deps))
