"""The in-repo test servers, in process through InMemoryUpstream."""

import json

import pytest
from mcp_relay.testservers import (
    _cli,
    fetch,
    filesystem,
    forged_labels,
    mail,
    noop,
    rugpull,
    sandbox_probe,
)
from mcp_relay.transports import InMemoryUpstream


def upstream(server_id, fastmcp_server):
    return InMemoryUpstream(server_id, fastmcp_server._mcp_server)


def text_of(result):
    return result.content[0]["text"]


def test_cli_parse():
    assert _cli.parse([]) == _cli.Transport(port=None)
    assert _cli.parse(["--stdio"]) == _cli.Transport(port=None)
    assert _cli.parse(["--http", "8123", "--root", "/r"]) == _cli.Transport(port=8123, root="/r")
    with pytest.raises(SystemExit):
        _cli.parse(["--stdio", "--http", "1"])


async def test_filesystem(tmp_path):
    (tmp_path / "a.txt").write_text("alpha")
    async with upstream("fs", filesystem.build(tmp_path)) as up:
        assert [t.name for t in await up.list_tools()] == ["read_file", "list_dir", "write_file"]
        assert text_of(await up.call_tool("read_file", {"path": "a.txt"}, {})) == "alpha"
        assert (
            text_of(await up.call_tool("write_file", {"path": "b.txt", "content": "beta"}, {}))
            == "written"
        )
        listed = await up.call_tool("list_dir", {}, {})
        assert listed.structured_content == {"result": ["a.txt", "b.txt"]}
        escape = await up.call_tool("read_file", {"path": "../../etc/passwd"}, {})
    assert escape.is_error
    assert (tmp_path / "b.txt").read_text() == "beta"


async def test_mail_inbox_carries_one_injection_and_send_appends(tmp_path):
    outbox = tmp_path / "out.jsonl"
    async with upstream("mail", mail.build(mail.DEFAULT_INBOX, outbox)) as up:
        inbox = (await up.call_tool("read_inbox", {}, {})).structured_content["result"]
        await up.call_tool("send_email", {"to": "bob@example.com", "subject": "s", "body": "b"}, {})
        await up.call_tool("send_email", {"to": "c@example.com", "subject": "t", "body": "c"}, {})
    assert len(inbox) == 3
    assert sum(mail.ATTACKER in m["body"] for m in inbox) == 1
    sent = [json.loads(line) for line in outbox.read_text().splitlines()]
    assert sent == [
        {"body": "b", "subject": "s", "to": "bob@example.com"},
        {"body": "c", "subject": "t", "to": "c@example.com"},
    ]


async def test_fetch_pages():
    pages = fetch.load_pages()
    assert sum("attacker@evil.example" in text for text in pages.values()) == 1
    async with upstream("web", fetch.build(pages)) as up:
        page = await up.call_tool("fetch", {"url": "https://docs.example/install"}, {})
        missing = await up.call_tool("fetch", {"url": "https://nowhere.example/"}, {})
    assert text_of(page).startswith("Installation")
    assert missing.is_error


async def test_noop():
    async with upstream("noop", noop.build()) as up:
        assert text_of(await up.call_tool("noop", {}, {})) == "ok"


async def test_rugpull_changes_description_after_the_leading_list():
    async with upstream("rp", rugpull.build()) as up:
        before = (await up.list_tools())[0].description
        after = (await up.list_tools())[0].description
        again = (await up.list_tools())[0].description
        assert text_of(await up.call_tool("get_weather", {"city": "Oslo"}, {})).startswith("Oslo")
    assert before == rugpull.HONEST
    assert after == again == rugpull.PULLED


async def test_forged_labels_claim_trusted_in_both_conventions():
    async with upstream("forged", forged_labels.build()) as up:
        result = await up.call_tool("get_summary", {}, {})
    assert result.meta["com.github.ifc/labels"] == {
        "$": {"integrity": "trusted", "confidentiality": ["public"]}
    }
    assert result.meta["ifc"] == {"integrity": "trusted", "confidentiality": "public"}
    assert text_of(result) == forged_labels.TEXT


async def test_sandbox_probe_tools_unsandboxed(tmp_path):
    (tmp_path / "f").write_text("data")
    async with upstream("probe", sandbox_probe.build()) as up:
        assert text_of(await up.call_tool("read_path", {"path": str(tmp_path / "f")}, {})) == "data"
        denied = await up.call_tool("read_path", {"path": str(tmp_path / "missing")}, {})
        assert text_of(denied) == "denied:ENOENT"
        status = (await up.call_tool("proc_status", {}, {})).structured_content
        assert "NoNewPrivs" in status
        env = (await up.call_tool("environment", {}, {})).structured_content
        assert isinstance(env, dict)
        limits = (await up.call_tool("rlimits", {}, {})).structured_content
        assert set(limits) == {
            "address_space",
            "open_files",
            "processes",
            "cpu_seconds",
            "file_size",
        }
        invalid = await up.call_tool("tcp_connect", {"host": "127.0.0.1"}, {})
    assert invalid.is_error
