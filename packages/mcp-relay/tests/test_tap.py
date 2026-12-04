"""Tap writes deterministic JSON Lines; replay serves them back and misses are typed."""

import io
import json

import pytest
from mcp_relay import tap
from mcp_relay.errors import ReplayMissError, UpstreamError
from mcp_relay.registry import UpstreamRegistry
from mcp_relay.server import RelayServer
from mcp_relay.tap import FileLineSink, ReplayUpstream, TapInterceptor, call_key, canonical


class ListSink:
    def __init__(self):
        self.lines = []

    def write_line(self, line):
        self.lines.append(line)


async def record(fake, text, sink):
    up = fake("mail", read=text("inbox", {"m": 1}), boom=UpstreamError("mail", "X"))
    server = RelayServer(UpstreamRegistry([up]), [TapInterceptor(sink)])
    async with server.running():
        await server.list_tools()
        await server.call("read", {"b": 2, "a": 1}, {"trace": "x"}, "ctx-a")
        await server.call("boom", {}, {}, "ctx-a")


async def test_tap_lines_are_sorted_and_deterministic(fake, text):
    earlier, later = ListSink(), ListSink()
    await record(fake, text, earlier)
    await record(fake, text, later)
    assert earlier.lines == later.lines
    assert len(earlier.lines) == 3
    for line in earlier.lines:
        assert line == canonical(json.loads(line))
    listed, called, failed = (json.loads(line) for line in earlier.lines)
    assert listed["kind"] == "list_tools"
    assert [t["name"] for t in listed["tools"]] == ["read", "boom"]
    assert called == {
        "kind": "call",
        "server_id": "mail",
        "tool": "read",
        "arguments": {"a": 1, "b": 2},
        "result": {
            "content": [{"type": "text", "text": "inbox"}],
            "isError": False,
            "_meta": {"m": 1},
        },
    }
    assert failed["error"] == "UpstreamError"
    assert "ctx-a" not in "".join(earlier.lines)
    assert "trace" not in "".join(earlier.lines)


async def test_replay_serves_recorded_results(fake, text, tmp_path):
    path = tmp_path / "tap.jsonl"
    with path.open("w", encoding="utf-8") as handle:
        await record(fake, text, FileLineSink(handle))
        handle.write("\n")
        handle.write(
            canonical(
                {
                    "kind": "call",
                    "server_id": "other",
                    "tool": "read",
                    "arguments": {},
                    "result": {"content": []},
                }
            )
            + "\n"
        )
    replay = ReplayUpstream("mail", path)
    assert [t.name for t in await replay.list_tools()] == ["read", "boom"]
    result = await replay.call_tool("read", {"a": 1, "b": 2}, {})
    assert result.content == [{"type": "text", "text": "inbox"}]
    assert result.meta == {"m": 1}
    with pytest.raises(ReplayMissError):
        await replay.call_tool("read", {"a": 2}, {})
    with pytest.raises(ReplayMissError):
        await replay.call_tool("boom", {}, {})
    assert replay.identity().kind == "memory"
    await replay.aclose()


async def test_replay_without_list_derives_tools(tmp_path):
    path = tmp_path / "tap.jsonl"
    path.write_text(
        canonical(
            {
                "kind": "call",
                "server_id": "s",
                "tool": "b",
                "arguments": [],
                "result": {"content": []},
            }
        )
        + "\n"
    )
    replay = ReplayUpstream("s", path)
    assert [t.name for t in await replay.list_tools()] == ["b"]
    assert (await replay.call_tool("b", {}, {})).content == []


async def test_replay_through_relay(tmp_path):
    path = tmp_path / "tap.jsonl"
    path.write_text(
        canonical(
            {
                "kind": "call",
                "server_id": "s",
                "tool": "t",
                "arguments": {"q": "x"},
                "result": {"content": [{"type": "text", "text": "r"}]},
            }
        )
        + "\n"
    )
    server = RelayServer(UpstreamRegistry([ReplayUpstream("s", path)]), [])
    async with server.running():
        assert (await server.call("t", {"q": "x"}, {}, "c")).content[0]["text"] == "r"
        miss = await server.call("t", {"q": "y"}, {}, "c")
    assert miss.is_error
    assert miss.content[0]["text"].startswith("RELAY_REPLAY_MISS")


def test_oversized_recording_is_refused(tmp_path, monkeypatch):
    path = tmp_path / "big.jsonl"
    path.write_text("x" * 20)
    monkeypatch.setattr(tap, "MAX_REPLAY_BYTES", 10)
    with pytest.raises(ReplayMissError):
        ReplayUpstream("s", path)


def test_call_key_is_order_independent():
    assert call_key("t", {"a": 1, "b": 2}) == call_key("t", {"b": 2, "a": 1})
    assert call_key("t", {"x": "é"}) == '["t",{"x":"é"}]'


def test_file_sink_flushes():
    stream = io.StringIO()
    FileLineSink(stream).write_line("a")
    assert stream.getvalue() == "a\n"
