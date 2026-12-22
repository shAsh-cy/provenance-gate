"""Token, login gate, tab buffers, event parsing, static files and fix commands."""

import copy
import errno
import json
import os
import pickle
import re
import socket
from importlib import resources
from pathlib import Path
from unittest import mock

import pytest
from hypothesis import given
from hypothesis import strategies as st
from jsonschema import Draft202012Validator
from provgate_console import server
from provgate_console.app import Listen
from provgate_console.contract import (
    check_approval,
    check_approvals,
    check_event,
    parse_object,
)
from provgate_console.errors import ConsoleError, GatewayAnswerError
from provgate_console.follower import Backoff
from provgate_console.guard import CSP
from provgate_console.hub import CLOSED, Hub, TooManyTabsError
from provgate_console.link import GatewayAddress, Launch, fixes_for
from provgate_console.login import MAX_SESSIONS, LoginGate, Session
from provgate_console.server import bind
from provgate_console.shapes import Shapes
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
    for bad in ("short", "x" * 15, "has a space in the middle", "line\nbreak-0123456789", "é" * 20):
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


def _code(gate: LoginGate) -> str:
    return gate.new_path().removeprefix("/login?code=")


def _log_in(gate: LoginGate) -> Session:
    login = gate.redeem(_code(gate))
    assert login is not None
    return login.session


def test_login_code_works_once() -> None:
    gate = LoginGate()
    assert gate.redeem("") is None
    code = _code(gate)
    assert len(code) >= 43
    assert gate.redeem("wrong") is None
    assert gate.redeem("\ud800é") is None
    login = gate.redeem(code)
    assert login is not None
    assert gate.redeem(code) is None
    assert gate.redeem("None") is None
    parts = {login.session.csrf, login.session.cookie, login.session.page_key}
    assert len(parts | {code}) == 4
    assert min(len(part) for part in parts) >= 43
    assert not [part for part in parts if part in repr(login)]


def test_a_session_needs_its_cookie_and_its_own_page_key() -> None:
    gate = LoginGate()
    one, two = _log_in(gate), _log_in(gate)
    for session in (one, two):
        assert gate.find([session.cookie], session.page_key) is session
        assert gate.find(["junk", session.cookie, "junk"], session.page_key) is session
    for cookies, page_key in (
        ([one.cookie], two.page_key),
        ([two.cookie], one.page_key),
        ([one.cookie], ""),
        ([one.cookie], one.page_key[:-1]),
        ([one.cookie], one.cookie),
        ([one.cookie], "\ud800é"),
        ([], one.page_key),
        ([""], one.page_key),
        ([one.cookie + "x"], one.page_key),
    ):
        assert gate.find(cookies, page_key) is None


def test_a_new_link_ends_the_older_one_and_keeps_sessions() -> None:
    gate = LoginGate()
    session = _log_in(gate)
    older, newer = _code(gate), _code(gate)
    assert gate.redeem(older) is None
    assert gate.redeem(newer) is not None
    assert gate.find([session.cookie], session.page_key) is session


def test_one_login_too_many_ends_the_oldest_session() -> None:
    gate = LoginGate()
    sessions = [_log_in(gate) for _ in range(MAX_SESSIONS)]
    login = gate.redeem(_code(gate))
    assert login is not None
    assert login.ended is sessions[0]
    assert gate.find([sessions[0].cookie], sessions[0].page_key) is None
    assert not gate.knows([sessions[0].cookie])
    for session in (*sessions[1:], login.session):
        assert gate.find([session.cookie], session.page_key) is session


def test_login_code_expires() -> None:
    now = 0.0
    gate = LoginGate(seconds=10, clock=lambda: now)
    code = _code(gate)
    now = 10.0
    assert gate.redeem(code) is None
    assert gate.redeem(_code(gate)) is not None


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


EVENT = {
    "type": "decision",
    "ts": 1.5,
    "seq": 3,
    "decision_id": "d",
    "context_id": "c",
    "server": "s",
    "tool": "t",
    "allowed": False,
    "rule": "kernel:P-T",
}


def test_an_event_must_fit_the_whole_schema(approval) -> None:
    label = approval["path"][0]["label"]
    stages = [{"stage": "pin", "outcome": "passed", "rule": None, "us": 1.5}] * 7
    check_event({**EVENT, "control_label": label, "arg_labels": {"$.to": label}, "stages": stages})
    changes = [
        {"type": "link"},
        {"type": ["link"]},
        {"type": None},
        {"seq": True},
        {"seq": "3"},
        {"seq": 1.5},
        {"context_id": 4},
        {"unknown": 1},
        {"code": 7},
        {"content_args": "body"},
        {"control_label": {**label, "integrity": "root"}},
        {"control_label": {**label, "readers": ["a", "a"]}},
        {"control_label": {**label, "readers": "all"}},
        {"arg_labels": {"$.to": {}}},
        {"arg_labels": []},
        {"stages": stages[:6]},
        {"stages": [*stages, stages[0]]},
        {"stages": [*stages[:6], {"stage": "pin", "outcome": "maybe"}]},
    ]
    for change in changes:
        with pytest.raises(GatewayAnswerError):
            check_event({**EVENT, **change})


def test_a_very_large_integer_is_an_integer(approval) -> None:
    check_event({"type": "heartbeat", "ts": 1, "seq": 10**400})
    assert check_approvals({"approvals": [{**approval, "batched": 10**400}]}).dropped == 0
    with pytest.raises(GatewayAnswerError):
        parse_object(b'{"seq":' + b"9" * 5000 + b"}")


def test_approvals_outside_the_contract_are_left_out_and_counted(approval) -> None:
    assert check_approval(approval) is approval
    bad = [1, {"approval_id": "a"}, {**approval, "status": "maybe"}, {**approval, "path": [{}]}]
    for item in bad[1:]:
        with pytest.raises(GatewayAnswerError):
            check_approval(item)
    found = check_approvals({"approvals": [bad[0], approval, *bad[1:]]})
    assert found.to_json() == {"approvals": [approval], "dropped": 4}
    for answer in ({"approvals": 1}, {}):
        with pytest.raises(GatewayAnswerError):
            check_approvals(answer)


def test_the_console_carries_the_shared_schemas(schemas) -> None:
    source = resources.files("provgate_console").joinpath("shapes.json")
    copy_of = json.loads(source.read_text("utf-8"))
    assert copy_of["events"] == schemas.events
    for name, definition in copy_of["console"]["$defs"].items():
        assert definition == schemas.console["$defs"][name]


def test_a_keyword_the_checker_does_not_know_is_refused() -> None:
    nested = {"type": "object", "properties": {"a": {"items": {"pattern": "x"}}}}
    with pytest.raises(ValueError, match="pattern"):
        Shapes({"$defs": {}, "oneOf": [nested]})


_ODD = st.sampled_from(
    [
        None,
        True,
        False,
        0,
        1,
        1.0,
        1.5,
        10**400,
        -(10**400),
        1e300,
        "",
        "x",
        "B",
        [],
        ["a", "a"],
        {},
    ]
)


@given(st.data())
def test_the_checker_agrees_with_a_full_validator(data: st.DataObject) -> None:
    """Change events and an approval at random places and compare the two answers."""
    path = ROOT / "schemas"
    events = json.loads((path / "events.schema.json").read_text("utf-8"))
    console = json.loads((path / "console.schema.json").read_text("utf-8"))
    label = {"integrity": "untrusted", "confidentiality": "user", "readers": ["a"]}
    step = {"source": "$.to", "label": label, "reason": "r"}
    stage = {"stage": "pin", "outcome": "passed", "rule": None, "inputs": ["a"], "us": 2}
    hello = {"gateway_version": "1", "schema_version": 1, "mode": "B", "servers": ["m"]}
    approval = {
        **dict.fromkeys(("approval_id", "call_hash", "context_id", "server", "tool", "rule"), "x"),
        "arguments": {},
        "path": [step],
        "created_at": 1,
        "expires_at": 2.5,
        "status": "pending",
        "batched": 0,
    }
    value = data.draw(
        st.sampled_from(
            [
                {**EVENT, "control_label": label, "path": [step], "stages": [stage] * 7},
                {**EVENT, "arg_labels": {"a": label}, "content_args": ["b"]},
                {"type": "hello", "ts": 1, "seq": 0, **hello},
                approval,
            ]
        )
    )
    value = copy.deepcopy(value)
    for _ in range(data.draw(st.integers(0, 2))):
        _change_somewhere(data, value)
    ours, theirs = Shapes(events), Draft202012Validator(events)
    assert ours.fits_variant(value) == theirs.is_valid(value)
    of_approval = {"$defs": console["$defs"], "$ref": "#/$defs/approval"}
    copied = Shapes({"$defs": {k: console["$defs"][k] for k in APPROVAL_DEFS}, "oneOf": []})
    assert copied.fits_definition(value, "approval") == Draft202012Validator(of_approval).is_valid(
        value
    )


APPROVAL_DEFS = ("label", "flow_step", "approval")


def _change_somewhere(data: st.DataObject, value) -> None:
    while value:
        keys = sorted(value) if isinstance(value, dict) else range(len(value))
        key = data.draw(st.sampled_from(keys))
        if isinstance(value[key], dict | list) and value[key] and data.draw(st.booleans()):
            value = value[key]
            continue
        action = data.draw(st.sampled_from(["set", "remove", "add"]))
        if action == "remove":
            del value[key]
        elif action == "add" and isinstance(value, dict):
            value["extra"] = 1
        else:
            value[key] = data.draw(_ODD)
        return


def test_the_console_does_not_accept_its_own_link_event_type(schemas) -> None:
    gateway_types = {v["properties"]["type"]["const"] for v in schemas.events["oneOf"]}
    assert "link" not in gateway_types


# ---- backoff, commands, headers, binding ------------------------------------------


def test_backoff_doubles_to_a_ceiling_with_jitter() -> None:
    longest = Backoff(base=1, ceiling=8, jitter=lambda: 0.0)
    shortest = Backoff(base=1, ceiling=8, jitter=lambda: 1.0)
    assert [longest.delay(n) for n in (0, 1, 2, 3, 4, 5000)] == [1, 2, 4, 8, 8, 8]
    assert [shortest.delay(n) for n in (0, 1, 4)] == [0.5, 1, 4]


def test_fix_commands_repeat_the_start_and_name_what_is_unknown() -> None:
    gateway = GatewayAddress("::1", 9000)
    arguments = ("--gateway", gateway.url, "--port", "4400", "--web-dir", "/a b")
    fixes = fixes_for(gateway, Launch(arguments))
    provgate = "PROVGATE_CONFIG=GATEWAY_CONFIG uv run provgate"
    assert fixes.start_gateway == f"{provgate} serve --http '[::1]:9000'"
    assert fixes.same_version == f"uv sync --frozen && {fixes.start_gateway}"
    assert f"{provgate} client add console --operator" in fixes.new_token
    flags = "serve --gateway 'http://[::1]:9000' --port 4400 --web-dir '/a b')"
    assert fixes.new_token.endswith(flags)
    assert "GATEWAY_CONFIG" in str(fixes.fill_in)
    assert fixes.list_waiting == f"{provgate} approvals list --gateway '[::1]:9000'"
    known = fixes_for(gateway, Launch(arguments, config_in_environment=True))
    assert known.start_gateway == "uv run provgate serve --http '[::1]:9000'"
    assert "GATEWAY_CONFIG" not in known.new_token
    assert known.fill_in is None


def test_a_new_token_goes_to_the_token_file_when_there_is_one() -> None:
    fixes = fixes_for(GatewayAddress("127.0.0.1", 1), Launch(("--port", "2"), "/my dir/t"))
    assert """printf "%s\\n" "$T" >'/my dir/t'""" in fixes.new_token
    assert fixes.new_token.endswith("--token-file '/my dir/t')")
    assert "PROVGATE_TOKEN" not in fixes.new_token
    listing = "PROVGATE_CONFIG=GATEWAY_CONFIG uv run provgate approvals list --gateway 127.0.0.1:1"
    assert fixes.list_waiting == f"""PROVGATE_TOKEN="$(cat '/my dir/t')" {listing}"""


def test_policy_is_the_static_site_policy_with_no_other_host() -> None:
    text = (ROOT / "deploy" / "cloudflare" / "_headers").read_text(encoding="utf-8")
    line = next(row for row in text.splitlines() if "Content-Security-Policy" in row)
    static = line.split(":", 1)[1].strip()
    assert static.replace(" http://127.0.0.1:* http://localhost:*", "") == CSP


def test_every_start_has_a_new_name() -> None:
    names = {Listen.fresh(4317).name for _ in range(200)}
    assert len(names) == 200
    assert all(re.fullmatch(r"[a-z0-9]{20}\.localhost", name) for name in names)
    assert len(set("".join(names))) > 30  # more than 80 bits: 20 characters of 36
    listen = Listen("a.localhost", 4317)
    assert (listen.authority, listen.origin) == ("a.localhost:4317", "http://a.localhost:4317")
    assert Listen("a.localhost", 80).authority == "a.localhost"  # as a browser sends it


def _ipv6_listener(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
    sock.bind(("::1", port))
    sock.listen()
    return sock


def _close(sockets: list[socket.socket]) -> None:
    for sock in sockets:
        sock.close()


def test_a_port_in_use_is_one_sentence() -> None:
    held = bind(0)
    port = held[0].getsockname()[1]
    assert [sock.getsockname()[:2] for sock in held] == [("127.0.0.1", port), ("::1", port)]
    with pytest.raises(ConsoleError, match="already in use"):
        bind(port)
    _close(held)
    refused = mock.patch.object(server, "_listen", side_effect=PermissionError(errno.EACCES, "no"))
    with refused, pytest.raises(ConsoleError, match="cannot listen"):
        bind(80)


def test_a_port_held_on_the_other_loopback_address_is_not_used() -> None:
    """Browsers try ::1 before 127.0.0.1, so its holder would be sent the login link."""
    squatter = _ipv6_listener(0)
    port = squatter.getsockname()[1]
    with pytest.raises(ConsoleError, match="already in use"):
        bind(port)
    _close(bind(port, both=False))  # and 127.0.0.1 was let go of
    squatter.close()


def test_any_port_means_one_that_is_free_on_both_addresses() -> None:
    real, taken = server._listen, []

    def listen(family, host, port):
        if family == socket.AF_INET6 and len(taken) < 2:
            taken.append(port)
            raise OSError(errno.EADDRINUSE, "in use")
        return real(family, host, port)

    with mock.patch.object(server, "_listen", listen):
        _close(bind(0))
    assert len(taken) == 2


def test_a_system_without_ipv6_is_fine() -> None:
    real = server._listen

    def listen(family, host, port):
        if family == socket.AF_INET6:
            raise OSError(errno.EADDRNOTAVAIL, "no such address")
        return real(family, host, port)

    with mock.patch.object(server, "_listen", listen):
        sockets = bind(0)
    assert len(sockets) == 1
    _close(sockets)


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
        "escape.json",
        "notes.txt",
        ".env",
        "data/.hidden.json",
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


def test_a_directory_that_is_not_a_build_serves_nothing(site_dir: Path) -> None:
    (site_dir / "index.html").unlink()
    assert Site(site_dir).read("data/bench.json") is None


def test_site_without_a_build(tmp_path: Path) -> None:
    site = Site(tmp_path / "nothing")
    assert not site.is_built()
    assert site.read("") is None
