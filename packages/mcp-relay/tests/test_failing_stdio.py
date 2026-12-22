"""A stdio server that exits, floods or closes its pipes: one call fails, the next
one finds the server running, and no call runs twice."""

from __future__ import annotations

import asyncio
import os
import signal
import sys
from pathlib import Path

import pytest
from mcp_relay import errors
from mcp_relay.registry import UpstreamRegistry
from mcp_relay.server import RelayServer
from mcp_relay.transports import StdioUpstream, _client
from mcp_relay.types import ToolResult

pytestmark = [pytest.mark.e2e, pytest.mark.slow]


def upstream(journal: Path, timeout: float = 30.0, *extra: tuple[str, str]) -> StdioUpstream:
    return StdioUpstream(
        "s",
        sys.executable,
        ["-m", "mcp_relay.testservers.faulty_stdio"],
        env=(("FAULTY_JOURNAL", str(journal)), *extra),
        timeout_seconds=timeout,
    )


def relay_to(server: StdioUpstream) -> RelayServer:
    return RelayServer(UpstreamRegistry([server]), [])


async def call(relay: RelayServer, name: str) -> ToolResult:
    return await relay.call(name, {}, {}, "c")


def code(result: ToolResult) -> str:
    assert result.is_error
    return str(result.content[0]["text"]).partition(":")[0]


FAULTS = {
    "exit": (errors.UPSTREAM_ERROR, 2),
    "answer_and_exit": (None, 2),
    "huge": (errors.UPSTREAM_ERROR, 1),
    "huge_id_last": (errors.UPSTREAM_ERROR, 1),
    "huge_no_id": (errors.UPSTREAM_ERROR, 2),
    "garbage": (None, 1),
    "close_stdout": (errors.UPSTREAM_ERROR, 2),
    "orphan": (errors.UPSTREAM_ERROR, 2),
}


@pytest.mark.parametrize("fault", FAULTS)
async def test_one_bad_answer_ends_one_call(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, fault: str
) -> None:
    expected, starts = FAULTS[fault]
    journal = tmp_path / "journal"
    async with relay_to(upstream(journal)).running() as relay:
        result = await call(relay, fault)
        assert (code(result) if result.is_error else None) == expected
        assert ("over the size limit" in caplog.text) is (fault in {"huge", "huge_id_last"})
        await until_ok(relay)
    lines = journal.read_text().splitlines()
    assert lines.count("start") == starts
    assert lines.count(fault) == 1


async def until_ok(relay: RelayServer) -> None:
    """One more call may find the server already gone; the backoff is bounded."""
    async with asyncio.timeout(30):
        while (await call(relay, "ok")).is_error:
            await asyncio.sleep(0.05)


async def test_a_server_that_stopped_reading_is_started_again(tmp_path: Path) -> None:
    journal = tmp_path / "journal"
    async with relay_to(upstream(journal, timeout=2.0)).running() as relay:
        assert code(await call(relay, "close_stdin")) in {
            errors.UPSTREAM_TIMEOUT,
            errors.UPSTREAM_ERROR,
        }
        await until_ok(relay)
    assert journal.read_text().splitlines().count("close_stdin") == 1


async def test_calls_of_other_clients_end_with_the_server_and_are_not_repeated(
    tmp_path: Path,
) -> None:
    journal = tmp_path / "journal"
    server = upstream(journal)
    async with relay_to(server).running() as relay:
        await call(relay, "ok")
        waiting = [asyncio.create_task(call(relay, "hang")) for _ in range(5)]
        async with asyncio.timeout(20):
            while journal.read_text().count("hang") < 5:
                await asyncio.sleep(0.02)
        for pid in children():
            os.kill(pid, signal.SIGKILL)
        assert {code(r) for r in await asyncio.gather(*waiting)} == {errors.UPSTREAM_ERROR}
        await asyncio.gather(*(call(relay, "ok") for _ in range(5)))
        await until_ok(relay)
    lines = journal.read_text().splitlines()
    assert lines.count("hang") == 5
    assert lines.count("start") == 2  # concurrent calls share one restart


def children() -> list[int]:
    out = []
    for entry in Path("/proc").iterdir():
        try:
            fields = (entry / "stat").read_text().rpartition(")")[2].split()
            line = (entry / "cmdline").read_bytes()
        except (OSError, ValueError):
            continue
        if int(fields[1]) == os.getpid() and b"faulty_stdio" in line:
            out.append(int(entry.name))
    return out


async def test_a_crash_loop_starts_the_server_at_a_bounded_rate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_client, "BACKOFF_BASE_SECONDS", 3600.0)
    monkeypatch.setattr(_client, "BACKOFF_MAX_SECONDS", 3600.0)
    journal = tmp_path / "journal"
    async with relay_to(upstream(journal)).running() as relay:
        for _ in range(12):
            assert (await call(relay, "exit")).is_error
    lines = journal.read_text().splitlines()
    assert lines.count("start") == lines.count("exit") == 2


def test_the_backoff_is_bounded_and_starts_at_once() -> None:
    waits = [_client.backoff_seconds(n) for n in (0, 1, 2, 3, 4, 5, 6, 10**6)]
    assert waits == [0.0, 0.0, 0.5, 1.0, 2.0, 4.0, 5.0, 5.0]


async def test_closing_leaves_no_process(tmp_path: Path) -> None:
    async with relay_to(upstream(tmp_path / "journal")).running() as relay:
        await call(relay, "ok")
        assert len(children()) == 1
    assert children() == []


def left(journal: Path) -> list[int]:
    """Children that servers started and that still run."""
    lines = journal.read_text().splitlines()
    pids = [int(line.split()[1]) for line in lines if line.startswith("child ")]
    assert pids
    return [pid for pid in pids if state(pid) not in ("", "Z")]


def state(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0]
    except OSError:
        return ""


@pytest.mark.parametrize("stubborn", [False, True])
async def test_what_a_dead_server_left_running_is_ended(tmp_path: Path, stubborn: bool) -> None:
    journal = tmp_path / "journal"
    extra = [("FAULTY_STUBBORN", "1")] if stubborn else []
    async with relay_to(upstream(journal, 30.0, *extra)).running() as relay:
        for _ in range(3):
            await call(relay, "orphan")
            await until_ok(relay)
        async with asyncio.timeout(20):
            while left(journal):
                await asyncio.sleep(0.05)


@pytest.mark.parametrize("stubborn", [False, True])
async def test_closing_ends_a_servers_children_and_one_that_ignores_sigterm(
    tmp_path: Path, stubborn: bool
) -> None:
    journal = tmp_path / "journal"
    extra = [("FAULTY_STUBBORN", "1"), ("FAULTY_RESUME", str(tmp_path / "never"))]
    async with relay_to(upstream(journal, 30.0, *extra[not stubborn :])).running() as relay:
        assert not (await call(relay, "parent")).is_error
        deaf = asyncio.create_task(call(relay, "deaf"))  # it does not see that stdin ends
        async with asyncio.timeout(20):
            while "deaf" not in journal.read_text():
                await asyncio.sleep(0.02)
    assert children() == []
    assert left(journal) == []
    assert (await deaf).is_error


async def test_a_server_that_never_answers_the_handshake_does_not_hold_up_the_end(
    tmp_path: Path,
) -> None:
    """Its handshake may take 60 s, and it does not read its input."""
    (tmp_path / "frozen").touch()
    server = upstream(tmp_path / "journal", 30.0, ("FAULTY_FROZEN", str(tmp_path / "frozen")))
    async with asyncio.timeout(20):
        async with relay_to(server).running():
            while not children():
                await asyncio.sleep(0.02)
    assert children() == []
