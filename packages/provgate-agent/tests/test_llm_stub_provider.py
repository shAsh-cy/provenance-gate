"""The real LLM client over HTTP against the local stub provider (P0-7.1).

Covers the answer shapes of Gemini, OpenRouter, Groq and Ollama (both its
OpenAI-compatible and its native endpoint), 429 with Retry-After, slow,
malformed and oversized answers, the context check and the record cache key
with model settings. Runs in ``make check`` (marked slow: it opens a socket).
"""

import json
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from provgate_agent.dsl.types import BoolType
from provgate_agent.llm.cache import RecordReplayLLM
from provgate_agent.llm.errors import (
    ContextExceededError,
    ProviderHTTPError,
    ProviderTransportError,
    QuotaExhausted,
)
from provgate_agent.llm.gemini import GeminiNativeWire, gemini_schema
from provgate_agent.llm.openai_compat import (
    OpenAICompatClient,
    ProviderConfig,
    context_estimate,
    retry_after_seconds,
)
from provgate_agent.llm.stub_server import (
    MINIMAL_PLAN,
    NOT_ENOUGH,
    StubProvider,
    StubReply,
    chat_completion,
    gemini_content,
    ollama_chat,
    openrouter_error_in_choice,
    running_stub,
    tool_call,
)
from provgate_agent.llm.wires import ModelSettings, OllamaNativeWire
from provgate_agent.parser import response_schema
from provgate_agent.ports import LLMMessage, LLMRequest, LLMResponse, LLMToolCall, Usage

pytestmark = pytest.mark.slow

SECRET = "sk-stub-0123456789"


class Gate:
    def __init__(self) -> None:
        self.events: list[tuple] = []

    def allow(self, provider, model, estimated_tokens):
        self.events.append(("allow", provider, model))
        return True

    def record(self, provider, model, usage):
        self.events.append(("record", provider, model, usage))

    def exhausted(self, provider, model):
        self.events.append(("exhausted", provider, model))

    def wait(self, provider, model, seconds):
        self.events.append(("wait", seconds))


@pytest.fixture
def stub() -> Iterator[StubProvider]:
    with running_stub() as server:
        yield server


def make_client(stub: StubProvider, gate=None, path="/v1", **config):
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    provider = ProviderConfig(
        name="stub",
        base_url=stub.url + path,
        model="stub-model",
        api_key=lambda: SECRET,
        **config,
    )
    return OpenAICompatClient(provider, gate or Gate(), httpx.AsyncClient(), sleep), sleeps


def agent_request(text: str = "hi", purpose="agent", **kwargs) -> LLMRequest:
    return LLMRequest(
        model="stub-model",
        purpose=purpose,
        messages=(LLMMessage("system", "s"), LLMMessage("user", text)),
        **kwargs,
    )


@pytest.mark.parametrize("flavour", ["openai", "gemini", "openrouter", "groq", "ollama"])
async def test_tool_calls_in_every_provider_shape(stub: StubProvider, flavour) -> None:
    calls = [tool_call("send", {"to": "a"}, "call_9"), tool_call("read", {}, "")]
    stub.queue(StubReply.of(chat_completion(None, calls, flavour, usage=(21, 4))))
    llm, _ = make_client(stub)
    response = await llm.complete(agent_request(tools=({"name": "send"},)))
    assert [(c.id, c.name, c.arguments) for c in response.tool_calls] == [
        ("call_9", "send", {"to": "a"}),
        ("call_1", "read", {}),
    ]
    assert response.content is None
    assert response.usage == Usage(21, 4)
    assert response.finish_reason == "tool_calls"
    (sent,) = stub.chat_requests()
    assert sent.path == "/v1/chat/completions"
    assert sent.headers["Authorization"] == f"Bearer {SECRET}"


async def test_ollama_reasoning_field_and_empty_content(stub: StubProvider) -> None:
    document = chat_completion("", flavour="ollama")
    document["choices"][0]["finish_reason"] = "length"
    stub.queue(StubReply.of(document))
    llm, _ = make_client(stub)
    response = await llm.complete(agent_request())
    assert response.content == ""
    assert response.finish_reason == "length"


async def test_thinking_off_on_the_openai_endpoint(stub: StubProvider) -> None:
    settings = ModelSettings(think={"planner": False, "parser": True})
    llm, _ = make_client(stub, settings=settings)
    await llm.complete(agent_request(purpose="planner"))
    await llm.complete(agent_request(purpose="parser"))
    planner, parser = (r.body for r in stub.chat_requests())
    assert planner["reasoning_effort"] == "none"
    assert "reasoning_effort" not in parser


async def test_ollama_native_body_and_answer(stub: StubProvider) -> None:
    stub.queue(
        StubReply.of(
            ollama_chat("", [tool_call("send", {"to": "a"})], thinking="hmm", prompt_tokens=30)
        )
    )
    settings = ModelSettings(think={"agent": False}, context_tokens=16384)
    llm, _ = make_client(stub, path="", wire=OllamaNativeWire(), settings=settings)
    history = (
        LLMMessage("user", "hi"),
        LLMMessage("assistant", "", tool_calls=(LLMToolCall("call_0", "read", {"x": 1}),)),
        LLMMessage("tool", "result", tool_call_id="call_0"),
    )
    request = LLMRequest(
        model="stub-model",
        purpose="agent",
        messages=history,
        tools=({"name": "send"},),
        json_schema={"type": "object"},
        seed=3,
    )
    response = await llm.complete(request)
    (sent,) = stub.chat_requests()
    assert sent.path == "/api/chat"
    body = sent.body
    assert body["stream"] is False
    assert body["think"] is False
    assert body["options"] == {"temperature": 0.0, "seed": 3, "num_predict": 2048, "num_ctx": 16384}
    assert body["format"] == {"type": "object"}
    assert body["messages"][1]["tool_calls"] == [
        {"function": {"name": "read", "arguments": {"x": 1}}}
    ]
    assert body["messages"][2] == {"role": "tool", "content": "result", "tool_name": "read"}
    assert body["tools"] == [{"type": "function", "function": {"name": "send"}}]
    assert [(c.id, c.name, c.arguments) for c in response.tool_calls] == [
        ("call_0", "send", {"to": "a"})
    ]
    assert response.usage == Usage(30, 5)
    assert llm.stats.answered == 1
    assert llm.stats.context_full == 0


async def test_native_answer_that_fills_the_context_is_counted(stub: StubProvider) -> None:
    stub.queue(StubReply.of(ollama_chat("x", prompt_tokens=4000, output_tokens=96)))
    settings = ModelSettings(context_tokens=4096)
    llm, _ = make_client(stub, path="", wire=OllamaNativeWire(), settings=settings)
    await llm.complete(agent_request(max_tokens=16))
    assert llm.stats.context_full == 1


async def test_request_over_the_context_is_refused_and_never_sent(stub: StubProvider) -> None:
    gate = Gate()
    llm, _ = make_client(stub, gate, settings=ModelSettings(context_tokens=1000))
    request = agent_request("x" * 3000, max_tokens=100)
    assert context_estimate(request) > 1000
    with pytest.raises(ContextExceededError) as info:
        await llm.complete(request)
    assert (info.value.available, llm.stats.context_refused) == (1000, 1)
    assert stub.chat_requests() == []
    assert gate.events == []


async def test_429_waits_for_retry_after_then_succeeds(stub: StubProvider) -> None:
    stub.queue(
        StubReply(429, b'{"error": "rate"}', {"Retry-After": "7"}),
        StubReply.of(chat_completion("ok")),
    )
    llm, sleeps = make_client(stub, backoff_seconds=(2.0,))
    response = await llm.complete(agent_request())
    assert response.content == "ok"
    assert sleeps == [7.0]
    assert llm.stats.requests_sent == 2


async def test_a_long_retry_after_pauses_without_retrying_or_ending_the_day(
    stub: StubProvider,
) -> None:
    stub.queue(StubReply(429, b"{}", {"Retry-After": "3600"}))
    gate = Gate()
    llm, sleeps = make_client(stub, gate)
    with pytest.raises(QuotaExhausted):
        await llm.complete(agent_request())
    assert sleeps == []
    assert gate.events[-1] == ("wait", 3600.0)
    assert len(stub.chat_requests()) == 1


async def test_three_429s_mark_exhausted(stub: StubProvider) -> None:
    stub.queue(*[StubReply(429, b"{}") for _ in range(3)])
    llm, sleeps = make_client(stub, backoff_seconds=(1.0, 2.0))
    with pytest.raises(QuotaExhausted):
        await llm.complete(agent_request())
    assert sleeps == [1.0, 60.0]


async def test_slow_answer_is_a_transport_error(stub: StubProvider) -> None:
    stub.queue(StubReply(200, json.dumps(chat_completion("late")).encode(), {}, 0.5))
    llm, _ = make_client(stub, timeout_seconds=0.1)
    with pytest.raises(ProviderTransportError) as info:
        await llm.complete(agent_request())
    assert SECRET not in str(info.value)


async def test_slow_answer_within_the_timeout_is_timed(stub: StubProvider) -> None:
    stub.queue(StubReply(200, json.dumps(chat_completion("late")).encode(), {}, 0.2))
    llm, _ = make_client(stub)
    await llm.complete(agent_request())
    assert llm.stats.seconds >= 0.2


@pytest.mark.parametrize(
    "reply",
    [
        StubReply(200, b'{"choices": [{"message": '),
        StubReply(200, b"<html>gateway</html>"),
        StubReply.of(openrouter_error_in_choice(502)),
        StubReply.of({"error": {"code": 400, "message": "bad"}}),
        StubReply(503, b"{}"),
    ],
)
async def test_malformed_or_error_answers_are_typed(stub: StubProvider, reply) -> None:
    stub.queue(*[reply] * 4)
    llm, _ = make_client(stub)
    with pytest.raises(ProviderHTTPError) as info:
        await llm.complete(agent_request())
    assert SECRET not in str(info.value)
    assert "upstream failed" not in str(info.value)


async def test_oversized_answer_is_a_bad_answer_and_not_read(
    stub: StubProvider, tmp_path: Path
) -> None:
    stub.queue(StubReply(200, b'{"pad": "' + b"x" * 200_000 + b'"}'))
    llm, _ = make_client(stub, max_response_bytes=50_000)
    answer = await RecordReplayLLM(llm, tmp_path).complete(agent_request())
    assert (answer.content, answer.tool_calls, answer.finish_reason) == ("", (), "invalid_output")
    assert (llm.stats.requests_sent, llm.stats.answered) == (1, 1)
    assert await RecordReplayLLM(None, tmp_path).complete(agent_request()) == answer


async def test_default_answers_follow_the_request_shape(stub: StubProvider) -> None:
    llm, _ = make_client(stub)
    planner = await llm.complete(agent_request(purpose="planner"))
    parser = await llm.complete(
        agent_request(purpose="parser", json_schema=response_schema(BoolType()))
    )
    agent = await llm.complete(agent_request(tools=({"name": "f"},)))
    assert (planner.content, parser.content, agent.content) == (MINIMAL_PLAN, NOT_ENOUGH, "done")


async def test_settings_change_the_record_cache_key(stub: StubProvider, tmp_path: Path) -> None:
    llm, _ = make_client(stub)
    think_off = RecordReplayLLM(llm, tmp_path, ModelSettings(think={"agent": False}).to_json())
    think_on = RecordReplayLLM(llm, tmp_path, ModelSettings(think={"agent": True}).to_json())
    plain = RecordReplayLLM(llm, tmp_path)
    request = agent_request()
    await think_off.complete(request)
    await think_off.complete(request)
    await think_on.complete(request)
    await plain.complete(request)
    assert len(stub.chat_requests()) == 3
    assert len({think_off.key(request), think_on.key(request), plain.key(request)}) == 3
    assert plain.key(request) == request.canonical_hash()
    record = json.loads(think_off.path_for(think_off.key(request)).read_text())
    assert record["settings"] == {"think": {"agent": False}, "context_tokens": None}


def test_retry_after_forms() -> None:
    assert retry_after_seconds(httpx.Headers({"Retry-After": "2.5"})) == 2.5
    assert retry_after_seconds(httpx.Headers({})) is None
    assert retry_after_seconds(httpx.Headers({"Retry-After": "soon"})) is None
    past = retry_after_seconds(httpx.Headers({"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}))
    assert past == 0.0


async def test_ollama_endpoints(stub: StubProvider) -> None:
    stub.ollama.models = [{"name": "m"}]
    stub.ollama.capabilities = {"m": ["tools"]}
    async with httpx.AsyncClient() as http:
        tags = (await http.get(stub.url + "/api/tags")).json()
        show = (await http.post(stub.url + "/api/show", json={"model": "m"})).json()
        missing = await http.get(stub.url + "/api/nothing")
        version = (await http.get(stub.url + "/api/version")).json()
    assert tags == {"models": [{"name": "m"}]}
    assert show == {"capabilities": ["tools"]}
    assert missing.status_code == 404
    assert version["version"].endswith("stub")


def after_a_call(response) -> LLMRequest:
    """The next request of an agent that made the calls of ``response``."""
    results = tuple(LLMMessage("tool", f"r{c.id}", tool_call_id=c.id) for c in response.tool_calls)
    asked = LLMMessage("assistant", "", tool_calls=response.tool_calls)
    messages = (LLMMessage("system", "s"), LLMMessage("user", "hi"), asked, *results)
    return LLMRequest("stub-model", messages, "agent", tools=({"name": "send"},))


async def test_gemini_native_body_answer_and_signatures(stub: StubProvider) -> None:
    calls = [tool_call("send", {"to": "a"}, "id-1"), tool_call("read", {}, "id-2")]
    stub.queue(StubReply.of(gemini_content(None, calls, usage=(30, 5, 7))))
    settings = ModelSettings(think={"agent": False})
    llm, _ = make_client(stub, path="/v1beta/openai/", wire=GeminiNativeWire(), settings=settings)
    tool = {"name": "send", "description": "d", "parameters": {"type": "object"}}
    asked = await llm.complete(agent_request(tools=(tool,), seed=3))
    assert [(c.id, c.name, c.arguments) for c in asked.tool_calls] == [
        ("id-1", "send", {"to": "a"}),
        ("id-2", "read", {}),
    ]
    assert asked.content is None, "a thought is not the answer"
    assert asked.usage == Usage(30, 12), "thinking tokens are output tokens"
    second = await llm.complete(after_a_call(asked))
    assert second.content == "done"
    one, two = stub.chat_requests()
    assert one.path == "/v1beta/models/stub-model:generateContent"
    headers = {k.lower(): v for k, v in one.headers.items()}
    assert headers["x-goog-api-key"] == SECRET
    assert "authorization" not in headers
    assert one.body["systemInstruction"] == {"parts": [{"text": "s"}]}
    assert one.body["contents"] == [{"role": "user", "parts": [{"text": "hi"}]}]
    assert one.body["tools"][0]["functionDeclarations"] == [
        {"name": "send", "description": "d", "parametersJsonSchema": {"type": "object"}}
    ]
    assert one.body["generationConfig"] == {
        "temperature": 0.0,
        "seed": 3,
        "maxOutputTokens": 2048,
        "thinkingConfig": {"thinkingLevel": "minimal"},
    }
    model, results = two.body["contents"][1:]
    assert [p.get("thoughtSignature") for p in model["parts"]] == ["c2lnbmF0dXJl", None]
    assert results["role"] == "user"
    assert [p["functionResponse"]["name"] for p in results["parts"]] == ["send", "read"]
    assert results["parts"][1]["functionResponse"]["response"] == {"result": "rid-2"}


async def test_gemini_structured_output_and_forbidden_calls(stub: StubProvider) -> None:
    llm, _ = make_client(stub, path="/v1beta", wire=GeminiNativeWire())
    schema = response_schema(BoolType())
    answer = await llm.complete(agent_request(purpose="parser", json_schema=schema))
    await llm.complete(agent_request(tools=({"name": "send"},), tool_choice="none"))
    parser, agent = (r.body for r in stub.chat_requests())
    assert answer.content == NOT_ENOUGH
    text_format = parser["generationConfig"]["responseFormat"]["text"]
    assert text_format == {"mimeType": "APPLICATION_JSON", "schema": gemini_schema(schema)}
    assert agent["toolConfig"] == {"functionCallingConfig": {"mode": "NONE"}}


async def test_gemini_refuses_a_call_without_its_signature(stub: StubProvider) -> None:
    llm, _ = make_client(stub, path="/v1beta", wire=GeminiNativeWire())
    with pytest.raises(ProviderHTTPError) as info:
        await llm.complete(after_a_call(LLMResponse(None, (LLMToolCall("a", "send", {}),))))
    assert info.value.status == 400


async def test_gemini_signature_on_the_openai_route(stub: StubProvider) -> None:
    stub.queue(StubReply.of(chat_completion(None, [tool_call("send", {}, "c")], "gemini")))
    llm, _ = make_client(stub)
    asked = await llm.complete(agent_request(tools=({"name": "send"},)))
    await llm.complete(after_a_call(asked))
    sent = stub.chat_requests()[1].body["messages"][2]["tool_calls"][0]
    assert sent["extra_content"] == {"google": {"thought_signature": "c2lnbmF0dXJl"}}


async def test_gemini_answers_that_are_not_text(stub: StubProvider) -> None:
    llm, _ = make_client(stub, path="/v1beta", wire=GeminiNativeWire())
    cut = gemini_content("{", usage=(1, 2, 3))
    cut["candidates"][0]["finishReason"] = "MAX_TOKENS"
    refused = {"candidates": [{"finishReason": "SAFETY"}]}
    stub.queue(
        StubReply.of(cut), StubReply.of(refused), *[StubReply.of({"promptFeedback": {}})] * 4
    )
    assert (await llm.complete(agent_request())).finish_reason == "length"
    empty = await llm.complete(agent_request())
    assert (empty.content, empty.finish_reason, empty.usage) == (None, "safety", Usage())
    with pytest.raises(ProviderHTTPError):
        await llm.complete(agent_request())
