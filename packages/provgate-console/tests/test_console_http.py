"""Sessions, CSRF, origins, hosts, headers and static files over a real socket."""

import asyncio
import json
import logging
import time

import pytest
from provgate_console import __version__
from provgate_console.guard import SECURITY_HEADERS, WRONG_ADDRESS
from provgate_console.login import MAX_SESSIONS

LIVE_ROUTES = [
    ("GET", "/api/session"),
    ("GET", "/api/events"),
    ("GET", "/api/approvals"),
    ("POST", "/api/approvals/a1/approve"),
    ("POST", "/api/approvals/a1/deny"),
]


async def raw(base: str, request: bytes) -> bytes:
    """Send exact bytes, as an HTTP library would not, and read to the end."""
    port = int(base.rsplit(":", 1)[1])
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(request)
    answer = await asyncio.wait_for(reader.read(), 5)
    writer.close()
    return answer


async def test_login_link_sets_a_strict_cookie_once(start_console) -> None:
    console = await start_console()
    async with console.client() as client:
        for bad in ("/login", "/login?code=", "/login?code=wrong"):
            refused = await client.get(bad)
            assert refused.status_code == 403
            assert "Restart provgate-console" in refused.text
        assert (await client.head(console.login_path)).status_code == 405
        opened = await client.get(console.login_path)
        assert opened.status_code == 303
        console.page_key(opened)
        assert opened.headers["cache-control"] == "no-store"
        name, _, rest = opened.headers["set-cookie"].partition("=")
        value, *attributes = rest.split("; ")
        assert name == console.cookie_name
        assert len(value) >= 43
        assert attributes == ["Path=/", "HttpOnly", "SameSite=Strict"]
        again = await client.get(console.login_path)  # the same browser: no harm done
        assert again.status_code == 303
        assert again.headers["location"] == "/"  # a cookie alone does not get the key
        assert "set-cookie" not in again.headers
    async with console.client() as other:
        assert (await other.get(console.login_path)).status_code == 403


async def test_api_needs_a_session(start_console, gateway, schemas) -> None:
    console = await start_console()
    async with console.client(headers={"origin": console.base}) as client:
        for cookies in ({}, {"cookie": f"{console.cookie_name}=guess"}):
            for method, path in LIVE_ROUTES:
                response = await client.request(method, path, headers=cookies)
                assert (response.status_code, response.json()) == (401, {"error": "no_session"})
                assert response.headers["cache-control"] == "no-store"
                schemas.check("error", response.json())
        health = await client.get("/api/health")
        assert health.json() == {"status": "ok", "console_version": __version__}
        schemas.check("health", health.json())
    assert gateway.count("/approvals") == 0
    assert gateway.count("/approvals/a1/approve") == 0


async def test_every_route_needs_the_page_key_as_well(start_console, gateway, schemas) -> None:
    """Cookies ignore ports, so another program may hold the cookie. It gets nothing."""
    console = await start_console()
    async with console.signed_in() as client:
        key = client.headers.pop("x-provgate-key")
        cookie = f"{console.cookie_name}={client.cookies[console.cookie_name]}"
        for wrong in ({}, {"x-provgate-key": ""}, {"x-provgate-key": key[:-1] + "!"}):
            for method, path in LIVE_ROUTES:
                for target in (path, f"{path}?key={key}"):
                    response = await client.request(method, target, headers=wrong)
                    assert (response.status_code, response.json()) == (401, {"error": "no_session"})
        assert gateway.approvals[0]["status"] == "pending"
        # The holder of the cookie cannot have the key handed to it either.
        async with console.client(headers={"cookie": cookie}) as thief:
            for path in (console.login_path, "/login", "/login?code=x"):
                sent = await thief.get(path)
                assert key not in repr(sent.headers.raw)
        # A key without a cookie is refused in the same way.
        async with console.client(headers={"x-provgate-key": key}) as keyed:
            response = await keyed.get("/api/session")
            assert (response.status_code, response.json()) == (401, {"error": "no_session"})


async def test_a_page_key_opens_only_its_own_session(start_console, gateway) -> None:
    console = await start_console()
    async with console.signed_in() as one:
        console.login_path = console.gate.new_path()
        async with console.signed_in() as two:
            keys = [client.headers["x-provgate-key"] for client in (one, two)]
            assert keys[0] != keys[1]
            for client, key in ((one, keys[1]), (two, keys[0])):
                for method, path in LIVE_ROUTES:
                    response = await client.request(method, path, headers={"x-provgate-key": key})
                    assert (response.status_code, response.json()) == (401, {"error": "no_session"})
            assert not [path for path, _ in gateway.requests if path != "/events"]
            for client in (one, two):
                assert (await client.get("/api/approvals")).status_code == 200


async def test_an_ended_session_loses_its_streams(start_console, gateway) -> None:
    console = await start_console()
    async with console.signed_in() as oldest:
        console.login_path = console.gate.new_path()
        async with (
            console.signed_in() as kept,
            console.tab(oldest) as ending,
            console.tab(kept) as staying,
        ):
            await ending.until("connected")
            await staying.until("connected")
            await staying.next()
            async with console.client() as others:
                for _ in range(MAX_SESSIONS - 1):
                    assert (await others.get(console.gate.new_path())).status_code == 303
            with pytest.raises(EOFError):
                await ending.until("unreachable")
            assert (await oldest.get("/api/session")).status_code == 401
            gateway.send({"type": "context_reset", "ts": 1.0, "seq": 1, "context_id": "c"})
            assert (await staying.next())["seq"] == 1
            assert console.hub.tab_count() == 1


async def test_an_overwritten_cookie_is_repaired_by_a_new_link(start_console) -> None:
    console = await start_console()
    name = console.cookie_name
    async with console.signed_in() as client:
        good = client.cookies[name]
        client.cookies.clear()
        for cookie in (f"{name}=junk; {name}={good}", f"{name}={good}; {name}=junk"):
            response = await client.get("/api/session", headers={"cookie": cookie})
            assert response.status_code == 200  # a second cookie beside it does not hurt
        client.cookies.set(name, "junk")
        assert (await client.get("/api/session")).status_code == 401
        client.cookies.clear()
        opened = await client.get(console.gate.new_path())
        client.headers["x-provgate-key"] = console.page_key(opened)
        assert (await client.get("/api/session")).status_code == 200


async def test_session_payload(start_console, gateway, token) -> None:
    before = time.time()
    console = await start_console()
    async with console.signed_in() as client:
        async with console.tab(client) as tab:
            await tab.until("connected")
        session = (await client.get("/api/session")).json()
    assert session["schema"] == "provgate.console/1"
    assert before <= session["now"] <= time.time()
    url = f"http://127.0.0.1:{gateway.port}"
    assert session["gateway"] == {
        "state": "connected",
        "url": url,
        "message": f"Connected to the gateway at {url}.",
        "next_step": None,
        "dropped": 0,
        "gateway_version": "0.1.0",
        "mode": "B",
        "retry_in_s": None,
        "fix": None,
    }
    assert gateway.requests[0][1]["authorization"] == f"Bearer {token}"


async def test_approvals_are_listed_and_resolved(start_console, gateway, schemas) -> None:
    console = await start_console()
    gateway.approvals.append({**gateway.approvals[0], "approval_id": "a2"})
    async with console.signed_in() as client:
        before = time.time()
        listed = await client.get("/api/approvals")
        assert before <= listed.json()["now"] <= time.time()
        assert {**listed.json(), "now": 0} == {
            "approvals": gateway.approvals,
            "dropped": 0,
            "now": 0,
        }
        schemas.check("approvals", listed.json())
        for approval_id, action, status in (
            ("a1", "approve", "approved"),
            ("a2", "deny", "denied"),
        ):
            response = await client.post(f"/api/approvals/{approval_id}/{action}")
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            schemas.check("approval", response.json())
            assert response.json()["status"] == status
        # Already resolved, unknown and malformed ids.
        for path, status, code in (
            ("/api/approvals/a1/deny", 409, "approval_not_pending"),
            ("/api/approvals/zz/approve", 404, "unknown_approval"),
            ("/api/approvals/a.b/approve", 404, "unknown_approval"),
            ("/api/approvals/a%2F..%2Fb/approve", 405, "method_not_allowed"),
            ("/api/approvals/a1/other", 405, "method_not_allowed"),
        ):
            response = await client.post(path)
            assert (response.status_code, response.json()) == (status, {"error": code})
            schemas.check("error", response.json())
    resolved = [path for path, _ in gateway.requests if path.startswith("/approvals/")]
    assert resolved == [
        "/approvals/a1/approve",
        "/approvals/a2/deny",
        "/approvals/a1/deny",
        "/approvals/zz/approve",
    ]


async def test_a_decision_needs_csrf_token_and_own_origin(start_console, gateway) -> None:
    console = await start_console()
    port = console.base.rsplit(":", 1)[1]
    async with console.signed_in() as client:
        csrf = client.headers.pop("x-provgate-csrf")
        origin = client.headers.pop("origin")
        cases = [
            ({"origin": origin}, "bad_csrf"),
            ({"origin": origin, "x-provgate-csrf": ""}, "bad_csrf"),
            ({"origin": origin, "x-provgate-csrf": csrf[:-1]}, "bad_csrf"),
            ({"origin": origin, "x-provgate-csrf": csrf + "x"}, "bad_csrf"),
            ({"x-provgate-csrf": csrf}, "bad_origin"),
            ({"x-provgate-csrf": csrf, "sec-fetch-site": "same-site"}, "bad_origin"),
        ]
        for bad in (
            "null",
            "http://127.0.0.1:1",
            f"http://localhost:{port}",
            f"http://127.0.0.1:{port}",
            f"http://other.localhost:{port}",
            origin.replace("http:", "https:"),
            origin.upper(),
            f"{origin}/",
            "https://evil.example",
        ):
            cases.append(({"origin": bad, "x-provgate-csrf": csrf}, "bad_origin"))
        for headers, code in cases:
            for action in ("approve", "deny"):
                response = await client.post(f"/api/approvals/a1/{action}", headers=headers)
                assert (response.status_code, response.json()) == (403, {"error": code})
        assert gateway.approvals[0]["status"] == "pending"
        assert gateway.count("/approvals/a1/approve") == 0
        both = [("origin", origin), ("origin", "https://evil.example"), ("x-provgate-csrf", csrf)]
        assert (await client.post("/api/approvals/a1/approve", headers=both)).status_code == 403


async def test_another_origin_cannot_use_the_api_with_the_cookie(start_console) -> None:
    """A page on another local port is same-site, so the browser sends the cookie."""
    console = await start_console()
    async with console.signed_in() as client:
        del client.headers["origin"]
        for headers in (
            {"origin": "http://127.0.0.1:9999"},
            {"sec-fetch-site": "same-site"},
            {"sec-fetch-site": "cross-site"},
        ):
            for path in ("/api/session", "/api/events", "/api/approvals"):
                response = await client.get(path, headers=headers)
                assert (response.status_code, response.json()) == (403, {"error": "bad_origin"})
                assert "access-control-allow-origin" not in response.headers


async def test_only_the_printed_name_is_served(start_console, gateway) -> None:
    console = await start_console()
    name, port = console.listen.name, console.listen.port
    label = name.removesuffix(".localhost")
    others = [
        *("evil.example", f"evil.example:{port}", "", name, f"{name}:1", f"{name}.:{port}"),
        *("127.0.0.1", "localhost", f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"),
        *(f"other.localhost:{port}", f"x.{name}:{port}", f"{label}:{port}"),
        console.listen.authority.upper(),
    ]
    paths = [
        *("/", "/login", console.login_path, "/data/bench.json", "/api/health", "/nowhere"),
        *[p for _, p in LIVE_ROUTES],
    ]
    async with console.signed_in() as client:
        login = console.gate.new_path()
        for host in others:
            for path in (*paths, login):
                answer = await client.get(path, headers={"host": host})
                assert (answer.status_code, answer.text) == (403, WRONG_ADDRESS)
                assert "content-security-policy" in answer.headers
                sent = repr(answer.headers.raw) + answer.text
                assert "set-cookie" not in sent
                assert label not in sent
        for host in others:
            answer = await client.post("/api/approvals/a1/approve", headers={"host": host})
            assert (answer.status_code, answer.text) == (403, WRONG_ADDRESS)
        assert not [path for path, _ in gateway.requests if path != "/events"]
        assert (await client.get(login)).status_code == 303  # the code was not used up
    both = f"GET / HTTP/1.1\r\nHost: {console.listen.authority}\r\nHost: x\r\n\r\n"
    assert (await raw(console.base, both.encode())).startswith(b"HTTP/1.1 400")


async def test_the_plain_address_is_served_only_when_asked_for(start_console) -> None:
    console = await start_console(plain=True)
    port = console.listen.port
    assert console.base == f"http://127.0.0.1:{port}"
    async with console.signed_in() as client:
        assert (await client.get("/api/approvals")).status_code == 200
        assert (await client.post("/api/approvals/a1/approve")).status_code == 200
        for host in (f"localhost:{port}", "127.0.0.1", f"a.localhost:{port}"):
            assert (await client.get("/", headers={"host": host})).status_code == 403


async def test_the_console_answers_on_both_loopback_addresses(start_console) -> None:
    console = await start_console()
    request = f"GET /api/health HTTP/1.1\r\nHost: {console.listen.authority}\r\n"
    for address in ("127.0.0.1", "::1"):
        reader, writer = await asyncio.open_connection(address, console.listen.port)
        writer.write(f"{request}Connection: close\r\n\r\n".encode())
        assert (await asyncio.wait_for(reader.read(), 5)).startswith(b"HTTP/1.1 200")
        writer.close()


async def test_a_very_large_integer_is_passed_on(start_console, gateway) -> None:
    console = await start_console()
    gateway.approvals[0]["batched"] = 10**400
    async with console.signed_in() as client, console.tab(client) as tab:
        listed = await client.get("/api/approvals")
        assert (listed.status_code, listed.json()["dropped"]) == (200, 0)
        await tab.until("connected")
        await tab.next()
        gateway.send({"type": "heartbeat", "ts": 1.0, "seq": 10**400})
        assert (await tab.next())["seq"] == 10**400


async def test_security_headers_on_every_kind_of_response(start_console) -> None:
    console = await start_console()
    async with console.client() as client:
        for path in ("/", "/data/bench.json", "/api/session", "/login", "/nothing"):
            response = await client.get(path)
            for name, value in SECURITY_HEADERS.items():
                assert response.headers[name] == value
        assert "server" not in response.headers


async def test_unexpected_errors_are_a_fixed_answer(start_console, schemas, monkeypatch) -> None:
    console = await start_console()

    def broken() -> None:
        raise RuntimeError("internal detail")

    monkeypatch.setattr(console.follower, "greeting", broken)
    async with console.signed_in() as client:
        response = await client.get("/api/events")
    assert (response.status_code, response.json()) == (500, {"error": "internal_error"})
    schemas.check("error", response.json())
    assert response.headers["cache-control"] == "no-store"
    assert "content-security-policy" in response.headers


async def test_methods(start_console, schemas) -> None:
    console = await start_console()
    async with console.signed_in() as client:
        for method, path in (
            ("POST", "/api/session"),
            ("PUT", "/"),
            ("OPTIONS", "/api/approvals/a1/approve"),
            ("HEAD", "/api/events"),
        ):
            response = await client.request(method, path)
            assert response.status_code == 405
            if method != "HEAD":
                schemas.check("error", response.json())
        assert (await client.get("/api/approvals/a1/approve")).status_code == 404


async def test_static_files_and_data(start_console) -> None:
    console = await start_console()
    async with console.client() as client:
        page = await client.get("/")
        assert "<title>console</title>" in page.text
        assert page.headers["cache-control"] == "no-cache"
        asset = await client.get("/assets/main-abc.js")
        assert "immutable" in asset.headers["cache-control"]
        data = await client.get("/data/bench.json")
        assert data.headers["content-type"] == "application/json"
        assert data.json()["schema"] == "provgate.bench/1"
        for path in (
            "/data/none.json",
            "/data/",
            "/escape.json",
            "/notes.txt",
            "/.vite/manifest.json",
        ):
            missing = await client.get(path)
            assert (missing.status_code, missing.json()) == (404, {"error": "not_found"})


@pytest.mark.parametrize(
    "target",
    [
        "/../secret.txt",
        "/assets/../../secret.txt",
        "/%2e%2e/secret.txt",
        "/%2e%2e%2fsecret.txt",
        "/assets/%2e%2e/%2e%2e/secret.txt",
        "/%252e%252e/secret.txt",
        "/..%5csecret.txt",
        "//etc/passwd",
        "/%2fetc%2fpasswd",
        "/index.html%00",
        "/data/bench.json%0a",
    ],
)
async def test_path_traversal_over_the_wire(start_console, target: str) -> None:
    console = await start_console()
    host = console.base.removeprefix("http://")
    request = f"GET {target} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n"
    answer = await raw(console.base, request.encode())
    assert answer.startswith((b"HTTP/1.1 404", b"HTTP/1.1 400"))
    assert b"outside" not in answer
    assert b"root:" not in answer


async def test_missing_build_says_how_to_build_it(start_console, tmp_path) -> None:
    console = await start_console(web=tmp_path / "none")
    async with console.signed_in() as client:
        page = await client.get("/")
        assert page.status_code == 503
        assert "The web app is not built. Build it with: cd web" in page.text
        assert (await client.get("/api/approvals")).status_code == 200


async def test_forwarded_events_are_unchanged(start_console, gateway) -> None:
    console = await start_console()
    event = {
        "type": "approval_requested",
        "ts": 2.5,
        "seq": 7,
        **{k: v for k, v in gateway.approvals[0].items() if k not in ("created_at", "status")},
    }
    async with console.signed_in() as client, console.tab(client) as tab:
        await tab.until("connected")
        assert await tab.next() == gateway.hello
        gateway.send(event)
        assert json.dumps(await tab.next()) == json.dumps(event)
        # A tab opened later learns the state before any event.
        async with console.tab(client) as late:
            assert (await late.next())["gateway"]["state"] == "connected"
            assert await late.next() == gateway.hello


async def test_the_log_check_covers_the_consoles_own_client_library(start_console, caplog) -> None:
    """What ``seen`` looks through leaves out this test's requests and nothing else."""
    console = await start_console()
    logging.getLogger("httpcore").setLevel(logging.DEBUG)  # the console had made it quiet
    async with console.signed_in():
        (key,) = console.seen.page_keys
    records, log = caplog.get_records("call"), console.seen.console_log
    assert key in "\n".join(r.getMessage() for r in records)
    assert key not in log(records)
    assert "/approvals" not in log(records)
    logging.getLogger("httpx").info("sent %s", key)
    assert key in log(records)
    caplog.clear()
