"""The quiet guard: load, other busy processes and a loaded Ollama model, from fakes."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from provgate_bench.perf.quiet import (
    MAX_LOAD1,
    QuietGuard,
    Verdict,
    combine,
    cpu_times,
    heavy_processes,
    mem_available_mb,
    ollama_reader,
    ollama_state,
    own_tree,
)

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
LATER = NOW + timedelta(minutes=4)


def guard(load: float, before: dict, after: dict, ps: list) -> QuietGuard:
    reads = iter(ps)
    cpu = iter([before, after])
    return QuietGuard(
        ps=lambda: next(reads),
        load1=lambda: load,
        mem_mb=lambda: 4096,
        cpu=lambda: next(cpu),
        tree=lambda: {1, 2},
        sleep=lambda s: None,
        now=lambda: NOW,
        seconds=2.0,
    )


def test_a_quiet_machine_is_valid() -> None:
    procs = {1: ("python", 1.0), 7: ("bash", 0.1)}
    verdict = guard(0.3, procs, {1: ("python", 9.0), 7: ("bash", 0.2)}, [None, None]).verdict()
    assert verdict.valid
    assert verdict.to_json()["mem_available_mb"] == 4096
    assert verdict.ollama == "not reachable"


def test_load_above_the_limit_is_invalid() -> None:
    verdict = guard(MAX_LOAD1 + 0.01, {}, {}, [{}, {}]).verdict()
    assert not verdict.valid
    assert verdict.reasons == (f"load1 1.51 is above {MAX_LOAD1}",)


def test_another_busy_process_is_invalid_but_our_own_tree_is_not() -> None:
    before = {1: ("perf", 0.0), 2: ("gateway", 0.0), 9: ("pytest", 5.0), 10: ("idle", 1.0)}
    after = {1: ("perf", 2.0), 2: ("gateway", 1.9), 9: ("pytest", 6.2), 10: ("idle", 1.5)}
    verdict = guard(0.2, before, after, [{}, {}]).verdict()
    assert [(h.pid, h.name) for h in verdict.heavy] == [(9, "pytest")]
    assert verdict.reasons == ("process 9 (pytest) used 60% of a CPU",)


def test_heavy_processes_ignore_processes_that_started_during_the_sample() -> None:
    assert heavy_processes({}, {5: ("new", 9.0)}, 2.0, ()) == ()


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
    calm = Verdict(0.2, 100, (), "no model loaded")
    busy = Verdict(2.0, 100, (), "no model loaded", ("load1 2.0 is above 1.5",))
    assert combine(calm, calm)["valid"] is True
    joined = combine(busy, calm)
    assert joined["valid"] is False
    assert joined["reasons"] == ["before: load1 2.0 is above 1.5"]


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
