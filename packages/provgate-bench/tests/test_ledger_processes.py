"""Processes that share one ledger file lose no count, also when one is killed or suspended."""

import asyncio
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from provgate.clock import ManualClock
from provgate_agent.llm.openai_compat import OpenAICompatClient, ProviderConfig
from provgate_agent.llm.stub_server import chat_completion
from provgate_agent.ports import LLMMessage, LLMRequest, Usage
from provgate_bench.ledger import Ledger, LedgerError
from provgate_bench.providers import Catalog, Limits, Provider
from provgate_bench.quota import LedgerQuotaGate

ADDS = 40
SETUP = """
import sys
from pathlib import Path
from provgate.clock import ManualClock
from provgate_agent.ports import Usage
from provgate_bench.ledger import Ledger
from provgate_bench.providers import Catalog
ledger = Ledger(Path(sys.argv[1]), Catalog((), {}, 1.0, ()), ManualClock())
print("ready", flush=True)
"""
ADD = f"""
sys.stdin.readline()
for _ in range({ADDS}):
    ledger.add(sys.argv[2], "m", Usage(1, 1))
"""
HOLD = """
with ledger.locked():
    print("holding", flush=True)
    sys.stdin.readline()
"""


def start(code: str, path: Path, provider: str) -> subprocess.Popen[str]:
    process = subprocess.Popen(
        [sys.executable, "-c", SETUP + code, str(path), provider],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert process.stdout is not None
    assert process.stdout.readline() == "ready\n"
    return process


def open_ledger(path: Path, lock_seconds: float = 30.0) -> Ledger:
    return Ledger(path, Catalog((), {}, 1.0, ()), ManualClock(), lock_seconds)


@contextmanager
def suspended_holder(path: Path) -> Iterator[subprocess.Popen[str]]:
    """A process stopped by the kernel while it holds the lock, in the middle of a change."""
    holder = start(HOLD, path, "cloud")
    assert holder.stdout is not None
    assert holder.stdout.readline() == "holding\n"
    os.kill(holder.pid, signal.SIGSTOP)
    try:
        yield holder
    finally:
        os.kill(holder.pid, signal.SIGCONT)
        holder.communicate("go\n", timeout=60)


def test_counts_of_two_processes_add_up(tmp_path: Path) -> None:
    path = tmp_path / "ledger.json"
    providers = ("cloud", "cloud", "local")
    processes = [start(ADD, path, name) for name in providers]
    for process in processes:
        assert process.stdin is not None
        process.stdin.write("go\n")
        process.stdin.flush()
    for process in processes:
        process.communicate(timeout=60)
        assert process.returncode == 0
    ledger = open_ledger(path)
    assert ledger.today("cloud", "m").requests == 2 * ADDS
    assert ledger.today("cloud", "m").tokens == 4 * ADDS
    assert ledger.today("local", "m").requests == ADDS


def test_a_killed_process_leaves_no_lock_behind(tmp_path: Path) -> None:
    path = tmp_path / "ledger.json"
    open_ledger(path).add("cloud", "m", Usage(1, 1))
    holder = start(HOLD, path, "cloud")
    assert holder.stdout is not None
    assert holder.stdout.readline() == "holding\n"
    waiter = start(ADD, path, "cloud")
    holder.kill()
    holder.communicate(timeout=60)
    waiter.communicate("go\n", timeout=60)
    assert waiter.returncode == 0
    assert open_ledger(path).today("cloud", "m").requests == 1 + ADDS


def test_a_gate_sees_what_another_process_spent(tmp_path: Path) -> None:
    provider = Provider(
        name="cloud",
        kind="cloud",
        base_url="https://cloud.invalid/v1",
        key_env="CLOUD_KEY",
        reset="UTC",
        models=("m",),
        use="dev",
    )
    catalog = Catalog((provider,), {"cloud": {"m": Limits(rpd=3, rpm=2)}}, 1.0, ())
    clock = ManualClock()

    def gate() -> LedgerQuotaGate:
        return LedgerQuotaGate(Ledger(tmp_path / "ledger.json", catalog, clock), catalog, clock)

    one, two = gate(), gate()
    one.record("cloud", "m", Usage(1, 1))
    one.record("cloud", "m", Usage(1, 1))
    assert not two.allow("cloud", "m", 1)  # two in this minute
    clock.advance(61)
    assert two.allow("cloud", "m", 1)
    two.record("cloud", "m", Usage(1, 1))
    assert one.remaining("cloud", "m").requests == 0
    two.exhausted("cloud", "m")
    assert one.remaining("cloud", "m").exhausted


def test_a_suspended_holder_stalls_nobody_and_no_count_is_lost(tmp_path: Path) -> None:
    path = tmp_path / "ledger.json"
    open_ledger(path).add("cloud", "m", Usage(1, 1))
    ledger = open_ledger(path, lock_seconds=0.2)
    with suspended_holder(path) as holder:
        started = time.monotonic()
        with pytest.raises(LedgerError, match=r"held the request ledger .* 0\.2 seconds; let it"):
            ledger.add("cloud", "m", Usage(10, 5))
        assert time.monotonic() - started < 5
        with pytest.raises(LedgerError, match="held the request ledger"):
            ledger.check_writable()
        # Counted at once, for this process and for another one, in the day and the minute.
        for reader in (ledger, open_ledger(path)):
            assert reader.today("cloud", "m").requests == 2
            assert reader.today("cloud", "m").tokens == 17
            assert reader.window("cloud", "m").requests == 2
    assert holder.returncode == 0
    # The holder read the ledger before the late request and has written it back since.
    assert open_ledger(path).today("cloud", "m").requests == 2
    ledger.add("cloud", "m", Usage(1, 1))
    assert open_ledger(path).today("cloud", "m").requests == 3
    assert not list(tmp_path.glob("*.late-*")), "the late request is in the ledger now"


def test_waiting_processes_that_give_up_and_later_ones_add_up(tmp_path: Path) -> None:
    path = tmp_path / "ledger.json"
    give_up = """
ledger._lock_seconds = 0.1
for _ in range(5):
    try:
        ledger.add(sys.argv[2], "m", Usage(1, 1))
    except Exception as exc:
        print(type(exc).__name__, flush=True)
"""
    with suspended_holder(path):
        waiters = [start(give_up, path, "cloud") for _ in range(3)]
        for waiter in waiters:
            out, _ = waiter.communicate(timeout=60)
            assert out.split() == ["LedgerError"] * 5
        assert open_ledger(path).today("cloud", "m").requests == 15
        adders = [start(ADD, path, "cloud") for _ in range(2)]
        for adder in adders:
            assert adder.stdin is not None
            adder.stdin.write("go\n")
            adder.stdin.flush()
    for adder in adders:
        adder.communicate(timeout=60)
        assert adder.returncode == 0
    assert open_ledger(path).today("cloud", "m").requests == 15 + 2 * ADDS


def client(gate: LedgerQuotaGate, http: httpx.AsyncClient) -> OpenAICompatClient:
    config = ProviderConfig("cloud", "https://cloud.invalid/v1", "m", lambda: "k")
    return OpenAICompatClient(config, gate, http, asyncio.sleep)


ASK = LLMRequest("m", (LLMMessage("user", "hi"),), "agent")


def answering() -> httpx.AsyncClient:
    reply = httpx.Response(200, json=chat_completion("hello"))
    return httpx.AsyncClient(transport=httpx.MockTransport(lambda request: reply))


async def test_the_event_loop_runs_on_while_a_request_waits_to_be_counted(tmp_path: Path) -> None:
    path = tmp_path / "ledger.json"
    catalog, clock = Catalog((), {}, 1.0, ()), ManualClock()
    gate = LedgerQuotaGate(open_ledger(path), catalog, clock)
    async with answering() as http:
        with suspended_holder(path):
            waiting = asyncio.create_task(client(gate, http).complete(ASK))
            gaps, last = [], time.monotonic()
            for _ in range(20):
                await asyncio.sleep(0.02)
                gaps.append(time.monotonic() - last)
                last = time.monotonic()
            assert not waiting.done()
            assert max(gaps) < 5, "the loop was never held for the length of the wait"
        await waiting
    assert open_ledger(path).today("cloud", "m").requests == 1


async def test_a_request_cancelled_while_it_waits_is_still_counted(tmp_path: Path) -> None:
    path = tmp_path / "ledger.json"
    gate = LedgerQuotaGate(open_ledger(path), Catalog((), {}, 1.0, ()), ManualClock())
    async with answering() as http:
        with suspended_holder(path):
            waiting = asyncio.create_task(client(gate, http).complete(ASK))
            await asyncio.sleep(0.3)
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting
        await asyncio.get_running_loop().shutdown_default_executor()
    assert open_ledger(path).today("cloud", "m").requests == 1


def leave_a_late_request(path: Path) -> None:
    with suspended_holder(path), pytest.raises(LedgerError):
        open_ledger(path, lock_seconds=0.1).add("cloud", "m", Usage(1, 1))


def test_a_late_file_that_cannot_be_removed_is_counted_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same holds for a process that dies between writing the ledger and removing it."""
    path = tmp_path / "ledger.json"
    leave_a_late_request(path)
    remove = Path.unlink

    def unlink(self: Path, missing_ok: bool = False) -> None:
        if ".late-" in self.name:
            raise PermissionError(1, "Operation not permitted")
        remove(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)
    for requests in (2, 3):
        open_ledger(path).add("cloud", "m", Usage(1, 1))
        assert open_ledger(path).today("cloud", "m").requests == requests
    assert len(list(tmp_path.glob("*.late-*"))) == 1, "still there, and named in the ledger"
    monkeypatch.undo()
    open_ledger(path).add("cloud", "m", Usage(1, 1))
    assert open_ledger(path).today("cloud", "m").requests == 4
    assert not list(tmp_path.glob("*.late-*"))


def test_a_late_file_that_appears_during_a_change_is_not_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One listing decides both what is counted and what is removed."""
    path = tmp_path / "ledger.json"
    ledger = open_ledger(path)
    listing = Ledger._late

    def late(self: Ledger):
        found = listing(self)
        monkeypatch.setattr(Ledger, "_late", listing)
        leave = open_ledger(path, lock_seconds=0.1)
        with pytest.raises(LedgerError):
            leave.add("cloud", "m", Usage(1, 1))
        return found

    monkeypatch.setattr(Ledger, "_late", late)
    ledger.add("cloud", "m", Usage(1, 1))
    assert open_ledger(path).today("cloud", "m").requests == 2
    ledger.add("cloud", "m", Usage(1, 1))
    assert open_ledger(path).today("cloud", "m").requests == 3
