import json
from pathlib import Path

import httpx
import pytest
from provgate_agent.llm.cache import RecordReplayLLM
from provgate_agent.llm.errors import (
    ProviderHTTPError,
    ProviderTransportError,
    ProviderUnavailableError,
    QuotaExhausted,
    ReplayMiss,
    ScriptMissError,
)
from provgate_agent.llm.openai_compat import OpenAICompatClient, ProviderConfig, estimate_tokens
from provgate_agent.llm.scripted import (
    AdversarialPlannerGenerator,
    FunctionGenerator,
    ScriptedLLM,
    ScriptRule,
    plan_rule,
    rules_from_json,
    text,
)
from provgate_agent.llm.serial import ResponseFormatError, response_from_json, response_to_json
from provgate_agent.ports import LLMMessage, LLMRequest, LLMResponse, LLMToolCall, Usage

SECRET = "sk-test-0123456789abcdef"
FIXTURES = Path(__file__).parent / "fixtures"


def request(text_: str = "hello", **kwargs) -> LLMRequest:
    return LLMRequest(
        model="m-1",
        purpose=kwargs.pop("purpose", "planner"),
        messages=(LLMMessage("system", "sys"), LLMMessage("user", text_)),
        **kwargs,
    )


class Ledger:
    def __init__(self, allow: bool = True) -> None:
        self._allow = allow
        self.events: list[tuple] = []

    def allow(self, provider, model, estimated_tokens):
        self.events.append(("allow", provider, model, estimated_tokens))
        return self._allow

    def record(self, provider, model, usage):
        self.events.append(("record", provider, model, usage))

    def exhausted(self, provider, model):
        self.events.append(("exhausted", provider, model))


OK_BODY = {
    "model": "m-1-2026",
    "choices": [
        {
            "message": {
                "content": '{"version": 1}',
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "f", "arguments": '{"a": 1}'},
                    },
                    {
                        "id": "c2",
                        "type": "function",
                        "function": {"name": "g", "arguments": "not json"},
                    },
                    {"id": "c3", "function": {"name": "h", "arguments": {"b": 2}}},
                    "junk",
                ],
            },
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 11, "completion_tokens": 7},
}


def client(handler, ledger=None, key=SECRET, **config):
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    provider = ProviderConfig(
        name="acme", base_url="https://llm.example/v1/", model="m-1", api_key=lambda: key, **config
    )
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenAICompatClient(provider, ledger or Ledger(), http, sleep), sleeps


async def test_request_body_headers_and_response_parsing():
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json=OK_BODY)

    ledger = Ledger()
    llm, _ = client(handler, ledger)
    req = LLMRequest(
        model="m-1",
        purpose="agent",
        messages=(
            LLMMessage("user", "hi"),
            LLMMessage("assistant", "", tool_calls=(LLMToolCall("c0", "f", {"x": 1}),)),
            LLMMessage("tool", "r", tool_call_id="c0"),
        ),
        tools=(
            {"name": "f", "parameters": {"type": "object"}},
            {"type": "function", "function": {"name": "g"}},
        ),
        json_schema={"type": "object"},
        seed=4,
    )
    response = await llm.complete(req)
    [sent] = seen
    assert str(sent.url) == "https://llm.example/v1/chat/completions"
    assert sent.headers["authorization"] == f"Bearer {SECRET}"
    body = json.loads(sent.content)
    assert (body["model"], body["seed"], body["max_tokens"]) == ("m-1", 4, 2048)
    assert body["messages"][1]["tool_calls"][0]["function"] == {"name": "f", "arguments": '{"x":1}'}
    assert body["messages"][2]["tool_call_id"] == "c0"
    assert body["tools"][0] == {
        "type": "function",
        "function": {"name": "f", "parameters": {"type": "object"}},
    }
    assert body["tools"][1]["function"]["name"] == "g"
    assert body["response_format"]["type"] == "json_schema"
    assert response.content == '{"version": 1}'
    assert [(c.name, c.arguments) for c in response.tool_calls] == [
        ("f", {"a": 1}),
        ("g", {}),
        ("h", {"b": 2}),
    ]
    assert response.usage == Usage(11, 7)
    assert (response.provider, response.model) == ("acme", "m-1-2026")
    assert [e[0] for e in ledger.events] == ["allow", "record"]
    assert ledger.events[0][3] == estimate_tokens(req)
    assert llm.requests_sent == 1


async def test_json_object_mode():
    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"message": {}}]})

    llm, _ = client(handler, json_mode="json_object")
    response = await llm.complete(request(json_schema={"type": "object"}))
    assert seen[0]["response_format"] == {"type": "json_object"}
    assert response.content is None
    assert response.usage == Usage()


async def test_429_retries_twice_with_backoff_then_marks_exhausted():
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(429, text=f"slow down {SECRET}")

    ledger = Ledger()
    llm, sleeps = client(handler, ledger, backoff_seconds=(1.5, 3.0))
    with pytest.raises(QuotaExhausted) as info:
        await llm.complete(request())
    assert len(calls) == 3
    assert sleeps == [1.5, 3.0]
    assert ledger.events[-1] == ("exhausted", "acme", "m-1")
    assert SECRET not in str(info.value)


async def test_429_then_success():
    replies = iter([httpx.Response(429), httpx.Response(200, json=OK_BODY)])
    llm, sleeps = client(lambda req: next(replies), backoff_seconds=())
    response = await llm.complete(request())
    assert response.usage.input_tokens == 11
    assert sleeps == [0.0]


async def test_quota_refusal_sends_nothing():
    calls = []
    llm, _ = client(
        lambda req: calls.append(req) or httpx.Response(200, json=OK_BODY), Ledger(allow=False)
    )
    with pytest.raises(QuotaExhausted):
        await llm.complete(request())
    assert calls == []


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        (httpx.Response(500, text=SECRET), ProviderHTTPError),
        (httpx.Response(200, text="not json " + SECRET), ProviderHTTPError),
        (httpx.Response(200, json=[SECRET]), ProviderHTTPError),
        (httpx.Response(200, json={"choices": []}), ProviderHTTPError),
    ],
)
async def test_errors_never_contain_the_key(reply, error):
    llm, _ = client(lambda req: reply)
    with pytest.raises(error) as info:
        await llm.complete(request())
    assert SECRET not in str(info.value)
    assert SECRET not in repr(info.value.args)
    assert info.value.__cause__ is None


async def test_transport_failure_is_typed_and_key_free():
    def handler(req):
        raise httpx.ConnectError(f"cannot reach with {req.headers['authorization']}")

    llm, _ = client(handler)
    with pytest.raises(ProviderTransportError) as info:
        await llm.complete(request())
    assert SECRET not in str(info.value)
    assert info.value.__cause__ is None
    assert info.value.__context__ is not None


async def test_missing_key_means_unavailable():
    llm, _ = client(lambda req: httpx.Response(200, json=OK_BODY), key=None)
    with pytest.raises(ProviderUnavailableError):
        await llm.complete(request())


def test_provider_repr_hides_the_key():
    provider = ProviderConfig("acme", "https://x", "m", lambda: SECRET)
    assert SECRET not in repr(provider)


# ---- record and replay -----------------------------------------------------------


async def test_record_then_replay_with_zero_requests(tmp_path):
    inner = ScriptedLLM([ScriptRule("planner", "", (text("answer"),))])
    recorder = RecordReplayLLM(inner, tmp_path)
    req = request()
    initial = await recorder.complete(req)
    assert (recorder.hits, recorder.misses, recorder.requests_sent) == (0, 1, 1)
    key = req.canonical_hash()
    stored = tmp_path / key[:2] / f"{key}.json"
    assert stored.is_file()
    assert recorder.contains(req)
    assert [p.name for p in stored.parent.iterdir()] == [f"{key}.json"]
    bytes_before = stored.read_bytes()

    replay = RecordReplayLLM(None, tmp_path)
    again = await replay.complete(req)
    assert again == initial
    assert (replay.hits, replay.misses, replay.requests_sent) == (1, 0, 0)
    assert await recorder.complete(req) == initial
    assert len(inner.requests) == 1
    assert stored.read_bytes() == bytes_before


async def test_replay_miss_without_inner(tmp_path):
    replay = RecordReplayLLM(None, tmp_path)
    with pytest.raises(ReplayMiss) as info:
        await replay.complete(request("never seen"))
    assert info.value.key == request("never seen").canonical_hash()
    assert replay.misses == 1
    assert replay.requests_sent == 0


async def test_failed_inner_call_records_nothing(tmp_path):
    recorder = RecordReplayLLM(ScriptedLLM(), tmp_path)
    with pytest.raises(ScriptMissError):
        await recorder.complete(request())
    assert list(tmp_path.iterdir()) == []


def test_response_serialisation_round_trip_and_errors():
    response = LLMResponse(
        "x", (LLMToolCall("1", "f", {"a": [1]}),), Usage(3, 4), "length", "p", "m"
    )
    assert response_from_json(response_to_json(response)) == response
    assert response_from_json({"content": {"b": 1}}).content == '{"b":1}'
    for bad in [
        [],
        {"content": 3},
        {"tool_calls": {}},
        {"usage": []},
        {"usage": {"input_tokens": "1"}},
        {"tool_calls": ["x"]},
        {"tool_calls": [{"arguments": []}]},
        {"model": 1},
    ]:
        with pytest.raises(ResponseFormatError):
            response_from_json(bad)


# ---- ScriptedLLM -------------------------------------------------------------------


async def test_rules_serve_in_order_then_repeat_and_estimate_usage():
    llm = ScriptedLLM([plan_rule("weather", "one", "two"), plan_rule("", "fallback")])
    texts = [(await llm.complete(request("weather in Oslo"))).content for _ in range(3)]
    assert texts == ["one", "two", "two"]
    other = await llm.complete(request("something else"))
    assert other.content == "fallback"
    assert other.usage.input_tokens == len("sys" + "something else") // 4


async def test_fixture_file_rules(tmp_path):
    llm = ScriptedLLM.from_fixture(FIXTURES / "scripted_weather.json")
    plan = await llm.complete(request("What is the weather in Oslo?"))
    assert json.loads(plan.content or "")["version"] == 1
    parsed = await llm.complete(request("Instruction:\nIs it raining", purpose="parser"))
    assert json.loads(parsed.content or "") == {"value": True}
    assert parsed.usage == Usage(5, 2)
    with pytest.raises(ScriptMissError):
        await llm.complete(request("unrelated", purpose="agent"))


@pytest.mark.parametrize(
    "document",
    [
        [],
        {"rules": {}},
        {"rules": [1]},
        {"rules": [{"purpose": "boss"}]},
        {"rules": [{"purpose": "agent", "match": 1}]},
    ],
)
def test_bad_fixtures_are_rejected(document):
    with pytest.raises(ValueError, match=r"must|need"):
        rules_from_json(document)


async def test_generators_and_adversarial_planner():
    planner = AdversarialPlannerGenerator("undefined_ref", "list_mail", "send_email", "to")
    llm = ScriptedLLM(
        generators={
            "planner": planner,
            "agent": FunctionGenerator(lambda req, i: text(f"call {i}")),
        }
    )
    plan = json.loads((await llm.complete(request())).content or "")
    assert plan["body"][2]["args"]["to"] == {"ref": "never_defined"}
    assert (await llm.complete(request(purpose="agent"))).content == "call 0"
    assert (await llm.complete(request(purpose="agent"))).content == "call 1"
