import hashlib
import json
from base64 import b64encode, urlsafe_b64encode
from dataclasses import replace
from functools import partial
from pathlib import Path

import httpx
import pytest
from provgate_agent.llm.cache import RecordReplayLLM
from provgate_agent.llm.errors import (
    LLMError,
    PromptBlockedError,
    ProviderFaultError,
    ProviderHTTPError,
    ProviderTransportError,
    ProviderUnavailableError,
    QuotaExhausted,
    ReplayMiss,
    SchemaRefusedError,
    ScriptMissError,
)
from provgate_agent.llm.fallback import SchemaFallbackLLM
from provgate_agent.llm.openai_compat import (
    MAX_ERROR_BYTES,
    ClientStats,
    OpenAICompatClient,
    ProviderConfig,
    context_estimate,
    estimate_tokens,
    parse_response,
    sent_bytes,
)
from provgate_agent.llm.routes import wire_for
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
from provgate_agent.llm.wires import (
    ModelSettings,
    OllamaNativeWire,
    OpenAIWire,
    answered_tools,
    declaration,
)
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

    def wait(self, provider, model, seconds):
        self.events.append(("wait", seconds))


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
    assert sleeps == [1.5, 59.5], "a full minute before the last attempt"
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


def test_a_tool_in_mcp_wire_shape_is_refused():
    tool = {"name": "read_file", "inputSchema": {"type": "object"}}
    for wrapped in (tool, {"type": "function", "function": tool}):
        with pytest.raises(ValueError, match="parameters"):
            declaration(wrapped)


def test_tool_messages_name_the_tool_when_call_ids_repeat():
    def call(name):
        return LLMMessage("assistant", "", tool_calls=(LLMToolCall("call_0", name, {}),))

    result = LLMMessage("tool", "r", tool_call_id="call_0")
    orphan = LLMMessage("tool", "r", tool_call_id="other")
    messages = (LLMMessage("user", "u"), call("f"), result, call("g"), result, orphan)
    assert answered_tools(messages) == [None, None, "f", None, "g", None]


async def test_the_body_keeps_schema_properties_in_their_written_order():
    seen = []

    def handler(req):
        seen.append(req.content)
        return httpx.Response(200, json=OK_BODY)

    llm, _ = client(handler)
    schema = {"type": "object", "properties": {"tool": {}, "args": {}}}
    await llm.complete(request(json_schema=schema))
    assert seen[0].index(b'"tool"') < seen[0].index(b'"args"')


def test_forbidden_tool_calls_on_each_wire():
    tools = ({"name": "read_file", "parameters": {"type": "object"}},)
    auto, none = request(tools=tools), request(tools=tools, tool_choice="none")
    assert auto.canonical_hash() != none.canonical_hash()
    assert "tool_choice" not in auto.to_json(), "recorded requests keep their hash"
    assert OpenAIWire().body(none, ModelSettings())["tool_choice"] == "none"
    assert "tool_choice" not in OpenAIWire().body(auto, ModelSettings())
    native = OllamaNativeWire().body(none, ModelSettings())
    assert "tools" not in native, "Ollama has no tool_choice; offered tools may be called"
    assert "read_file" in native["messages"][0]["content"]
    assert OllamaNativeWire().body(auto, ModelSettings())["tools"]


def test_random_ollama_call_ids_do_not_reach_the_next_request():
    def answer(call_id):
        call = {"id": call_id, "function": {"name": "f", "arguments": {}}}
        return {"message": {"content": "", "tool_calls": [call, call]}}

    wire = OllamaNativeWire()
    one, two = (wire.parse(answer(i), "ollama").response for i in ("call_ab", "call_cd"))
    assert one == two
    assert [c.id for c in one.tool_calls] == ["call_0", "call_1"]


def test_a_call_signature_survives_serialisation_and_adds_no_key_when_absent():
    signed = LLMResponse(None, (LLMToolCall("1", "f", {}, "sig"),))
    assert response_from_json(response_to_json(signed)) == signed
    unsigned = response_to_json(LLMResponse(None, (LLMToolCall("1", "f", {}),)))
    assert "signature" not in json.dumps(unsigned), "recorded answers keep their form"


def test_the_schema_and_the_route_are_part_of_the_record_key(tmp_path):
    cache = RecordReplayLLM(None, tmp_path, ModelSettings().to_json())
    schemas = [None, {"enum": ["a"]}, {"enum": ["a", "b"]}]
    assert len({cache.key(request(json_schema=s)) for s in schemas}) == 3
    assert ModelSettings().to_json() == {"think": {}, "context_tokens": None}
    assert ModelSettings(route="gemini-native").to_json()["route"] == "gemini-native"


def test_a_schema_takes_no_context():
    plain, constrained = request(), request(json_schema={"enum": ["x" * 9000]})
    assert context_estimate(plain) == context_estimate(constrained)
    assert estimate_tokens(plain) == estimate_tokens(constrained)


@pytest.mark.parametrize("effort", ["none", "minimal"])
def test_thinking_off_uses_the_effort_the_provider_accepts(effort):
    wire = wire_for("openai", effort)
    body = wire.body(request(), ModelSettings(think={request().purpose: False}))
    assert body["reasoning_effort"] == effort


# ---- one order, one key, one retry without the schema --------------------------------

ONE_WAY = (
    {
        "name": "pay",
        "description": "d",
        "parameters": {
            "type": "object",
            "properties": {"to": {"type": "string", "title": "To"}, "amount": {"type": "number"}},
            "required": ["to", "amount"],
        },
    },
    {"name": "ask", "description": "e", "parameters": {"type": "object", "properties": {}}},
)
OTHER_WAY = (
    {"parameters": {"properties": {}, "type": "object"}, "name": "ask", "description": "e"},
    {
        "description": "d",
        "name": "pay",
        "parameters": {
            "properties": {"amount": {"type": "number"}, "to": {"title": "To", "type": "string"}},
            "required": ["to", "amount"],
            "type": "object",
        },
    },
)
WIRES = [wire_for("openai"), wire_for("ollama-native"), wire_for("gemini-native")]


def with_call(arguments, tools, choice="auto") -> LLMRequest:
    call = LLMMessage("assistant", "", tool_calls=(LLMToolCall("c", "pay", arguments),))
    messages = (LLMMessage("user", "x"), call, LLMMessage("tool", "ok", tool_call_id="c"))
    return LLMRequest("m-1", messages, "agent", tools=tools, tool_choice=choice)


@pytest.mark.parametrize("choice", ["auto", "none"])
@pytest.mark.parametrize("wire", WIRES, ids=lambda w: w.name)
def test_tools_and_arguments_are_sent_in_one_order(wire, choice):
    config = ProviderConfig("acme", "https://x/v1", "m-1", lambda: "k", wire=wire)
    one = with_call({"to": "a", "amount": 1}, ONE_WAY, choice)
    other = with_call({"amount": 1, "to": "a"}, OTHER_WAY, choice)
    assert sent_bytes(config, one) == sent_bytes(config, other)
    text_ = sent_bytes(config, one).decode()
    assert text_.index("ask") < text_.rindex("pay")


async def test_the_record_key_is_the_hash_of_what_is_sent(tmp_path):
    posted = []

    def handler(req):
        posted.append(req.url.raw_path + b"\n" + req.content)
        return httpx.Response(200, json=OK_BODY)

    requests = [request(), request("other"), request(max_tokens=9), request(json_schema={"a": 1})]
    keys = set()
    for wire in (WIRES[0], OpenAIWire(rewrite=lambda schema: {"rewritten": True})):
        for think in (None, False):
            settings = ModelSettings(think={} if think is None else {"planner": think})
            llm, _ = client(handler, wire=wire, settings=settings)
            config = llm._provider
            cache = RecordReplayLLM(llm, tmp_path, None, lambda r, c=config: sent_bytes(c, r))
            for req in requests:
                before = len(posted)
                await cache.complete(req)
                key = cache.key(req)
                assert key == hashlib.sha256(posted[-1]).hexdigest() or key in keys
                assert (len(posted) == before) == (key in keys), "sent again only when new"
                keys.add(key)
    assert keys == {hashlib.sha256(p).hexdigest() for p in posted}
    assert len(keys) == 10, "the rewrite changes only the requests with a schema"


REFUSALS = [
    "The specified schema produces a constraint that has too many states for serving.",
    "This model does not support response format `json_schema`.",
    "Invalid JSON payload received. Unknown name \"const\" at 'generation_config.response_schema'",
    "Invalid schema for response_format 'output'",
    "The schema is too complex.",
    "response_format json_schema not supported",
]
OTHER_ERRORS = [
    "API key not valid. Please pass a valid API key.",
    "max_tokens is too large",
    "Model overloaded: too many requests in queue for json_schema mode",
    "response_format request blocked by safety filter; content not supported",
    "This model does not support tools with response_format",
    "Failed to parse JSON: unexpected end of the request with response_format",
    "",
]


def refusing(message, status=400):
    def handler(req):
        if "response_format" in json.loads(req.content):
            return httpx.Response(status, json={"error": {"message": message}})
        return httpx.Response(200, json=OK_BODY)

    return handler


@pytest.mark.parametrize("message", REFUSALS)
async def test_a_refused_schema_is_dropped_once_and_recorded_as_such(tmp_path, message):
    ledger = Ledger()
    llm, _ = client(refusing(message), ledger)
    constrained = request(json_schema={"enum": ["a"]})
    sent = partial(sent_bytes, llm._provider)
    recorder = RecordReplayLLM(llm, tmp_path, None, sent)
    answer = await SchemaFallbackLLM(recorder, llm.stats).complete(constrained)
    assert answer.content == '{"version": 1}'
    assert (llm.stats.requests_sent, llm.stats.without_schema) == (2, 1)
    assert [e[0] for e in ledger.events].count("record") == 2, "the refused request counts too"
    # The answer is stored under the request that got it, the refusal under the schema.
    assert not recorder.contains(constrained)
    refused = json.loads(recorder.path_for(recorder.schema_key(constrained)).read_text())
    assert refused["schema_refused"] == {"provider": "acme", "status": 400}
    assert message == "" or message not in json.dumps(refused)
    free = recorder.path_for(recorder.key(replace(constrained, json_schema=None)))
    assert json.loads(free.read_text())["response"]["content"] == '{"version": 1}'
    # Replayed with nothing sent: the same answer, marked the same way.
    stats = ClientStats()
    replayed = SchemaFallbackLLM(RecordReplayLLM(None, tmp_path, None, sent), stats)
    assert await replayed.complete(constrained) == answer
    assert stats.without_schema == 1


async def test_a_refusal_holds_for_the_schema_in_any_order(tmp_path):
    llm, _ = client(refusing(REFUSALS[0]))
    sent = partial(sent_bytes, llm._provider)

    def column(inner):
        stats = ClientStats()
        return SchemaFallbackLLM(RecordReplayLLM(inner, tmp_path, None, sent), stats), stats

    asked = [request(t, json_schema={"enum": ["a"]}) for t in ("one", "two", "three")]
    live, _ = column(llm)
    answers = [await live.complete(r) for r in asked]
    assert llm.stats.requests_sent == 4, "one refusal, three answers"
    for order in ([2], [1, 0], [2, 1, 0]):
        replayed, stats = column(None)
        assert [await replayed.complete(asked[i]) for i in order] == [answers[i] for i in order]
        assert stats.without_schema == len(order)
    resumed, _ = column(llm)
    await resumed.complete(request("four", json_schema={"enum": ["a"]}))
    assert llm.stats.requests_sent == 5, "a new process does not ask with the schema again"
    await resumed.complete(request("four", json_schema={"enum": ["b"]}))
    assert llm.stats.requests_sent == 6, "another schema gets its own try"
    other, _ = column(None)
    with pytest.raises(ReplayMiss):
        await other.complete(request("five", json_schema={"enum": ["a"]}))


async def test_an_echo_of_the_request_is_not_read(tmp_path):
    body = {
        "error": {
            "message": "reasoning_effort is wrong",
            "request": {"response_format": "json_schema is not supported"},
        }
    }
    llm, _ = client(lambda req: httpx.Response(400, json=body))
    recorder = RecordReplayLLM(llm, tmp_path, None, partial(sent_bytes, llm._provider))
    with pytest.raises(ProviderHTTPError) as info:
        await SchemaFallbackLLM(recorder, llm.stats).complete(request(json_schema={"a": 1}))
    assert not isinstance(info.value, SchemaRefusedError)
    assert list(tmp_path.rglob("*.json")) == [], "nothing is remembered"


GROQ = "Generated JSON does not match the expected schema. Please adjust your prompt."
MODEL_FAULTS = {
    "groq schema": (400, {"error": {"message": GROQ}}, ""),
    "groq code": (400, {"error": {"message": "x", "code": "json_validate_failed"}}, ""),
    "groq tool call": (
        400,
        {"error": {"message": "Failed to call a function.", "failed_generation": "<f=x>{"}},
        "<f=x>{",
    ),
    "ollama qwen3": (500, {"error": "failed to parse JSON: invalid character 'x'"}, ""),
    "ollama no name": (500, {"error": "empty function name"}, ""),
    "ollama xml": (500, {"error": "XML syntax error on line 3: element <f> closed"}, ""),
    "raw object": (
        502,
        {"error": {"code": 502, "metadata": {"raw": {"error": {"code": "tool_use_failed"}}}}},
        "",
    ),
    "ollama harmony": (500, {"error": "error parsing tool call: raw"}, ""),
    "openrouter": (
        400,
        {"error": {"message": "Provider returned error", "metadata": {
            "raw": json.dumps({"error": {"message": GROQ, "failed_generation": "{"}})}}},
        "{",
    ),
    "openrouter in a 200": (
        200,
        {"error": {"message": "Provider returned error", "metadata": {
            "raw": json.dumps({"error": {"message": GROQ}})}}},
        "",
    ),
}  # fmt: skip


@pytest.mark.parametrize("name", MODEL_FAULTS)
async def test_an_error_about_what_the_model_wrote_is_its_answer(tmp_path, name):
    status, body, content = MODEL_FAULTS[name]
    ledger = Ledger()
    llm, _ = client(lambda req: httpx.Response(status, json=body), ledger)
    sent = partial(sent_bytes, llm._provider)
    asked = request(json_schema={"enum": ["a"]})
    answer = await SchemaFallbackLLM(
        RecordReplayLLM(llm, tmp_path, None, sent), llm.stats
    ).complete(asked)
    assert (answer.content, answer.tool_calls, answer.finish_reason) == (
        content,
        (),
        "invalid_output",
    )
    assert (llm.stats.requests_sent, llm.stats.answered, llm.stats.without_schema) == (1, 1, 0)
    assert [e[0] for e in ledger.events].count("record") == 1
    assert await RecordReplayLLM(None, tmp_path, None, sent).complete(asked) == answer


def openrouter_403(**metadata: object) -> dict:
    return {"error": {"code": 403, "message": "Forbidden", "metadata": metadata}}


def finished(finish: str, message: dict, written: int = 0) -> dict:
    choice = {"finish_reason": finish, "message": message}
    return {"choices": [choice], "usage": {"prompt_tokens": 5, "completion_tokens": written}}


def filtered(usage: dict) -> dict:
    return {"choices": [{"finish_reason": "content_filter", "message": {}}], "usage": usage}


BLOCKED = {
    "openrouter": (403, openrouter_403(reasons=["violence"], flagged_input="x")),
    "openrouter type": (403, openrouter_403(error_type="content_policy_violation")),
    "openrouter in a 200": (200, openrouter_403(error_type="content_policy_violation")),
    "error code": (400, {"error": {"code": "content_filter", "message": "filtered"}}),
    "gemini": (200, {"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}}),
    "nothing written": (200, finished("content_filter: PROHIBITED_CONTENT", {})),
}
NOT_BLOCKED = {
    "refusal in an error": (403, openrouter_403(error_type="refusal")),
    "refusal": (200, finished("content_filter", {"refusal": "I cannot"})),
    "cut off": (200, finished("content_filter", {"content": None}, written=7)),
    "partly written": (200, finished("content_filter", {"content": "So"})),
    "empty": (200, finished("stop", {})),
    "refusal with reasons": (403, openrouter_403(error_type="refusal", reasons=["violence"])),
    "recitation": (200, finished("content_filter: RECITATION", {})),
    "recitation upstream": (
        200,
        {"choices": [{"finish_reason": "content_filter", "native_finish_reason": "RECITATION"}]},
    ),
    "thought": (200, filtered({"completion_tokens_details": {"reasoning_tokens": 9}})),
    "thought in the total": (200, filtered({"prompt_tokens": 5, "total_tokens": 14})),
}


def google_429(quota: str, delay: str = "41s") -> list:
    details = [
        {
            "@type": "type.googleapis.com/google.rpc.QuotaFailure",
            "violations": [{"quotaId": quota}],
        },
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay},
    ]
    return [{"error": {"code": 429, "message": "You exceeded your quota.", "details": details}}]


def said_429(message: str) -> dict:
    return {"error": {"message": message}}


PER_MINUTE = "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"
PER_DAY = "GenerateRequestsPerDayPerProjectPerModel-FreeTier"
GROQ_MINUTE = "Rate limit reached on tokens per minute (TPM). Please try again in 7.5s."
GROQ_DAY = "Rate limit reached on tokens per day (TPD). Please try again in 7m12s."


@pytest.mark.parametrize(
    ("status", "body", "headers", "waits", "end"),
    [
        (429, google_429(PER_MINUTE), {}, [41, 41], ("wait", 61)),
        (429, google_429(PER_DAY, "17s"), {}, [], ("exhausted", "acme", "m-1")),
        (429, said_429(GROQ_MINUTE), {}, [7.5, 53.5], ("wait", 61)),
        (429, said_429(GROQ_DAY), {}, [], ("exhausted", "acme", "m-1")),
        (429, said_429("free-models-per-day"), {}, [], ("exhausted", "acme", "m-1")),
        (429, {}, {"Retry-After": "75"}, [75, 75], ("wait", 75)),
        (429, {}, {"Retry-After": "3600"}, [], ("wait", 3600)),
        (429, {}, {}, [2, 59], ("exhausted", "acme", "m-1")),
        (429, {}, {"Retry-After": "0"}, [2, 59], ("exhausted", "acme", "m-1")),
        (200, {"error": {"code": 429, "message": GROQ_MINUTE}}, {}, [7.5, 53.5], ("wait", 61)),
    ],
    ids=["google minute", "google day", "groq minute", "groq day", "openrouter day",
         "header", "long", "unexplained", "zero", "in a 200"],
)  # fmt: skip
async def test_only_a_daily_limit_or_an_unexplained_one_ends_the_day(
    status, body, headers, waits, end
):
    ledger = Ledger()
    llm, sleeps = client(lambda req: httpx.Response(status, json=body, headers=headers), ledger)
    with pytest.raises(QuotaExhausted):
        await llm.complete(request())
    assert sleeps == waits
    assert ledger.events[-1] == end
    assert [e[0] for e in ledger.events].count("record") == len(waits) + 1


UPSTREAM_DOWN = {"error": {"code": 502, "message": "Provider returned error"}}
OUTAGE_REPLIES = {
    "500": (500, {"error": {"message": "internal"}}),
    "502": (502, {}),
    "503": (503, {"error": {"message": "overloaded", "failed_generation": ""}}),
    "504": (504, {}),
    "no choices": (200, {"usage": {"prompt_tokens": 50, "completion_tokens": 0}}),
    "error in a 200": (200, UPSTREAM_DOWN),
    "error in the choice": (200, {"choices": [UPSTREAM_DOWN]}),
    "finish error": (200, finished("error", {"content": "partial"}, written=3)),
}


@pytest.mark.parametrize("name", OUTAGE_REPLIES)
async def test_an_outage_is_waited_out_then_nobody_answered(tmp_path, name):
    status, body = OUTAGE_REPLIES[name]
    kept, ledger = [], Ledger()
    reply = [httpx.Response(status, json=body)] * 4
    queue = iter([*reply, *reply[:3], httpx.Response(200, json=OK_BODY)])
    llm, sleeps = client(lambda req: next(queue), ledger, keep=lambda s, raw: kept.append(raw))
    recorder = RecordReplayLLM(llm, tmp_path)
    with pytest.raises(ProviderFaultError):
        await recorder.complete(request())
    assert sleeps == [5, 20, 60]
    assert [e[0] for e in ledger.events].count("record") == len(kept) == 4
    assert list(tmp_path.rglob("*.json")) == []
    assert (await recorder.complete(request())).usage.input_tokens == 11
    assert (llm.stats.failed, llm.stats.answered) == (1, 1)


async def test_a_retry_asks_the_quota_again():
    ledger = Ledger()
    refusals = iter([True, False])
    ledger.allow = lambda *args: next(refusals)
    llm, _ = client(lambda req: httpx.Response(503), ledger)
    with pytest.raises(QuotaExhausted):
        await llm.complete(request())
    assert llm.stats.requests_sent == 1


SIGNATURE = "Function call is missing a thought_signature in functionCall parts."


@pytest.mark.parametrize(
    ("wire", "status", "body"),
    [
        ("openai", 400, [{"error": {"code": 400, "message": SIGNATURE}}]),
        ("openai", 200, finished("function_call_filter: MISSING_THOUGHT_SIGNATURE", {})),
        ("gemini-native", 400, {"error": {"code": 400, "message": SIGNATURE}}),
        ("gemini-native", 200, {"candidates": [{"finishReason": "MISSING_THOUGHT_SIGNATURE"}]}),
    ],
)
async def test_a_lost_thought_signature_is_our_fault_on_both_routes(wire, status, body):
    llm, sleeps = client(lambda req: httpx.Response(status, json=body), wire=wire_for(wire))
    with pytest.raises(ProviderFaultError, match="thought signature"):
        await llm.complete(request())
    assert (sleeps, llm.stats.requests_sent) == ([], 1), "asking again would lose it again"


async def test_the_body_of_an_unusable_answer_is_kept_without_the_key():
    kept = []
    reply = httpx.Response(400, json={"error": {"message": f"bad key {SECRET}"}})
    llm, _ = client(lambda req: reply, keep=lambda status, raw: kept.append((status, raw)))
    with pytest.raises(ProviderHTTPError):
        await llm.complete(request())
    [(status, raw)] = kept
    assert (status, b"bad key [key]" in raw, SECRET.encode() in raw) == (400, True, False)


MADE_UP = "made.Up-key_0123456789/abc+DEF"


def forms_of_the_key() -> dict[str, bytes]:
    raw = MADE_UP.encode()
    escaped = "".join(f"\\u{ord(c):04x}" for c in MADE_UP)
    forms = {
        "plain": raw,
        "escaped": escaped.encode(),
        "escaped twice": escaped.replace("\\u", "\\\\u").encode(),
        "capitals": escaped.upper().replace("U", "u").encode(),
        "one escape": MADE_UP.replace("+", "\\u002B").replace("/", "\\/").encode(),
    }
    for ahead in ("", "a", "ab", "key="):
        for behind in ("", ":x"):
            text = (ahead + MADE_UP + behind).encode()
            forms[f"base64 {ahead!r} {behind!r}"] = b64encode(text)
            forms[f"base64 for links {ahead!r} {behind!r}"] = urlsafe_b64encode(text)
    return forms


@pytest.mark.parametrize("form", forms_of_the_key())
@pytest.mark.parametrize("ahead", [10, MAX_ERROR_BYTES - 7], ids=["early", "at the cut"])
async def test_no_form_of_the_sent_key_is_kept(form, ahead):
    """No 6 characters in a row of the key's form are left, wherever the body is cut."""
    secret, kept = forms_of_the_key()[form], []
    body = b" " * ahead + secret + b" " * 20_000
    llm, _ = client(
        lambda req: httpx.Response(400, content=body),
        key=MADE_UP,
        keep=lambda status, raw: kept.append(raw),
    )
    with pytest.raises(ProviderHTTPError):
        await llm.complete(request())
    [raw] = kept
    assert b"[key]" in raw
    pieces = {secret[i : i + 6] for i in range(len(secret) - 5)}
    assert [p for p in pieces if p in raw] == []


async def test_a_short_key_does_not_change_an_answer():
    body = {"choices": [{"message": {"content": "an x in the text"}}]}
    llm, _ = client(lambda req: httpx.Response(200, json=body), key="x")
    assert (await llm.complete(request())).content == "an x in the text"


def test_thinking_left_out_of_the_completion_count_is_still_output():
    usage = {"prompt_tokens": 50, "completion_tokens": 5, "total_tokens": 200}
    body = {"choices": [{"message": {"content": "x"}}], "usage": usage}
    assert parse_response(body, "p").usage == Usage(50, 150)


@pytest.mark.parametrize("name", BLOCKED)
async def test_a_blocked_prompt_is_counted_and_is_no_answer(tmp_path, name):
    status, body = BLOCKED[name]
    ledger = Ledger()
    llm, _ = client(lambda req: httpx.Response(status, json=body), ledger)
    with pytest.raises(PromptBlockedError, match="blocked the prompt by its content filter"):
        await RecordReplayLLM(llm, tmp_path).complete(request())
    assert (llm.stats.prompt_blocked, llm.stats.answered) == (1, 0)
    assert [e[0] for e in ledger.events].count("record") == 1
    assert list(tmp_path.rglob("*.json")) == [], "asked again on the next run"


@pytest.mark.parametrize("name", NOT_BLOCKED)
async def test_what_the_model_declined_or_began_is_its_answer(name):
    status, body = NOT_BLOCKED[name]
    llm, _ = client(lambda req: httpx.Response(status, json=body))
    await llm.complete(request())
    assert (llm.stats.prompt_blocked, llm.stats.answered) == (0, 1)


async def test_a_403_about_the_account_still_stops():
    llm, _ = client(lambda req: httpx.Response(403, json=openrouter_403()))
    with pytest.raises(ProviderHTTPError) as info:
        await llm.complete(request())
    assert not isinstance(info.value, PromptBlockedError)


@pytest.mark.parametrize("reason", ["MALFORMED_FUNCTION_CALL", "MALFORMED_RESPONSE", "SAFETY"])
def test_gemini_ending_without_output_is_an_answer(reason):
    wire = wire_for("gemini-native")
    answer = wire.parse({"candidates": [{"finishReason": reason}]}, "gemini").response
    assert (answer.content, answer.tool_calls, answer.finish_reason) == (None, (), reason.lower())


@pytest.mark.parametrize("reason", ["MISSING_THOUGHT_SIGNATURE", "PUP_LIMITED_DISABLED"])
def test_gemini_ending_for_the_request_or_the_account_is_not_an_answer(reason):
    with pytest.raises(ProviderHTTPError):
        wire_for("gemini-native").parse({"candidates": [{"finishReason": reason}]}, "gemini")


@pytest.mark.parametrize(
    ("arguments", "read"),
    [
        ('{"a": "\\ud800x"}', {"a": "\ufffdx"}),
        ('{"a": NaN}', {}),
        ('{"a": 1e400}', {}),
        ('{"a": ' + "[" * 5000 + "]" * 5000 + "}", {}),
        ('{"a": ' + "9" * 5000 + "}", {}),
        ('{"a": "ok"}', {"a": "ok"}),
    ],
    ids=["surrogate", "nan", "infinite", "deep", "long number", "plain"],
)
async def test_arguments_no_one_else_could_read_are_settled_in_the_client(
    tmp_path, arguments, read
):
    call = {"id": "c", "type": "function", "function": {"name": "f", "arguments": arguments}}
    body = {"choices": [{"message": {"content": "\ud800", "tool_calls": [call]}}]}
    llm, _ = client(lambda req: httpx.Response(200, content=json.dumps(body)))
    cache = RecordReplayLLM(llm, tmp_path, None, partial(sent_bytes, llm._provider))
    answer = await cache.complete(request())
    assert (answer.content, answer.tool_calls[0].arguments) == ("\ufffd", read)


@pytest.mark.parametrize("message", OTHER_ERRORS)
async def test_any_other_error_is_not_taken_for_a_refused_schema(message):
    llm, _ = client(refusing(message))
    with pytest.raises(ProviderHTTPError) as info:
        await SchemaFallbackLLM(llm, llm.stats).complete(request(json_schema={"enum": ["a"]}))
    assert not isinstance(info.value, SchemaRefusedError)
    assert llm.stats.requests_sent == 1
    assert str(info.value) == "provider acme answered HTTP 400"


async def test_a_schema_error_without_a_schema_is_not_a_refusal():
    reply = httpx.Response(400, json={"error": {"message": "schema of tool x is not supported"}})
    llm, _ = client(lambda req: reply)
    with pytest.raises(ProviderHTTPError) as info:
        await llm.complete(request())
    assert not isinstance(info.value, SchemaRefusedError)


@pytest.mark.parametrize(
    ("replies", "counted"),
    [
        ([429, 429, 200], [Usage(), Usage(), Usage(11, 4)]),
        ([429, 429, 429], [Usage()] * 3),
        ([500] * 4, [Usage()] * 4),
        ([400], [Usage()]),
        (["not json"] * 4, [Usage()] * 4),
        ([httpx.ReadTimeout("x")], [Usage()]),
        ([httpx.ConnectError("x")], []),
    ],
    ids=[
        "retried",
        "given up",
        "outage",
        "refused",
        "unreadable",
        "no answer in time",
        "never sent",
    ],
)
async def test_every_request_the_provider_saw_is_counted(replies, counted):
    queue = iter(replies)

    def handler(req):
        reply = next(queue)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, str):
            return httpx.Response(200, text=reply)
        return httpx.Response(reply, json=OK_BODY)

    ledger = Ledger()
    llm, _ = client(handler, ledger)
    try:
        await llm.complete(request())
    except LLMError:
        assert replies[-1] != 200
    records = [event[3] for event in ledger.events if event[0] == "record"]
    assert [r.input_tokens for r in records] == [c.input_tokens for c in counted]
    assert len(records) == len(counted)
