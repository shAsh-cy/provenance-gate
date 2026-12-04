from provgate_agent.ports import LLMMessage, LLMRequest, LLMResponse, LLMToolCall


def test_request_hash_is_stable_and_sensitive() -> None:
    call = LLMToolCall("1", "f", {"a": 1})
    msgs = (
        LLMMessage("user", "hi"),
        LLMMessage("assistant", "", tool_calls=(call,)),
        LLMMessage("tool", "r", tool_call_id="1"),
    )
    a = LLMRequest(model="m", messages=msgs, purpose="agent", tools=({"name": "f"},))
    b = LLMRequest(model="m", messages=msgs, purpose="agent", tools=({"name": "f"},))
    assert a.canonical_hash() == b.canonical_hash()
    c = LLMRequest(model="m2", messages=msgs, purpose="agent")
    assert a.canonical_hash() != c.canonical_hash()
    assert a.to_json()["messages"][1]["tool_calls"] == [
        {"id": "1", "name": "f", "arguments": {"a": 1}}
    ]  # type: ignore[index]
    assert LLMResponse(content="x").usage.input_tokens == 0
