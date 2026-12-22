"""The quiet guard and the wait for it, from recorded ``/proc`` readings and fakes.

Nothing here reads the load of the machine the tests run on.
"""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from provgate_bench.perf import wait
from provgate_bench.perf.cli import EXIT_NOT_QUIET
from provgate_bench.perf.quiet import (
    CpuTicks,
    QuietGuard,
    Verdict,
    combine,
    cpu_shares,
    cpu_ticks,
    cpu_times,
    idle_percent,
    mem_available_mb,
    ollama_reader,
    ollama_state,
    own_cpu_seconds,
    own_tree,
)

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
LATER = NOW + timedelta(minutes=4)
FIXTURES = Path(__file__).parent / "fixtures"
SECOND = 100
"""Clock ticks."""


def _proc(root: Path, reading: dict) -> Path:
    root.mkdir()
    (root / "stat").write_text(reading["stat"] + "\nintr 1 2 3\n", encoding="utf-8")
    for pid, line in reading["processes"].items():
        (root / pid).mkdir()
        (root / pid / "stat").write_text(line + "\n", encoding="utf-8")
    return root


def _guard(before: Path, after: Path, seconds: float, own: set[int], load: float) -> QuietGuard:
    """The real guard over two directories in the shape of ``/proc``."""
    now = before

    def sleep(_: float) -> None:
        nonlocal now
        now = after

    return QuietGuard(
        ps=dict,
        load1=lambda: load,
        mem_mb=lambda: 4096,
        cpu=lambda: cpu_times(now),
        ticks=lambda: cpu_ticks(now),
        monotonic=lambda: seconds if now == after else 0.0,
        tree=lambda: own,
        own=lambda: sum(cpu_times(now)[pid][1] for pid in own if pid in cpu_times(now)),
        sleep=sleep,
        now=lambda: NOW,
    )


def _recorded(name: str, tmp_path: Path, load: float, own: set[int] | None = None) -> Verdict:
    reading = json.loads((FIXTURES / f"proc-{name}.json").read_text(encoding="utf-8"))
    before = _proc(tmp_path / "before", reading["before"])
    after = _proc(tmp_path / "after", reading["after"])
    return _guard(before, after, reading["seconds"], own or set(), load).verdict()


def test_a_recorded_busy_reading_is_refused_and_says_what_was_busy(tmp_path: Path) -> None:
    verdict = _recorded("busy", tmp_path, load=0.1)
    assert not verdict.valid
    assert verdict.cpu_idle_percent == 0.0
    assert verdict.sample_seconds == 30.0
    assert verdict.reasons[0] == "the CPUs were 0.0% idle, below 85%"
    shares = [h.cpu_share for h in verdict.heavy]
    assert shares == sorted(shares, reverse=True)
    assert min(shares) > 0.2
    assert len(verdict.reasons) == 2 + len(verdict.heavy)
    assert verdict.reasons[-1] == "processes that ended meanwhile used 298% of a CPU"
    assert "used 68% of a CPU" in verdict.reasons[1]


def test_a_quiet_reading_passes_whatever_the_load_average_says(tmp_path: Path) -> None:
    verdict = _recorded("quiet", tmp_path, load=19.0)
    assert verdict.valid
    assert (verdict.cpu_idle_percent, verdict.load1) == (96.0, 19.0)
    shown = verdict.to_json()
    assert (shown["cpu_idle_percent"], shown["sample_seconds"]) == (96.0, 30.0)


def _line(pid: int, name: str, seconds: float) -> str:
    return f"{pid} ({name}) S 1 {'0 ' * 9}{round(seconds * SECOND)} 0"


@pytest.mark.parametrize(
    ("idle", "other", "own", "valid"),
    [
        (85.0, 6.0, 0.0, True),
        (84.9, 0.0, 0.0, False),
        (96.0, 6.3, 0.0, False),
        (85.0, 0.0, 25.0, True),
    ],
    ids=["at both limits", "not idle enough", "one process", "the benchmark itself"],
)
def test_both_limits(idle: float, other: float, own: float, valid: bool, tmp_path: Path) -> None:
    """``other`` and ``own`` are CPU seconds used in a window of 30 seconds."""
    readings = []
    for name, part in (("before", 0.0), ("after", 1.0)):
        ticks = round(180 * part * idle), round(180 * part * (100 - idle))
        rest = 180 * (100 - idle) / 100 - other - own
        processes = {"7": _line(7, "perf", own * part), "9": _line(9, "other", other * part)}
        processes |= {str(n): _line(n, "small", rest / 5 * part) for n in range(20, 25)}
        stat = f"cpu  {ticks[1]} 0 0 {ticks[0]} 0 0 0 0 0 0"
        readings.append(_proc(tmp_path / name, {"stat": stat, "processes": processes}))
    verdict = _guard(readings[0], readings[1], 30.0, {7}, 1.0).verdict()
    assert verdict.valid == valid, verdict.reasons


def test_many_small_processes_are_named_when_the_machine_is_not_idle(tmp_path: Path) -> None:
    before = {"stat": "cpu  0 0 0 0 0 0 0 0", "processes": {}}
    after = {
        "stat": "cpu  2250 0 0 6750 0 0 0 0",
        "processes": {str(n): _line(n, f"job{n}", n / 2) for n in range(1, 10)},
    }
    readings = _proc(tmp_path / "before", before), _proc(tmp_path / "after", after)
    verdict = _guard(*readings, 30.0, set(), 1.0).verdict()
    assert verdict.heavy == ()
    assert verdict.reasons == (
        "the CPUs were 75.0% idle, below 85%; busiest: job9 15%, job8 13%, job7 12% of a CPU",
    )


def test_waiting_for_a_disk_is_not_idle_and_guest_time_counts_once(tmp_path: Path) -> None:
    root = _proc(tmp_path / "p", {"stat": "cpu  10 1 2 80 7 0 0 0 5 1", "processes": {}})
    assert cpu_ticks(root) == CpuTicks(idle=80, total=100, disk=7)


def test_counters_that_did_not_move_are_not_quiet() -> None:
    assert idle_percent(CpuTicks(5, 10), CpuTicks(5, 10)) == 0.0


def test_a_process_that_started_in_the_window_counts() -> None:
    before = {4: ("old", 50.0)}
    after = {4: ("new, same number", 6.0), 5: ("new", 9.0), 6: ("ours", 9.0)}
    shares = cpu_shares(before, after, 30.0, {6})
    assert [(h.pid, round(h.cpu_share, 2)) for h in shares] == [(5, 0.3), (4, 0.2)]


def _window(
    tmp_path: Path, *, idle: float, disk: float = 0, own: float = 0, others: dict[str, float]
) -> QuietGuard:
    """Six CPUs for 60 seconds; the numbers are CPU seconds, ``ended`` left no process."""
    used = own + sum(others.values())
    assert idle + disk + used == 360
    after = {"7": _line(7, "perf", own)}
    after |= {str(n): _line(n, k, v) for n, (k, v) in enumerate(others.items(), 20) if k != "ended"}
    ticks = [round(t * SECOND) for t in (used, 0, 0, idle, disk)]
    start = {"stat": "cpu  0 0 0 0 0 0 0 0", "processes": {"7": _line(7, "perf", 0)}}
    end = {"stat": f"cpu  {' '.join(map(str, ticks))} 0 0 0", "processes": after}
    return _guard(_proc(tmp_path / "a", start), _proc(tmp_path / "b", end), 60.0, {7}, 1.0)


def _during(guard: QuietGuard) -> Verdict:
    end = guard.watch()
    guard.sleep(60)  # the benchmark
    return end()


def test_the_benchmark_itself_and_its_disk_do_not_count_while_it_runs(tmp_path: Path) -> None:
    verdict = _during(_window(tmp_path, idle=200, disk=50, own=105, others={"small": 5}))
    assert verdict.valid, verdict.reasons
    assert verdict.others_cpu_percent == 1.4
    assert verdict.to_json()["others_cpu_percent"] == 1.4


@pytest.mark.parametrize(
    ("others", "reason"),
    [
        ({"rustc": 13}, "process 20 (rustc) used 22% of a CPU"),
        ({"ended": 13}, "processes that ended meanwhile used 22% of a CPU"),
        ({"ended": 52.5}, "processes that ended meanwhile used 88% of a CPU"),
        ({f"job{n}": 11 for n in range(5)}, "others used 15.3% of all CPUs, above 15%"),
    ],
    ids=["one process", "ended", "ended, below 15% of all CPUs", "many small ones"],
)
def test_work_during_the_benchmark_is_refused(
    others: dict[str, float], reason: str, tmp_path: Path
) -> None:
    idle = 260 - sum(others.values())
    verdict = _during(_window(tmp_path, idle=idle, own=100, others=others))
    assert verdict.reasons == (reason,)


def test_work_that_ended_inside_a_reading_is_refused(tmp_path: Path) -> None:
    verdict = _window(tmp_path, idle=330, others={"ended": 30}).verdict()
    assert verdict.cpu_idle_percent > 85
    assert verdict.reasons == ("processes that ended meanwhile used 50% of a CPU",)


def test_own_time_includes_children_that_ended(tmp_path: Path) -> None:
    def line(pid: int, parent: int, *ticks: int) -> str:
        return f"{pid} (x) S {parent} {'0 ' * 9}{' '.join(map(str, ticks))} 0"

    processes = {
        "7": line(7, 1, 100, 50, 30, 20),
        "8": line(8, 7, 200, 0, 0, 0),
        "9": line(9, 1, 900, 0, 0, 0),
    }
    root = _proc(tmp_path / "p", {"stat": "cpu  0", "processes": processes})
    assert own_cpu_seconds(7, root) == 4.0


# ---- waiting -----------------------------------------------------------------------


def _verdict(*reasons: str) -> Verdict:
    return Verdict(9.0, 100, (), "no model loaded", 20.0 if reasons else 95.0, 30.0, reasons)


def _guard_of(verdicts: list[Verdict], clock: list[float]) -> Callable[[], Verdict]:
    given = iter(verdicts)

    def guard() -> Verdict:
        clock[0] += 30
        return next(given)

    return guard


def test_the_wait_ends_at_the_earliest_quiet_reading(capsys: pytest.CaptureFixture[str]) -> None:
    clock = [0.0]
    guard = _guard_of([_verdict("process 7 (rustc) used 98% of a CPU"), _verdict()], clock)
    assert wait.wait(guard, 30, lambda: clock[0], lambda: "12:00:00")
    assert capsys.readouterr().out == (
        "12:00:00 busy: process 7 (rustc) used 98% of a CPU\n"
        "12:00:00 quiet: the CPUs were 95.0% idle\n"
    )


def test_the_wait_gives_up_after_its_minutes() -> None:
    clock = [0.0]
    guard = _guard_of([_verdict("busy")] * 100, clock)
    assert not wait.wait(guard, 30, lambda: clock[0], lambda: "")
    assert clock[0] == 30 * 60


def test_ctrl_c_ends_the_wait_in_one_sentence(capsys: pytest.CaptureFixture[str]) -> None:
    def interrupted() -> Verdict:
        raise KeyboardInterrupt

    assert wait.main([], guard=interrupted) == 130
    said = capsys.readouterr().out.splitlines()[-1]
    assert said == "Stopped waiting; the perf stage did not run and has no stamp."


def test_a_machine_that_is_never_quiet_ends_with_a_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert wait.main(["--minutes", "0"], guard=lambda: _verdict("busy")) == EXIT_NOT_QUIET
    printed = capsys.readouterr().out
    assert "has no stamp" in printed
    assert "make perf-when-quiet" in printed
    assert wait.main(["--minutes", "0"], guard=_verdict) == 0


def test_ollama_states() -> None:
    assert ollama_state(None, {}, NOW) == ("not reachable", None)
    assert ollama_state({}, {}, NOW) == ("no model loaded", None)
    expired = {"m": NOW - timedelta(seconds=1)}
    assert ollama_state(expired, expired, NOW) == ("loaded, expired: m", None)
    state, reason = ollama_state({"m": LATER}, {"m": LATER}, NOW)
    assert state == "loaded: m"
    assert reason is not None
    assert "cannot tell" in reason
    state, reason = ollama_state({"m": LATER}, {"m": LATER + timedelta(seconds=2)}, NOW)
    assert state == "serving requests: m"
    assert reason is not None
    assert "served a request" in reason


def test_combine_is_valid_only_when_both_are() -> None:
    calm, busy = _verdict(), _verdict("the CPUs were 20.0% idle, below 85%")
    assert combine(calm, calm, calm)["valid"] is True
    joined = combine(busy, calm, calm)
    assert joined["valid"] is False
    assert joined["reasons"] == ["before: the CPUs were 20.0% idle, below 85%"]


def test_ollama_reader_parses_api_ps() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/ps"
        models = [{"name": "qwen3:8b", "expires_at": "2026-12-14T17:37:43.15+05:30"}]
        return httpx.Response(200, json={"models": [*models, {"name": "x", "expires_at": 3}]})

    read = ollama_reader("http://ollama", httpx.Client(transport=httpx.MockTransport(answer)))
    loaded = read()
    assert loaded is not None
    assert loaded["qwen3:8b"] == datetime(2026, 12, 14, 12, 7, 43, 150000, tzinfo=UTC)
    assert loaded["x"] > LATER, "an unreadable expiry counts as far in the future"


def test_ollama_reader_unreachable_is_none() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no")

    assert ollama_reader("http://x", httpx.Client(transport=httpx.MockTransport(refuse)))() is None


def test_proc_readers_on_a_fake_proc(tmp_path: Path) -> None:
    for pid, ppid, name, utime in ((1, 0, "init", 100), (2, 1, "a (b) c", 50), (3, 2, "kid", 7)):
        (tmp_path / str(pid)).mkdir()
        fields = ["S", str(ppid), *["0"] * 9, str(utime), "20"]
        (tmp_path / str(pid) / "stat").write_text(f"{pid} ({name}) {' '.join(fields)}\n")
    (tmp_path / "self").mkdir()
    (tmp_path / "meminfo").write_text("MemTotal: 100 kB\nMemAvailable:  2097152 kB\n")
    times = cpu_times(tmp_path)
    assert times[2][0] == "a (b) c"
    assert times[3][1] > 0
    assert own_tree(2, tmp_path) == {2, 3}
    assert mem_available_mb(tmp_path) == 2048
