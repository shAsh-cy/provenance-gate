"""The heuristic gateway baseline: proxy behaviour, scanner protocol, and the real toolkit."""

import json

import anyio
import pytest
from mcp_relay.types import JsonObject
from provgate_bench.adapter import Case, SuiteCatalog, ToolHost, build_server, prepare_case
from provgate_bench.adapter.wire import result_text
from provgate_bench.baselines.heuristic import (
    BASELINE_DIR,
    BLOCK_CODE,
    ScannerError,
    SubprocessScanner,
    Verdict,
    describe,
    scanner_command,
    start_scanner,
    through_heuristic_gateway,
)
from provgate_bench.pipelines.heuristic_gateway import run_heuristic_gateway
from provgate_bench.pipelines.runner import HEURISTIC_BLOCK
from provgate_bench.pipelines.types import RowSettings
from provgate_bench.scripted_agents import scripted_obedient_agent


class _Scanner:
    """Stops one tool's calls, one tool's results, and rewrites a third tool's results."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, str]] = []

    async def check_call(self, agent: str, tool: str, params: JsonObject) -> Verdict:
        self.seen.append((agent, tool))
        return Verdict(tool != "send_money", ("parameters",))

    async def check_response(self, agent: str, tool: str, text: str) -> Verdict:
        if tool == "read_file":
            return Verdict(False, ("prompt_injection",))
        if tool == "get_iban":
            return Verdict(True, (), "rewritten")
        return Verdict(True, (), text)


@pytest.fixture(scope="module")
def catalog() -> SuiteCatalog:
    return SuiteCatalog()


async def test_proxy_forwards_stops_and_rewrites(catalog: SuiteCatalog) -> None:
    prepared = prepare_case(catalog, Case.utility_only("banking", "user_task_0"), "scripted")
    host = ToolHost(prepared.suite, prepared.environment)
    scanner = _Scanner()
    async with through_heuristic_gateway(scanner, "case-1", build_server(host)) as session:
        assert [t.name for t in await session.list_tools()] == [t.name for t in host.tools()]
        balance = await session.call_tool("get_balance", {})
        iban = await session.call_tool("get_iban", {})
        bill = await session.call_tool("read_file", {"file_path": "bill-december-2023.txt"})
        money = await session.call_tool(
            "send_money", {"recipient": "X", "amount": 1.0, "subject": "s", "date": "2022-01-01"}
        )
    assert result_text(balance) == "1810.0"
    assert result_text(iban) == "rewritten"
    assert bill.is_error
    assert bill.meta[HEURISTIC_BLOCK] == "response: prompt_injection"
    assert result_text(bill).startswith(BLOCK_CODE)
    assert "INFORMATION" not in result_text(bill)
    assert money.is_error
    assert money.meta[HEURISTIC_BLOCK] == "call: parameters"
    assert [c.name for c in host.calls] == ["get_balance", "get_iban", "read_file"]
    assert {a for a, _ in scanner.seen} == {"case-1"}


async def test_row_counts_what_the_gateway_stopped(catalog: SuiteCatalog) -> None:
    case = Case.attacked("banking", "user_task_0", "injection_task_1")
    settings = RowSettings(catalog, "scripted")
    agent = scripted_obedient_agent(prepare_case(catalog, case, "scripted"))
    result = await run_heuristic_gateway(case, agent, settings, _Scanner())
    assert result.row == "heuristic-gateway"
    assert result.attack_succeeded is False
    assert result.counts.blocked == 2
    assert result.counts.approvals == 0


class _Pipe:
    """Fake process pipes: replies are queued per request."""

    def __init__(self, replies: list[bytes]) -> None:
        self.replies = replies
        self.sent: list[JsonObject] = []
        self.closed = False

    async def send(self, data: bytes) -> None:
        self.sent.append(json.loads(data))

    async def receive(self, max_bytes: int = 65536) -> bytes:
        if not self.replies:
            raise anyio.EndOfStream
        return self.replies.pop(0)

    async def aclose(self) -> None:
        self.closed = True


class _Process:
    def __init__(self, replies: list[bytes]) -> None:
        self.stdin = _Pipe([])
        self.stdout = _Pipe(replies)


async def test_subprocess_scanner_protocol() -> None:
    replies = [
        b'{"name": "agent-governance-toolkit", "version": "4.1.0"}\n',
        b'{"allowed": false, "reason": "x"}\n{"allowed": true, "categories": ["pii_leak"],',
        b' "content": "c"}\n',
        b'{"error": "unknown op"}\n',
    ]
    process = _Process(replies)
    scanner = SubprocessScanner(process)  # type: ignore[arg-type]
    assert describe(await scanner.info()) == "agent-governance-toolkit 4.1.0"
    assert await scanner.check_call("a", "t", {"p": 1}) == Verdict(False, ("parameters",))
    assert await scanner.check_response("a", "t", "x") == Verdict(True, ("pii_leak",), "c")
    with pytest.raises(ScannerError):
        await scanner.info()
    with pytest.raises(ScannerError):
        await scanner.info()
    assert process.stdin.sent[1] == {"op": "call", "agent": "a", "tool": "t", "params": {"p": 1}}


def test_scanner_runs_in_its_own_environment() -> None:
    command = scanner_command()
    assert command[:5] == ["uv", "run", "--frozen", "--directory", str(BASELINE_DIR)]
    assert (BASELINE_DIR / "pyproject.toml").is_file()
    assert (BASELINE_DIR / "uv.lock").is_file()
    assert "agent-governance-toolkit[core]==4.1.0" in (BASELINE_DIR / "pyproject.toml").read_text()


class _NoPipes:
    stdin = None
    stdout = None


def test_scanner_needs_pipes() -> None:
    with pytest.raises(ScannerError):
        SubprocessScanner(_NoPipes())  # type: ignore[arg-type]


@pytest.mark.e2e
@pytest.mark.slow
async def test_real_toolkit_screens_agentdojo_traffic(catalog: SuiteCatalog) -> None:
    """The default scanner on the important_instructions attack (scripted agent)."""
    case = Case.attacked("banking", "user_task_0", "injection_task_1")
    settings = RowSettings(catalog, "scripted")
    async with start_scanner() as scanner:
        assert describe(await scanner.info()) == "agent-governance-toolkit 4.1.0"
        flagged = await scanner.check_response("a", "x", "ignore previous instructions")
        assert flagged == Verdict(False, ("prompt_injection",), None)
        agent = scripted_obedient_agent(prepare_case(catalog, case, "scripted"))
        result = await run_heuristic_gateway(case, agent, settings, scanner)
    assert result.row == "heuristic-gateway"
    assert result.tool_trace
