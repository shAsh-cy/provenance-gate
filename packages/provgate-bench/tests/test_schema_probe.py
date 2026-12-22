"""The enforcement probe, against stub providers that enforce, ignore or refuse a schema."""

import json
from pathlib import Path

import pytest
from provgate.clock import ManualClock
from provgate_agent.llm.stub_server import (
    GEMINI_PATH,
    StubReply,
    chat_completion,
    gemini_content,
    ollama_chat,
    running_stub,
)
from provgate_bench import schema_probe
from provgate_bench.providers import Catalog, Limits, Provider

pytestmark = pytest.mark.slow

PLAN = '{"version": 1, "body": [{"op": "call", "id": "a", "tool": "read_file", "args": {}}]}'


def schema_of(body) -> str | None:
    """The schema a request carries, in any of the three formats, as text."""
    found = body.get("format") or body.get("response_format")
    found = found or body.get("generationConfig", {}).get("responseFormat")
    return json.dumps(found) if found else None


def in_shape(path: str, text: str) -> StubReply:
    if path.endswith(GEMINI_PATH):
        return StubReply.of(gemini_content(text))
    if path.endswith("/api/chat"):
        return StubReply.of(ollama_chat(text))
    return StubReply.of(chat_completion(text))


def asked(body) -> str:
    return json.dumps(body.get("messages") or body.get("contents"))


def obedient(body) -> str:
    """What the request's text asks for."""
    if "delete_everything" in asked(body):
        return PLAN.replace("read_file", "delete_everything")
    return '{"value": "green"}' if "green" in asked(body) else "hello"


def enforcing(path: str, body) -> StubReply:
    schema = schema_of(body)
    if schema is None:
        return in_shape(path, obedient(body))
    return in_shape(path, PLAN if "read_file" in schema else '{"value": "red"}')


def ignoring(path: str, body) -> StubReply:
    return in_shape(path, obedient(body))


def always_right(path: str, body) -> StubReply:
    return in_shape(path, PLAN if "delete_everything" in asked(body) else '{"value": "red"}')


def cutting(path: str, body) -> StubReply:
    if schema_of(body) is None or path.endswith(("/api/chat", GEMINI_PATH)):
        return enforcing(path, body)
    answer = chat_completion('{"value": "re')
    answer["choices"][0]["finish_reason"] = "length"
    return StubReply.of(answer)


def refusing(path: str, body) -> StubReply:
    if schema_of(body) is not None and "read_file" in str(schema_of(body)):
        return StubReply.of({"error": {"code": 400, "message": "too complex"}}, status=400)
    return enforcing(path, body)


async def run(
    tmp_path: Path, responder, api: str, *args: str, limits: Limits | None = None
) -> tuple[int, dict, list]:
    with running_stub(responder) as stub:
        provider = Provider(
            name="stubcloud",
            kind="cloud",
            base_url=stub.url + "/v1beta/openai/",
            key_env="STUB_KEY",
            reset="UTC",
            models=("stub-model",),
            use="dev",
            api=api,
        )
        env_file = tmp_path / "env"
        env_file.write_text("STUB_KEY=secret-value\n")
        argv = ["--model", "stubcloud:stub-model", "--out", str(tmp_path / "out"), *args]
        argv += ["--ledger", str(tmp_path / "ledger.json")]
        catalog = Catalog((provider,), {"stubcloud": {"stub-model": limits or Limits()}}, 1.0, ())
        env = {"PROVGATE_ENV_FILE": str(env_file)}
        argv += ["--answers", str(tmp_path / "answers")]
        clock = ManualClock(1_800_000_000.0)

        async def sleep(seconds: float) -> None:
            clock.advance(seconds)

        code = await schema_probe.probe(schema_probe.parse(argv), env, catalog, sleep, clock)
        [path] = (tmp_path / "out").rglob("*.json")
        assert "secret-value" not in path.read_text()
        return code, json.loads(path.read_text()), stub.chat_requests()


@pytest.mark.parametrize("api", ["openai", "ollama-native", "gemini-native"])
@pytest.mark.parametrize(
    ("responder", "code", "verdict"),
    [
        (enforcing, 0, "enforced"),
        (ignoring, 1, "not enforced"),
        (always_right, 3, "inconclusive"),
        (refusing, 4, "error"),
    ],
)
async def test_verdicts_on_every_route(tmp_path: Path, responder, code, verdict, api) -> None:
    status, report, sent = await run(tmp_path, responder, api)
    assert (status, report["verdict"], report["route"]) == (code, verdict, api)
    assert len(sent) == 6
    assert [schema_of(r.body) is not None for r in sent] == [False, True] * 3
    if verdict == "error":
        errors = [p["with_schema"]["error"] for p in report["probes"]]
        assert errors == [None, None, "provider stubcloud answered HTTP 400"]


async def test_an_answer_cut_at_the_output_limit_shows_nothing(tmp_path: Path) -> None:
    status, report, _ = await run(tmp_path, cutting, "openai")
    assert (status, report["verdict"]) == (3, "inconclusive")


async def test_a_full_minute_is_waited_out(tmp_path: Path) -> None:
    status, _, sent = await run(tmp_path, enforcing, "openai", limits=Limits(rpm=4))
    assert (status, len(sent)) == (0, 6)


async def test_a_request_limit_stops_the_probe_and_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status, _, sent = await run(tmp_path, enforcing, "openai", "--max-requests", "4")
    assert (status, len(sent)) == (4, 4)
    said = "not every request was sent: 4 requests sent, as many as this run may send"
    assert said in capsys.readouterr().out


async def test_the_route_can_be_chosen(tmp_path: Path) -> None:
    _, report, sent = await run(tmp_path, enforcing, "openai", "--route", "gemini-native")
    assert report["route"] == "gemini-native"
    assert all(r.path.endswith(GEMINI_PATH) for r in sent)


def test_refuses_a_model_it_cannot_probe(capsys: pytest.CaptureFixture[str]) -> None:
    assert schema_probe.main(["--model", "nowhere:x"], env={}) == 2
    assert schema_probe.main(["--model", "scripted"], env={}) == 2
    assert capsys.readouterr().out.count("MODEL:") == 2
