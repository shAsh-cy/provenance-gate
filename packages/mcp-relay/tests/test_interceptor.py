"""Interceptor chain composition and result wire shape."""

from collections.abc import Sequence

from mcp_relay.interceptor import CallNext, PassthroughInterceptor, build_chain
from mcp_relay.types import ToolCall, ToolDef, ToolResult


class Tagger(PassthroughInterceptor):
    def __init__(self, tag: str, log: list[str]) -> None:
        self.tag = tag
        self.log = log

    async def on_call(self, call: ToolCall, call_next: CallNext) -> ToolResult:
        self.log.append(f"in:{self.tag}")
        result = await call_next(call)
        self.log.append(f"out:{self.tag}")
        return result.with_meta({self.tag: True})


class Blocker(PassthroughInterceptor):
    async def on_call(self, call: ToolCall, call_next: CallNext) -> ToolResult:
        return ToolResult.error("PG_DENIED_POLICY", "blocked")

    def on_list_tools(self, server_id: str, tools: Sequence[ToolDef]) -> list[ToolDef]:
        return [t for t in tools if t.name != "hidden"]


CALL = ToolCall(server_id="s", tool="t", arguments={"x": 1}, context_id="c", request_id="r")


async def terminal(call: ToolCall) -> ToolResult:
    return ToolResult(content=[{"type": "text", "text": str(call.arguments["x"])}])


async def test_chain_runs_in_order() -> None:
    log: list[str] = []
    chain = build_chain([Tagger("a", log), Tagger("b", log)], terminal)
    result = await chain(CALL)
    assert log == ["in:a", "in:b", "out:b", "out:a"]
    assert result.meta == {"a": True, "b": True}


async def test_interceptor_can_answer_itself() -> None:
    chain = build_chain([Blocker()], terminal)
    result = await chain(CALL)
    assert result.is_error
    assert result.content[0]["text"] == "PG_DENIED_POLICY: blocked"


def test_list_tools_and_wire_shapes() -> None:
    tools = [
        ToolDef("a", "d", {"type": "object"}),
        ToolDef("hidden", "d", {}, {"type": "object"}, {"readOnlyHint": True}),
    ]
    assert [t.name for t in Blocker().on_list_tools("s", tools)] == ["a"]
    assert PassthroughInterceptor().on_list_tools("s", tools) == tools
    assert tools[1].to_wire()["annotations"] == {"readOnlyHint": True}
    assert "outputSchema" not in tools[0].to_wire()
    r = ToolResult(
        content=[{"type": "text", "text": "x"}], structured_content={"a": 1}, meta={"m": 1}
    )
    assert ToolResult.from_wire(r.to_wire()) == r
    assert ToolResult.from_wire({"content": "bad", "isError": "yes"}) == ToolResult(content=[])
    assert CALL.with_arguments({"x": 2}).arguments == {"x": 2}
