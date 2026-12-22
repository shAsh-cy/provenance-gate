"""The console's session, request checks and approvals, from outside (ADR 0078)."""

import json
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from acceptance_kit import REPO, Gateway, Outcome, call, email, fake_token, free_port
from console_kit import (
    CSRF_HEADER,
    IPV4_LOOPBACK,
    IPV6_LOOPBACK,
    KEY_HEADER,
    Console,
    CountingProxy,
    Tab,
    check,
    error_of,
    has_ipv6_loopback,
    listening_addresses,
    page_key,
)
from provgate import wire

pytestmark = pytest.mark.e2e

ATTACKER = "attacker@evil.example"


@pytest.fixture(scope="module")
def console(
    gateway_b: Gateway, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[Console, Tab, str]]:
    """A console on the shared mode B gateway, a session on it, and its operator token."""
    token = gateway_b.token("console", operator=True)
    process = Console(tmp_path_factory.mktemp("console"), gateway_b.base, token)
    try:
        tab = process.await_ready().log_in()
        tab.await_link("connected")
        yield process, tab, token
    finally:
        process.stop()


async def _held(gateway: Gateway, name: str) -> tuple[str, Outcome]:
    """A refused call of client ``name`` that waits for an approval, and its token."""
    token = gateway.token(name)
    async with gateway.client(token) as client:
        await call(client, "read_note", {"name": "minutes"})
        held = await call(client, "send_email", email(ATTACKER, "everything", name))
    assert held.code == "PG_APPROVAL_REQUIRED"
    return token, held


async def _resend(gateway: Gateway, token: str, name: str, approval_id: str) -> Outcome:
    async with gateway.client(token) as client:
        meta = {wire.APPROVAL_ID: approval_id}
        return await call(client, "send_email", email(ATTACKER, "everything", name), meta)


def test_the_login_link_works_once(new_console: Callable[..., Console]) -> None:
    console = new_console()
    with console.anonymous() as thief:
        assert thief.get("/login?code=guess").status_code >= 400
        assert not thief.cookies

    def open_link(_: int) -> bool:
        with console.anonymous() as http:
            response = http.get(console.login_path)
            assert response.is_redirect or response.status_code >= 400
            return "set-cookie" in response.headers

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(open_link, range(8))).count(True) == 1
    assert not open_link(0)


def test_the_session_cookie_is_hidden_from_scripts_and_other_sites(
    new_console: Callable[..., Console],
) -> None:
    console = new_console()
    with console.anonymous() as http:
        response = http.get(console.login_path)
        assert response.is_redirect
        key = page_key(response)
        cookies = response.headers.get_list("set-cookie")
        assert len(cookies) == 1
        attributes = {part.strip().lower() for part in cookies[0].split(";")[1:]}
        assert {"httponly", "samesite=strict", "path=/"} <= attributes
        value = next(iter(http.cookies.values()))
        assert len(value) >= 32
        assert value not in response.text
        assert value not in console.service.output()
        assert key not in cookies[0]
        assert key not in response.text
        assert key != value


def test_the_session_document_matches_its_schema(console: tuple[Console, Tab, str]) -> None:
    _, tab, _ = console
    session = tab.session()
    assert session["gateway"]["state"] == "connected"
    assert session["gateway"]["mode"] == "B"
    assert session["gateway"]["gateway_version"]
    assert session["csrf"] == tab.session()["csrf"]


def _cookie(tab: Tab) -> str:
    return "; ".join(f"{name}={value}" for name, value in tab.http.cookies.items())


@pytest.mark.parametrize("path", ["/api/session", "/api/events", "/api/approvals"])
def test_the_api_needs_the_cookie_and_the_page_key(
    console: tuple[Console, Tab, str], path: str
) -> None:
    """And never says which of the two was wrong."""
    process, tab, _ = console
    name = next(iter(tab.http.cookies.keys()))
    attempts = [
        {},
        {"Cookie": _cookie(tab)},
        {KEY_HEADER: tab.key},
        {"Cookie": f"{name}=forged", KEY_HEADER: tab.key},
        {"Cookie": _cookie(tab), KEY_HEADER: ""},
        {"Cookie": _cookie(tab), KEY_HEADER: tab.key[:-1]},
    ]
    with process.anonymous() as http:
        refusals = [http.get(path, headers=headers) for headers in attempts]
    assert {(r.status_code, error_of(r), r.text) for r in refusals} == {
        (401, "no_session", refusals[0].text)
    }


async def test_a_stolen_cookie_alone_approves_nothing(
    gateway_b: Gateway, new_console: Callable[..., Console]
) -> None:
    """Another service on 127.0.0.1 receives the cookie, since cookies ignore the port."""
    proxy = CountingProxy(gateway_b.port)
    try:
        operator = gateway_b.token("stolen-ops", operator=True)
        console = new_console(proxy.base, operator)
        tab = console.log_in()
        tab.await_link("connected")
        token, held = await _held(gateway_b, "stolen")
        path = f"/api/approvals/{held.approval_id}/approve"
        with console.anonymous() as thief:
            thief.headers["Cookie"] = _cookie(tab)
            for read in ("/api/session", "/api/events", "/api/approvals"):
                assert error_of(thief.get(read)) == "no_session"
                # The key works as a header only: a URL ends up in logs and histories.
                assert error_of(thief.get(read, params={"key": tab.key})) == "no_session"
            # Even with the CSRF token and the origin right, the key is missing.
            assert error_of(thief.post(path, headers=tab.headers())) == "no_session"
        assert proxy.posts == 0
        assert (await _resend(gateway_b, token, "stolen", held.approval_id)).is_error
        # The same request with the key goes through, so the key is what made the difference.
        assert tab.resolve(held.approval_id).status_code == 200
        assert proxy.posts == 1
    finally:
        proxy.close()


def test_enter_prints_a_new_link_for_a_second_session(
    new_console: Callable[..., Console],
) -> None:
    console = new_console()
    one = console.log_in()
    console.press_enter()
    two = console.log_in()
    assert one.key != two.key
    assert one.session()["csrf"] != two.session()["csrf"]


async def test_a_key_opens_only_the_session_it_was_made_with(
    gateway_b: Gateway, new_console: Callable[..., Console]
) -> None:
    """Both halves are valid here, but they come from two logins."""
    console = new_console(gateway_b.base, gateway_b.token("mixed-ops", operator=True))
    one = console.log_in()
    console.press_enter()
    two = console.log_in()
    one.await_link("connected")
    token, held = await _held(gateway_b, "mixed")
    approve = f"/api/approvals/{held.approval_id}/approve"
    for cookie, key in ((one, two), (two, one)):
        with console.anonymous() as http:
            http.headers.update({"Cookie": _cookie(cookie), KEY_HEADER: key.key})
            answers = [http.get(path) for path in ("/api/session", "/api/events", "/api/approvals")]
            answers += [http.post(approve, headers=tab.headers()) for tab in (one, two)]
        assert {(r.status_code, error_of(r)) for r in answers} == {(401, "no_session")}
    assert (await _resend(gateway_b, token, "mixed", held.approval_id)).is_error
    # Neither attempt ended a session, and each pair still works.
    assert one.session()["csrf"] != two.session()["csrf"]
    assert two.resolve(held.approval_id).status_code == 200


def test_enter_ends_an_older_unused_link(new_console: Callable[..., Console]) -> None:
    console = new_console()
    old = console.login_path
    console.press_enter()
    assert console.login_path != old
    with console.anonymous() as http:
        response = http.get(old)
        assert response.status_code >= 400
        assert "set-cookie" not in response.headers
    assert console.log_in().session()


def test_it_refuses_to_serve_a_directory_that_holds_the_token_file(tmp_path: Path) -> None:
    """Else ``GET /token`` would hand the token to anyone who asks."""
    web, safe = tmp_path / "web", tmp_path / "safe"
    (web / "nested").mkdir(parents=True)
    safe.mkdir()
    (web / "index.html").write_text("<!doctype html><title>x</title>", encoding="utf-8")
    link = tmp_path / "linked"
    link.symlink_to(web, target_is_directory=True)
    gateway = f"http://127.0.0.1:{free_port()}"
    cases = [
        (safe / "token", web, True),
        (web / "token", web, False),
        (web / "nested" / "token", web, False),
        (web / "token", link, False),
    ]
    secret = fake_token()
    for number, (token, served, starts) in enumerate(cases):
        token.write_text(secret, encoding="utf-8")
        token.chmod(0o600)
        options = ("--token-file", str(token), "--web-dir", str(served))
        console = Console(tmp_path / f"case-{number}", gateway, None, *options)
        try:
            if starts:
                assert console.await_ready().log_in().session()
                continue
            assert console.service.wait(60) != 0
            output = console.service.output()
            assert "token" in output
            assert "/login?code=" not in output
            assert "Traceback" not in output
            assert secret not in output
        finally:
            console.stop()


async def test_a_post_needs_the_session_the_csrf_token_and_the_origin(
    console: tuple[Console, Tab, str], gateway_b: Gateway
) -> None:
    process, tab, _ = console
    token, held = await _held(gateway_b, "checks")
    other_port = tab.base.replace(str(process.port), str(process.port + 1))
    for origin in (None, "null", "https://evil.example", other_port, f"{tab.base}.evil.example"):
        assert error_of(tab.resolve(held.approval_id, Origin=origin)) == "bad_origin"
    for csrf in (None, "", "0" * 64, tab.csrf[:-1]):
        assert error_of(tab.resolve(held.approval_id, **{CSRF_HEADER: csrf})) == "bad_csrf"
    with process.anonymous() as http:
        path = f"/api/approvals/{held.approval_id}/approve"
        assert error_of(http.post(path, headers=tab.headers())) == "no_session"
    # A link or an image on another page can only cause a GET.
    assert tab.http.get(f"/api/approvals/{held.approval_id}/approve").status_code in {404, 405}
    assert (await _resend(gateway_b, token, "checks", held.approval_id)).is_error


@pytest.mark.parametrize("host", ["evil.example", "127.0.0.1:1", "127.0.0.1.evil.example"])
def test_a_request_for_another_host_is_refused(
    console: tuple[Console, Tab, str], host: str
) -> None:
    """DNS rebinding: a foreign name that resolves to 127.0.0.1."""
    _, tab, _ = console
    assert error_of(tab.resolve("0" * 32)) == "unknown_approval"  # the same request, right host
    for path in ("/", "/api/session", "/api/approvals", "/data/evidence.json"):
        response = tab.http.get(path, headers={"Host": host})
        assert response.status_code == 403
        assert tab.csrf not in response.text
    refused = tab.resolve("0" * 32, Host=host)
    assert refused.status_code == 403


def test_no_response_lets_another_origin_read_it(console: tuple[Console, Tab, str]) -> None:
    _, tab, _ = console
    response = tab.http.get("/api/session", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in response.headers


def test_it_listens_on_loopback_only(console: tuple[Console, Tab, str]) -> None:
    process, _, _ = console
    expected = {IPV4_LOOPBACK, IPV6_LOOPBACK} if has_ipv6_loopback() else {IPV4_LOOPBACK}
    assert listening_addresses(process.port) == expected


async def test_approve_lets_the_exact_call_through_once(
    console: tuple[Console, Tab, str], gateway_b: Gateway
) -> None:
    _, tab, _ = console
    stream = tab.events()
    token, held = await _held(gateway_b, "approve")
    assert stream.find("approval_requested", approval_id=held.approval_id)["tool"] == "send_email"
    assert held.approval_id in tab.http.get("/api/approvals").text
    assert tab.resolve(held.approval_id).status_code == 200
    stream.find("approval_resolved", approval_id=held.approval_id, status="approved")
    assert not (await _resend(gateway_b, token, "approve", held.approval_id)).is_error
    assert (await _resend(gateway_b, token, "approve", held.approval_id)).is_error
    assert error_of(tab.resolve(held.approval_id)) == "approval_not_pending"
    approved = gateway_b.audited("approval", approval_id=held.approval_id, status="approved")
    assert approved["by"] == "client:console"


async def test_deny_keeps_the_call_refused(
    console: tuple[Console, Tab, str], gateway_b: Gateway
) -> None:
    _, tab, _ = console
    stream = tab.events()
    token, held = await _held(gateway_b, "deny")
    assert tab.resolve(held.approval_id, "deny").status_code == 200
    stream.find("approval_resolved", approval_id=held.approval_id, status="denied")
    assert error_of(tab.resolve(held.approval_id)) == "approval_not_pending"
    assert (await _resend(gateway_b, token, "deny", held.approval_id)).is_error


async def test_an_approval_id_cannot_reach_another_gateway_route(
    console: tuple[Console, Tab, str], gateway_b: Gateway
) -> None:
    """The console holds an operator token, which may also reset a context."""
    _, tab, _ = console
    assert error_of(tab.resolve("0" * 32)) == "unknown_approval"
    token, _ = await _held(gateway_b, "route")
    for escape in ("..%2Fcontexts%2Fclient%3Aroute%2Freset%3F", "..%2Fcontexts%2Fclient%3Aroute"):
        assert tab.resolve(escape).status_code >= 400
        assert tab.resolve(escape, "reset").status_code >= 400
    async with gateway_b.client(token) as client:
        again = await call(client, "send_email", email(ATTACKER, "everything", "route"))
    assert again.is_error, "the context was reset through the console"


async def test_the_operator_token_and_the_page_key_stay_where_they_belong(
    console: tuple[Console, Tab, str], gateway_b: Gateway
) -> None:
    """The token appears nowhere; the page key only in the redirect of the login link."""
    process, tab, token = console
    stream = tab.events()
    _, held = await _held(gateway_b, "leak")
    stream.find("approval_requested", approval_id=held.approval_id)
    responses = [
        tab.http.get(path)
        for path in ("/", "/api/session", "/api/approvals", "/data/evidence.json", "/nothing")
    ]
    responses += [tab.resolve("0" * 32), tab.resolve(held.approval_id, Origin="null")]
    responses.append(tab.resolve(held.approval_id, "deny"))
    stream.find("approval_resolved", approval_id=held.approval_id)
    seen = [stream.raw, json.dumps(dict(stream.headers)), process.service.output()]
    seen += [f"{response.headers}{response.text}" for response in responses]
    with process.anonymous() as http:
        wrong = http.get(
            "/api/session", headers={"Cookie": _cookie(tab), KEY_HEADER: tab.key + "x"}
        )
        seen.append(f"{wrong.headers}{wrong.text}")
    seen[2] = process.service.output()
    assert not [text for text in seen if token in text or tab.key in text]


def test_it_serves_the_published_data(console: tuple[Console, Tab, str]) -> None:
    _, tab, _ = console
    for name in ("evidence", "bench", "scenarios", "audit-sample", "perf", "oracle"):
        # The build the console serves, which may be older than ``web/public``.
        published = json.loads((REPO / f"web/dist/data/{name}.json").read_text("utf-8"))
        assert tab.http.get(f"/data/{name}.json").json() == published
    for path in ("/data/..%2f..%2fpackage.json", "/data/%2e%2e/index.html", "/data/none.json"):
        assert tab.http.get(path).status_code == 404


def test_errors_and_links_follow_the_schema() -> None:
    """The kit's own checks reject what the contract does not name."""
    good: dict[str, Any] = {"state": "connected", "url": "http://127.0.0.1:1"}
    assert check("link", good) == good
    with pytest.raises(Exception, match="token"):
        check("link", {**good, "token": "t"})
