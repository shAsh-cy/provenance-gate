"""keys-check reports key names only and never a value."""

import json
import logging
from pathlib import Path

import httpx
import pytest
from provgate.clock import ManualClock
from provgate_agent.ports import Usage
from provgate_bench.keys_check import OllamaProbe, OllamaStatus, main
from provgate_bench.ledger import Ledger
from provgate_bench.providers import load_catalog

SECRET = "sk-PLANTED-test-value-0123456789"


def ollama_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/api/tags":
        models = [{"name": "qwen3:8b"}, {"name": "nomic-embed-text"}, {"size": 1}]
        return httpx.Response(200, json={"models": models})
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
