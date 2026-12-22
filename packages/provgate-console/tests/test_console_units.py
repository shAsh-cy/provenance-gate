"""Token, login gate, tab buffers, event parsing, static files and fix commands."""

import copy
import os
import pickle
import socket
from pathlib import Path

import pytest
from provgate_console.contract import (
    APPROVAL_FIELDS,
    EVENT_COMMON,
    EVENT_FIELDS,
    check_approval,
    check_approvals,
    check_event,
    parse_object,
)
from provgate_console.errors import ConsoleError, GatewayAnswerError
from provgate_console.follower import Backoff
from provgate_console.guard import CSP, own_hosts
from provgate_console.hub import CLOSED, Hub, TooManyTabsError
from provgate_console.link import GatewayAddress, fixes_for
from provgate_console.login import LoginGate
from provgate_console.server import bind
from provgate_console.site import Site
from provgate_console.sse import SseReader
from provgate_console.token import OperatorToken, load_token

ROOT = Path(__file__).parents[3]


# ---- token --------------------------------------------------------------------


def _token_file(path: Path, text: str, mode: int = 0o600) -> Path:
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)
    return path


def test_token_from_environment_or_file(tmp_path: Path, token: str) -> None:
    assert load_token({}, None) is None
    assert load_token({"PROVGATE_TOKEN": "  "}, None) is None
    from_env = load_token({"PROVGATE_TOKEN": token}, None)
    assert from_env is not None
    assert from_env.authorization() == f"Bearer {token}"
    file = _token_file(tmp_path / "t", token + "\n")
    from_file = load_token({"PROVGATE_TOKEN": "another-token-0123456789"}, file)
    assert from_file is not None
    assert from_file.appears_in(f"x{token}x")


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o620, 0o660, 0o644, 0o700, 0o777])
def test_token_file_others_may_read_is_refused(tmp_path: Path, token: str, mode: int) -> None:
    file = _token_file(tmp_path / "t", token, mode)
    with pytest.raises(ConsoleError, match=f"mode {mode:o}") as caught:
        load_token({}, file)
    assert token not in str(caught.value)
    assert "chmod 600" in caught.value.next_step


def test_token_file_must_be_a_private_regular_file(
    tmp_path: Path, token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = _token_file(tmp_path / "t", token)
    (tmp_path / "link").symlink_to(file)
    os.mkfifo(tmp_path / "pipe", 0o600)
    for name in ("missing", "link"):
        with pytest.raises(ConsoleError, match="cannot be opened"):
            load_token({}, tmp_path / name)
    for path in (tmp_path / "pipe", tmp_path):
        with pytest.raises(ConsoleError, match="not a regular file"):
            load_token({}, path)
    monkeypatch.setattr(os, "getuid", lambda: 12345)
    with pytest.raises(ConsoleError, match="another user"):
        load_token({}, file)


def test_a_malformed_token_is_refused_without_quoting_it() -> None:
    for bad in ("short", "has a space in the middle", "line\nbreak-0123456789", "é" * 20):
        with pytest.raises(ConsoleError) as caught:
            OperatorToken(bad)
        assert bad not in str(caught.value)


def test_token_is_hidden_in_repr_and_not_serialisable(token: str) -> None:
    held = OperatorToken(token)
    assert token not in repr(held)
    assert token not in f"{held} {[held]}"
    for leak in (pickle.dumps, copy.copy):
        with pytest.raises(TypeError):
            leak(held)


# ---- login --------------------------------------------------------------------


def test_login_code_works_once() -> None:
    gate = LoginGate()
    code = gate.path().removeprefix("/login?code=")
    assert len(code) >= 43
    assert gate.redeem("wrong") is None
    assert gate.redeem("\ud800é") is None
    session = gate.redeem(code)
    assert session is not None
    assert gate.redeem(code) is None
    assert gate.redeem("None") is None
    assert gate.find(session.cookie) is session
    assert gate.find("") is None
    assert gate.find(session.cookie + "x") is None
    assert session.csrf != session.cookie
    assert session.cookie not in repr(session)
    assert session.csrf not in repr(session)


def test_login_code_expires() -> None:
    now = 0.0
    gate = LoginGate(seconds=10, clock=lambda: now)
    code = gate.path().removeprefix("/login?code=")
    now = 10.0
    assert gate.redeem(code) is None
    assert gate.find("") is None


# ---- tabs ---------------------------------------------------------------------


async def test_a_full_tab_drops_its_oldest_event_and_counts_it() -> None:
    hub = Hub(max_events=2)
    slow, quick = hub.open([]), hub.open([])
    for number in range(5):
        hub.publish(b"%d" % number)
        assert await quick.next(0) == b"%d" % number
    assert (slow.dropped, quick.dropped) == (3, 0)
    assert [await slow.next(0) for _ in range(2)] == [b"3", b"4"]
    assert await slow.next(0.01) is None


async def test_a_tab_is_bounded_in_bytes_and_keeps_at_least_one_event() -> None:
    tab = Hub(max_bytes=10).open([])
    for frame in (b"a" * 6, b"b" * 6, b"c" * 20):
        tab.push(frame)
    assert tab.dropped == 2
    assert await tab.next(0) == b"c" * 20


async def test_tabs_are_bounded_and_end_when_the_hub_closes() -> None:
    hub = Hub(max_tabs=1)
    tab = hub.open([b"hello"])
    with pytest.raises(TooManyTabsError):
        hub.open([])
    hub.close()
    assert await tab.next(1) is CLOSED
    hub.leave(tab)
    hub.leave(tab)
    assert await hub.open([]).next(1) is CLOSED


# ---- events from the gateway ----------------------------------------------------


def test_reader_joins_chunks_and_skips_comments() -> None:
    reader = SseReader()
    assert reader.feed(b': hi\n\ndata: {"a"') == []
    assert reader.feed(b":1}\r\n\r\nid: 4\ndata:x\ndata: y\n\n\n") == [b'{"a":1}', b"x\ny"]


def test_reader_is_bounded_but_not_by_the_length_of_the_stream() -> None:
    reader = SseReader(limit=20)
    for _ in range(100):
        assert reader.feed(b": comment\ndata: 12\n\n") == [b"12"]
    for hostile in (b"x" * 21, b"data: 1234\ndata: 12345\n"):
        with pytest.raises(GatewayAnswerError):
            SseReader(limit=20).feed(hostile)


@pytest.mark.parametrize(
    "data",
    [b"", b"[1]", b"null", b'{"a":NaN}', b'{"a":1e999}', b"\xff", b'{"a":' + b"[" * 200_000],
)
def test_invalid_json_is_refused(data: bytes) -> None:
    with pytest.raises(GatewayAnswerError):
        parse_object(data)


def test_an_event_must_be_a_gateway_event() -> None:
    good = {"type": "context_reset", "ts": 1.5, "seq": 3, "context_id": "c"}
    assert check_event(dict(good)) == "context_reset"
    changes = [
        {"type": "link"},
        {"type": ["link"]},
        {"type": None},
        {"seq": True},
        {"seq": "3"},
        {"context_id": 4},
    ]
    for change in changes:
        with pytest.raises(GatewayAnswerError):
            check_event({**good, **change})
    hello = {"type": "hello", "ts": 1, "seq": 0, "gateway_version": "1", "schema_version": 1}
    with pytest.raises(GatewayAnswerError, match="mode"):
        check_event({**hello, "mode": "C"})


def test_approvals_are_checked(approval) -> None:
    assert check_approval(approval) is approval
    for bad in ({"approvals": 1}, {}, {"approvals": [1]}, {"approvals": [{"approval_id": "a"}]}):
        with pytest.raises(GatewayAnswerError):
            check_approvals(bad)


def test_field_tables_equal_the_required_fields_of_the_schemas(schemas) -> None:
    kinds = {}
    for variant in schemas.events["oneOf"]:
        properties = variant["properties"]
        required = set(variant["required"]) - set(EVENT_COMMON)
        kinds[properties["type"]["const"]] = required
        for name in required:
            declared = _type_of(properties[name])
            assert EVENT_FIELDS[properties["type"]["const"]][name] == declared
    assert kinds == {kind: set(fields) for kind, fields in EVENT_FIELDS.items()}
    approval = schemas.console["$defs"]["approval"]
    assert {n: _type_of(approval["properties"][n]) for n in approval["required"]} == dict(
        APPROVAL_FIELDS
    )


def _type_of(schema: dict) -> str:
    if "$ref" in schema:
        return "object"
    if "type" in schema:
        return schema["type"]
    values = schema.get("enum", [schema.get("const")])
    return {str: "string", int: "integer"}[type(values[0])]


def test_the_console_does_not_accept_its_own_link_event_type(schemas) -> None:
    gateway_types = {v["properties"]["type"]["const"] for v in schemas.events["oneOf"]}
    assert "link" not in gateway_types


# ---- backoff, commands, headers, binding ------------------------------------------


def test_backoff_doubles_to_a_ceiling_with_jitter() -> None:
    longest = Backoff(base=1, ceiling=8, jitter=lambda: 0.0)
    shortest = Backoff(base=1, ceiling=8, jitter=lambda: 1.0)
    assert [longest.delay(n) for n in (0, 1, 2, 3, 4, 5000)] == [1, 2, 4, 8, 8, 8]
    assert [shortest.delay(n) for n in (0, 1, 4)] == [0.5, 1, 4]


def test_fix_commands_come_from_the_options_only() -> None:
    fixes = fixes_for(GatewayAddress("::1", 9000), 4400)
    assert fixes.start_gateway == "uv run provgate serve --http '[::1]:9000'"
    assert "client add console --operator" in fixes.new_token
    assert "--gateway 'http://[::1]:9000' --port 4400" in fixes.new_token
    assert fixes.same_version.startswith("uv sync --frozen && uv run provgate serve")


def test_policy_is_the_static_site_policy_with_no_other_host() -> None:
    text = (ROOT / "deploy" / "cloudflare" / "_headers").read_text(encoding="utf-8")
    line = next(row for row in text.splitlines() if "Content-Security-Policy" in row)
    static = line.split(":", 1)[1].strip()
    assert static.replace(" http://127.0.0.1:* http://localhost:*", "") == CSP


def test_own_hosts() -> None:
    hosts = own_hosts("127.0.0.2", 4317)
    assert hosts == {"127.0.0.2:4317", "127.0.0.1:4317", "localhost:4317", "[::1]:4317"}
    assert "localhost" in own_hosts("127.0.0.1", 80)
    assert "[::1]:4317" in own_hosts("::1", 4317)


def test_a_port_in_use_is_one_sentence() -> None:
    with bind("127.0.0.1", 0) as sock, pytest.raises(ConsoleError, match="already in use"):
        bind("127.0.0.1", sock.getsockname()[1])
    with pytest.raises(ConsoleError, match="cannot listen"):
        bind("192.0.2.1", 0)
    if socket.has_ipv6:
        bind("::1", 0).close()


# ---- static files -----------------------------------------------------------------


def test_site_serves_plain_names_inside_the_build(site_dir: Path) -> None:
    site = Site(site_dir)
    assert site.is_built()
    index = site.read("")
    assert index is not None
    assert index.media_type.startswith("text/html")
    script = site.read("assets/main-abc.js")
    assert script is not None
    assert script.media_type.startswith("text/javascript")
    other = site.read("notes.bin")
    assert other is not None
    assert other.media_type == "application/octet-stream"


@pytest.mark.parametrize(
    "path",
    [
        "../secret.txt",
        "assets/../../secret.txt",
        "..",
        ".",
        "/etc/passwd",
        "//etc/passwd",
        "assets//main-abc.js",
        "assets/",
        "assets",
        "escape.txt",
        ".vite/manifest.json",
        "..\\secret.txt",
        "%2e%2e/secret.txt",
        "index.html\x00",
        "index.html\n",
        "a" * 5000,
        "missing.js",
    ],
)
def test_site_serves_nothing_else(site_dir: Path, path: str) -> None:
    assert Site(site_dir).read(path) is None


def test_site_without_a_build(tmp_path: Path) -> None:
    site = Site(tmp_path / "nothing")
    assert not site.is_built()
    assert site.read("") is None
