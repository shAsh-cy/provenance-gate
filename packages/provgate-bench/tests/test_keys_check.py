"""keys-check reports key names only and never a value."""

import json
import logging
from pathlib import Path

import httpx
import pytest
from provgate.clock import ManualClock
from provgate_agent.ports import Usage
from provgate_bench.keys_check import (
    OllamaProbe,
    OllamaStatus,
    Reach,
    candidate_urls,
    default_gateway,
    loaded_models,
    main,
    ollama_busy,
    ollama_lines,
    reach,
    read_default_gateway,
    remote_model,
)
from provgate_bench.ledger import Ledger
from provgate_bench.providers import load_catalog

SECRET = "sk-PLANTED-test-value-0123456789"


def ollama_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/api/tags":
        models = [{"name": "qwen3:8b"}, {"name": "nomic-embed-text"}, {"size": 1}]
        return httpx.Response(200, json={"models": models})
    if request.method == "GET":  # /api/version and /api/ps: answered, nothing loaded
        return httpx.Response(200, json={"version": "x", "models": []})
    name = json.loads(request.content)["model"]
    if name == "qwen3:8b":
        return httpx.Response(200, json={"capabilities": ["completion", "tools"]})
    return httpx.Response(500)


def unreachable(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


def client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_planted_secret_never_appears_in_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    env_file = tmp_path / "env"
    env_file.write_text(f"GEMINI_API_KEY={SECRET}\nGROQ_API_KEY=\nOPENROUTER_API_KEY='{SECRET}'\n")
    env = {"PROVGATE_ENV_FILE": str(env_file)}
    caplog.set_level(logging.DEBUG)
    code = main(
        ["--ledger", str(tmp_path / "ledger.json")],
        env=env,
        http=client(unreachable),
        clock=ManualClock(),
    )
    out = capsys.readouterr()
    assert code == 0
    assert SECRET not in out.out + out.err + caplog.text
    assert "sk-" not in out.out
    lines = {line.split()[0]: line for line in out.out.splitlines() if line.startswith("  ")}
    assert "GEMINI_API_KEY" in lines["gemini"]
    assert "not configured" not in lines["gemini"]
    assert "not configured" in lines["groq"]
    assert "not configured" not in lines["openrouter"]
    assert "not reachable at http://127.0.0.1:11434 (ConnectError)" in lines["ollama"]


def test_reports_ollama_tool_models_and_quota_left(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clock = ManualClock(1_800_000_000.0)
    ledger_path = tmp_path / "ledger.json"
    ledger = Ledger(ledger_path, load_catalog(), clock)
    for _ in range(3):
        ledger.add("gemini", "gemini-3.5-flash-lite", Usage(10, 1))
    ledger.mark_exhausted("groq", "openai/gpt-oss-20b")
    env = {"OLLAMA_BASE_URL": "http://ollama.test:11434"}
    main(["--ledger", str(ledger_path)], env=env, http=client(ollama_handler), clock=clock)
    out = capsys.readouterr().out
    assert "Env file variable PROVGATE_ENV_FILE: not set" in out
    assert "tool-calling models: qwen3:8b; would use: qwen3:8b" in out
    assert "gemini/gemini-3.5-flash-lite: requests 472, tokens no limit" in out
    assert "groq/openai/gpt-oss-20b: requests 950, tokens 190000" in out
    assert "marked exhausted" in out
    assert "cerebras" not in out.split("Quota left today")[1]


def test_unreadable_ledger_is_reported_not_fatal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "ledger.json"
    bad.write_text("{")
    assert main(["--ledger", str(bad)], env={}, http=client(unreachable)) == 0
    assert "ledger unreadable" in capsys.readouterr().out


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json={"nope": 1}),
        httpx.Response(200, text="not json"),
        httpx.Response(503),
    ],
)
def test_odd_ollama_answers_count_as_unreachable(response: httpx.Response) -> None:
    status = OllamaProbe(client(lambda _: response)).probe("http://x")
    assert not status.reachable


def test_usable_model_prefers_the_configured_candidates() -> None:
    status = OllamaStatus("u", True, "", ("a", "b", "c"), ("a", "c"))
    assert status.usable_model(["c", "a"]) == "c"
    assert status.usable_model(["z"]) == "a"
    assert OllamaStatus("u", True, "", ("b",), ()).usable_model(["b"]) is None


# ---- addresses, the bridge, /api/ps -------------------------------------------------------

ROUTES = (
    "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\n"
    "eth0\t00000000\t01B012AC\t0003\t0\t0\t0\t00000000\n"
    "eth0\t00B012AC\t00000000\t0001\t0\t0\t0\t00F0FFFF\n"
)


def test_default_gateway_from_the_route_table(tmp_path: Path) -> None:
    assert default_gateway(ROUTES) == "172.18.176.1"
    assert default_gateway("Iface\tDestination\tGateway\neth0\t00000000\tzz\n") is None
    assert default_gateway("") is None
    table = tmp_path / "route"
    table.write_text(ROUTES)
    assert read_default_gateway(table) == "172.18.176.1"
    assert read_default_gateway(tmp_path / "absent") is None
    assert candidate_urls("http://127.0.0.1:11434/", "172.18.176.1") == (
        "http://127.0.0.1:11434",
        "http://172.18.176.1:11434",
    )
    assert candidate_urls("http://h:1", None) == ("http://h:1", "http://127.0.0.1:11434")


PS = {
    "models": [
        {"name": "qwen3:8b", "size": 100, "size_vram": 80, "context_length": 16384},
        {"name": "other", "size": 0, "size_vram": 0},
        "junk",
    ]
}


def local_ollama(request: httpx.Request) -> httpx.Response:
    if request.url.host == "172.18.176.1":
        raise httpx.ConnectTimeout("no route", request=request)
    if request.url.path == "/api/version":
        return httpx.Response(200, json={"version": "x"}, headers={"Server": "ollama-bridge"})
    if request.url.path == "/api/ps":
        return httpx.Response(200, json=PS)
    return ollama_handler(request)


def test_keys_check_names_the_address_the_bridge_and_the_gpu_share(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    table = tmp_path / "route"
    table.write_text(ROUTES)
    argv = ["--ledger", str(tmp_path / "l.json"), "--route-table", str(table)]
    assert main(argv, env={}, http=client(local_ollama), clock=ManualClock()) == 0
    out = capsys.readouterr().out
    assert "http://127.0.0.1:11434       answered through the bridge" in out
    assert "http://172.18.176.1:11434    no answer (ConnectTimeout)" in out
    assert "Set: OLLAMA_BASE_URL=http://127.0.0.1:11434" in out
    assert "qwen3:8b: loaded, context_length 16384, on GPU 80.0%" in out
    assert "llama3.1:8b: not loaded now" in out


def test_nothing_answering_points_at_the_bridge() -> None:
    lines = ollama_lines([Reach("http://a", False, "ConnectError")], None, ["m"])
    assert "make ollama-bridge" in lines[-1]
    direct = reach(client(lambda r: httpx.Response(200, json={})), "http://h")
    assert (direct.answered, direct.bridge, direct.detail) == (True, False, "directly")


def test_loaded_models_and_ollama_busy() -> None:
    loaded = loaded_models(client(local_ollama), "http://127.0.0.1:11434")
    assert loaded is not None
    assert [m.name for m in loaded] == ["qwen3:8b", "other"]
    assert loaded[0].gpu_share == 0.8
    assert loaded[1].gpu_share is None
    assert loaded_models(client(unreachable), "http://h") is None
    empty = client(lambda r: httpx.Response(200, json={"models": "x"}))
    assert loaded_models(empty, "http://h") == ()
    assert ollama_busy("http://127.0.0.1:11434/", client(local_ollama))
    assert not ollama_busy("http://h", client(unreachable))
    idle = client(lambda r: httpx.Response(200, json={"models": []}))
    assert not ollama_busy("http://h", idle)


def test_remote_models_are_never_used() -> None:
    assert remote_model("glm-5.3-flash:cloud")
    assert remote_model("gpt-oss:120b-cloud")
    assert not remote_model("qwen3:8b")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            names = [{"name": "glm-5.3-flash:cloud"}, {"name": "qwen3:8b"}]
            return httpx.Response(200, json={"models": names})
        return httpx.Response(200, json={"capabilities": ["tools"]})

    status = OllamaProbe(client(handler)).probe("http://h")
    assert status.tool_models == ("qwen3:8b",)
