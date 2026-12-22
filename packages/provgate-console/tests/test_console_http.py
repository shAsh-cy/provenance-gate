"""Sessions, CSRF, origins, hosts, headers and static files over a real socket."""

import asyncio
import json

import pytest
from provgate_console import __version__
from provgate_console.guard import SECURITY_HEADERS

LIVE_ROUTES = [
    ("GET", "/api/session"),
    ("GET", "/api/events"),
    ("GET", "/api/approvals"),
    ("POST", "/api/approvals/a1/approve"),
    ("POST", "/api/approvals/a1/deny"),
]


async def raw(base: str, request: bytes) -> bytes:
    """Send exact bytes, as an HTTP library would not, and read to the end."""
    host, port = base.removeprefix("http://").split(":")
    reader, writer = await asyncio.open_connection(host, int(port))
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
        assert opened.headers["location"] == "/"
        assert opened.headers["cache-control"] == "no-store"
        name, _, rest = opened.headers["set-cookie"].partition("=")
        value, *attributes = rest.split("; ")
        assert name == console.cookie_name
        assert len(value) >= 43
        assert attributes == ["Path=/", "HttpOnly", "SameSite=Strict"]
        again = await client.get(console.login_path)  # the same browser: no harm done
        assert again.status_code == 303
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


async def test_session_payload(start_console, gateway, token) -> None:
    console = await start_console()
    async with console.signed_in() as client:
        async with console.tab(client) as tab:
            await tab.until("connected")
        session = (await client.get("/api/session")).json()
    assert session["schema"] == "provgate.console/1"
    assert session["gateway"] == {
        "state": "connected",
        "url": f"http://127.0.0.1:{gateway.port}",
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
        listed = await client.get("/api/approvals")
        assert listed.json() == {"approvals": gateway.approvals}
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
            f"https://127.0.0.1:{port}",
            f"http://127.0.0.1:{port}/",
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


async def test_host_is_checked_on_every_route(start_console, schemas) -> None:
    console = await start_console()
    port = console.base.rsplit(":", 1)[1]
    paths = [
        "/",
        "/login",
        "/data/bench.json",
        "/api/health",
        "/nowhere",
        *[p for _, p in LIVE_ROUTES],
    ]
    async with console.signed_in() as client:
        for host in ("evil.example", f"evil.example:{port}", "127.0.0.1", "127.0.0.1:1", ""):
            for path in paths:
                response = await client.get(path, headers={"host": host})
                assert (response.status_code, response.json()) == (403, {"error": "bad_host"})
                schemas.check("error", response.json())
                assert "content-security-policy" in response.headers
        for host in (f"localhost:{port}", f"LOCALHOST:{port}", f"[::1]:{port}"):
            assert (await client.get("/", headers={"host": host})).status_code == 200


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
        for path in ("/data/none.json", "/data/", "/escape.txt", "/.vite/manifest.json"):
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
