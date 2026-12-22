"""Two processes that share one ledger file lose no count, also after one is killed."""

import subprocess
import sys
from pathlib import Path

from provgate.clock import ManualClock
from provgate_agent.ports import Usage
from provgate_bench.ledger import Ledger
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


def open_ledger(path: Path) -> Ledger:
    return Ledger(path, Catalog((), {}, 1.0, ()), ManualClock())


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
