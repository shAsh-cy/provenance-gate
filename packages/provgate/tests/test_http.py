"""HTTP hardening and operator routes: Host, Origin, CORS, tokens, limits, SSE, approvals."""

import asyncio
import hmac
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from mcp_relay.types import JsonObject
from provgate.clock import ManualClock, SystemClock
from provgate.config import GatewayConfig
from provgate.gateway.fakes import Harness, MemoryStore, build_harness, tool_def
from provgate.gateway.http_guard import (
    allowed_hosts,
    client_from_scope,
    context_id_from_scope,
    json_too_deep,
)
from provgate.gateway.tokens import TokenError, TokenStore, load_or_create_key
from provgate.secrets.store import SecretError
from provgate.storage import FileStore
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.testclient import TestClient
from starlette.types import Message

BASE = "http://127.0.0.1:8787"
WEB = "http://localhost:4317"
SECRET = "pw-31415926535"
CONFIG: dict[str, Any] = {
    "servers": [
        {
            "id": "m",
            "transport": {"kind": "stdio", "command": "x"},
            "tools": {
                "send": {"recipient_args": [{"path": "$.to"}]},
                "read": {"consequential": False},
            },
        }
    ],
    "http": {"max_body_bytes": 2048, "max_json_depth": 8},
}


async def _echo(request: Request) -> Response:
    body = await request.body()
    return JSONResponse(
        {"context": request.app.state.gateway.http_context_id(request.scope), "size": len(body)}
    )


def _setup(**http: object) -> tuple[Harness, Starlette, str, str]:
    config = GatewayConfig.model_validate({**CONFIG, "http": {**CONFIG["http"], **http}})
    h = build_harness(config, (SECRET,))
    h.pin("m", [tool_def("send"), tool_def("read")])
    routes = [*h.gateway.routes(), Route("/mcp", _echo, methods=["GET", "POST"])]
    app = Starlette(routes=routes, middleware=h.gateway.middleware())
    app.state.gateway = h.gateway
    return h, app, h.tokens.add("agent", "mcp"), h.tokens.add("ops", "operator")


def _auth(token: str) -> dict[str, str]:
    return {"authorization": f"Bearer {token}"}


@pytest.fixture
def env() -> tuple[Harness, TestClient, str, str]:
    h, app, agent, ops = _setup()
    return h, TestClient(app, base_url=BASE), agent, ops


def test_host_must_be_allowed(env: tuple[Harness, TestClient, str, str]) -> None:
    _, client, agent, _ = env
    assert client.post("/mcp", headers=_auth(agent), json={}).status_code == 200
    for host in ("evil.example:8787", "127.0.0.1:9999", "evil.example"):
        response = client.post("/mcp", headers={**_auth(agent), "host": host}, json={})
        assert response.status_code == 403
        assert response.json() == {"error": "forbidden_host"}
    assert allowed_hosts("127.0.0.1", 8787) >= {"localhost:8787", "[::1]:8787"}


def test_origin_must_be_configured(env: tuple[Harness, TestClient, str, str]) -> None:
    _, client, agent, _ = env
    bad = client.post("/mcp", headers={**_auth(agent), "origin": "https://evil.example"}, json={})
    assert bad.status_code == 403
    assert bad.json() == {"error": "forbidden_origin"}
    good = client.post("/mcp", headers={**_auth(agent), "origin": WEB}, json={})
    assert good.status_code == 200
    assert good.headers["access-control-allow-origin"] == WEB


def test_cors_preflight_without_token(env: tuple[Harness, TestClient, str, str]) -> None:
    _, client, _, _ = env
    response = client.options(
        "/events",
        headers={
            "origin": "http://127.0.0.1:4317",
            "access-control-request-method": "GET",
            "access-control-request-headers": "authorization",
        },
    )
    assert response.status_code == 204
    assert response.headers["access-control-allow-origin"] == "http://127.0.0.1:4317"
    assert "authorization" in response.headers["access-control-allow-headers"]


def test_configured_origins_replace_defaults() -> None:
    _, app, agent, _ = _setup(allowed_origins=["http://localhost:9000"])
    client = TestClient(app, base_url=BASE)
    assert client.post("/mcp", headers={**_auth(agent), "origin": WEB}, json={}).status_code == 403


def test_token_required_and_scoped(env: tuple[Harness, TestClient, str, str]) -> None:
    _, client, agent, ops = env
    missing = client.post("/mcp", json={})
    assert missing.status_code == 401
    assert missing.headers["www-authenticate"] == "Bearer"
    assert client.post("/mcp", headers=_auth("pgt_wrong"), json={}).status_code == 401
    assert client.post("/mcp", headers={"authorization": "Basic x"}, json={}).status_code == 401
    assert client.get("/approvals", headers=_auth(agent)).status_code == 403
    assert client.post("/mcp", headers=_auth(ops), json={}).status_code == 403
    assert client.post("/mcp", headers=_auth(agent), json={}).json()["context"] == "client:agent"


def test_token_compared_in_constant_time(
    env: tuple[Harness, TestClient, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, client, agent, _ = env
    calls: list[int] = []
    real = hmac.compare_digest

    def spy(a: str, b: str) -> bool:
        calls.append(1)
        return real(a, b)

    monkeypatch.setattr(hmac, "compare_digest", spy)
    assert client.post("/mcp", headers=_auth(agent), json={}).status_code == 200
    assert len(calls) == 2  # one per stored client, no early exit


def test_body_size_limit(env: tuple[Harness, TestClient, str, str]) -> None:
    _, client, agent, _ = env
    big = client.post("/mcp", headers=_auth(agent), content=b"x" * 4096)
    assert big.status_code == 413
    assert big.json() == {"error": "request_too_large"}
    bad = client.post("/mcp", headers={**_auth(agent), "content-length": "abc"}, content=b"{}")
    assert bad.status_code in (400, 413)


def test_json_depth_limit(env: tuple[Harness, TestClient, str, str]) -> None:
    _, client, agent, _ = env
    deep = client.post("/mcp", headers=_auth(agent), content=b"[" * 9 + b"]" * 9)
    assert deep.status_code == 400
    assert deep.json() == {"error": "json_too_deep"}
    quoted = json.dumps({"a": '[[[[[[[[[[[[[[[\\"[[[['}).encode()
    ok = client.post("/mcp", headers=_auth(agent), content=quoted)
    assert ok.status_code == 200
    assert ok.json()["size"] == len(quoted)


def test_json_too_deep_counts_only_structure() -> None:
    assert not json_too_deep(b'{"a": [1, {"b": "]]]]{{{{"}]}', 3)
    assert json_too_deep(b'{"a": [1, {"b": [[]]}]}', 4)


async def _drive(app: Starlette, scope_extra: JsonObject, chunks: list[bytes]) -> list[Message]:
    sent: list[Message] = []
    queue = [
        {"type": "http.request", "body": c, "more_body": i < len(chunks) - 1}
        for i, c in enumerate(chunks)
    ]

    async def receive() -> Message:
        if queue:
            return queue.pop(0)
        await asyncio.sleep(3600)
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(message)

    await app(_scope(scope_extra), receive, send)
    return sent


def _scope(extra: JsonObject) -> dict[str, Any]:
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/mcp",
        "raw_path": b"/mcp",
        "root_path": "",
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8787),
        **extra,
    }


async def test_streamed_body_over_limit_is_refused() -> None:
    _, app, agent, _ = _setup()
    headers = [(b"host", b"127.0.0.1:8787"), (b"authorization", f"Bearer {agent}".encode())]
    sent = await _drive(app, {"headers": headers}, [b"a" * 1500, b"b" * 1500])
    assert sent[0]["status"] == 413
    small = await _drive(app, {"headers": headers}, [b"{", b"}"])
    assert small[0]["status"] == 200


def _approval(h: Harness) -> str:
    async def run() -> str:
        await h.call("m", "read")
        denied = await h.call("m", "send", {"to": "bob", "note": SECRET})
        return str(denied.meta["io.github.shash-cy.provgate/approval-request"])

    return asyncio.run(run())


def test_approvals_routes(env: tuple[Harness, TestClient, str, str]) -> None:
    h, client, _, ops = env
    approval_id = _approval(h)
    subscription = h.events.subscribe()
    listed = client.get("/approvals", headers=_auth(ops)).json()["approvals"]
    assert [a["approval_id"] for a in listed] == [approval_id]
    assert listed[0]["arguments"] == {"to": "bob", "note": "[REDACTED]"}
    approved = client.post(f"/approvals/{approval_id}/approve", headers=_auth(ops))
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"
    assert SECRET not in approved.text
    again = client.post(f"/approvals/{approval_id}/deny", headers=_auth(ops))
    assert again.status_code == 409
    assert client.post("/approvals/nope/approve", headers=_auth(ops)).status_code == 404
    assert subscription.pending() == 1
    assert "approval" in h.audit.kinds()
    resolved = [b for k, b in h.audit.records if k == "approval" and b.get("status") == "approved"]
    assert [b["by"] for b in resolved] == ["client:ops"]


def test_deny_route(env: tuple[Harness, TestClient, str, str]) -> None:
    h, client, _, ops = env
    approval_id = _approval(h)
    denied = client.post(f"/approvals/{approval_id}/deny", headers=_auth(ops))
    assert denied.json()["status"] == "denied"


def test_context_reset_route(env: tuple[Harness, TestClient, str, str]) -> None:
    h, client, _, ops = env
    _approval(h)
    response = client.post("/contexts/ctx/reset", headers=_auth(ops))
    assert response.json() == {"context_id": "ctx", "existed": True}
    assert client.post("/contexts/ctx/reset", headers=_auth(ops)).json()["existed"] is False
    assert h.audit.kinds().count("context_reset") == 2


def test_events_refuses_non_local_peer(env: tuple[Harness, TestClient, str, str]) -> None:
    _, client, _, ops = env
    response = client.get("/events", headers=_auth(ops))
    assert response.status_code == 403
    assert response.json() == {"error": "not_local"}


def _sse_scope(token: str) -> JsonObject:
    headers = [(b"host", b"localhost:8787"), (b"authorization", f"Bearer {token}".encode())]
    return {"method": "GET", "path": "/events", "raw_path": b"/events", "headers": headers}  # type: ignore[dict-item]


def _events(sent: list[Message]) -> list[JsonObject]:
    out = []
    for message in sent:
        body = message.get("body", b"")
        for line in body.decode().splitlines():
            if line.startswith("data: "):
                out.append(json.loads(line[6:]))
    return out


async def test_sse_hello_events_and_heartbeat() -> None:
    h, app, _, ops = _setup()
    h.gateway.operator_api._heartbeat = 0.05  # type: ignore[attr-defined]
    sent: list[Message] = []
    done = asyncio.Event()

    async def receive() -> Message:
        await done.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(message)
        if len(_events(sent)) >= 3:
            done.set()

    task = asyncio.create_task(app(_scope(_sse_scope(ops)), receive, send))
    while not _events(sent):
        await asyncio.sleep(0.01)
    h.gateway.context_control.reset("c1")
    await asyncio.wait_for(done.wait(), 5)
    await asyncio.wait_for(task, 5)
    assert sent[0]["status"] == 200
    headers = dict(sent[0]["headers"])
    assert headers[b"content-type"].startswith(b"text/event-stream")
    events = _events(sent)
    assert events[0]["type"] == "hello"
    assert events[0]["schema_version"] == 1
    assert events[0]["gateway_version"] == "0.1.0-test"
    assert events[0]["servers"] == ["m"]
    assert events[1] == {
        "type": "context_reset",
        "ts": events[1]["ts"],
        "seq": 1,
        "context_id": "c1",
    }
    assert events[2]["type"] == "heartbeat"
    assert h.events.subscriber_count() == 0


async def test_sse_ends_when_bus_closes_and_bounds_subscribers() -> None:
    h, app, _, ops = _setup()
    for _ in range(16):
        h.events.subscribe()
    full = await _drive(app, _sse_scope(ops), [b""])
    assert full[0]["status"] == 503
    h2, app2, _, ops2 = _setup()
    h2.gateway.close()
    sent = await _drive(app2, _sse_scope(ops2), [b""])
    assert [e["type"] for e in _events(sent)] == ["hello"]


def test_scope_helpers() -> None:
    assert client_from_scope({"type": "http"}) is None
    assert client_from_scope({"type": "http", "state": {"provgate_client": "x"}}) is None
    with pytest.raises(LookupError):
        context_id_from_scope({"type": "http"})


# ---- token store --------------------------------------------------------------


def test_tokens_issue_verify_remove() -> None:
    store = MemoryStore()
    clock = ManualClock()
    tokens = TokenStore(store, b"k" * 32, clock)
    token = tokens.add("cli-1", "mcp")
    assert token.startswith("pgt_")
    assert len(token) == 4 + 43
    client = tokens.verify(token)
    assert client is not None
    assert client.context_id == "client:cli-1"
    assert token not in repr(store.data)
    assert token not in repr(tokens)
    assert tokens.verify(token + "x") is None
    assert [c.client_id for c in tokens.clients()] == ["cli-1"]
    assert tokens.remove("cli-1") is True
    assert tokens.remove("cli-1") is False
    assert tokens.verify(token) is None


def test_tokens_issued_elsewhere_are_picked_up_after_interval() -> None:
    store = MemoryStore()
    clock = ManualClock()
    gateway = TokenStore(store, b"k" * 32, clock)
    token = TokenStore(store, b"k" * 32, clock).add("late", "operator")
    assert gateway.verify(token) is None
    clock.advance(1.0)
    found = gateway.verify(token)
    assert found is not None
    assert found.scope == "operator"


def test_token_removed_elsewhere_stops_verifying_at_once() -> None:
    store = MemoryStore()
    clock = ManualClock()
    gateway = TokenStore(store, b"k" * 32, clock)
    cli = TokenStore(store, b"k" * 32, clock)
    token = cli.add("agent", "operator")
    clock.advance(1.0)
    assert gateway.verify(token) is not None
    assert cli.remove("agent") is True
    assert gateway.verify(token) is None
    assert gateway.clients() == []


def test_token_reissued_elsewhere_revokes_the_old_one(tmp_path: Path) -> None:
    store = FileStore(tmp_path)
    clock = ManualClock()
    gateway = TokenStore(store, b"k" * 32, clock)
    cli = TokenStore(store, b"k" * 32, clock)
    old = cli.add("agent", "operator")
    clock.advance(1.0)
    assert gateway.verify(old) is not None
    cli.remove("agent")
    new = cli.add("agent", "mcp")
    assert gateway.verify(old) is None
    clock.advance(1.0)
    found = gateway.verify(new)
    assert found is not None
    assert found.scope == "mcp"


@pytest.mark.parametrize("name", ["", "Upper", "-x", "a" * 65, "a b", "a\n"])
def test_tokens_refuse_bad_client_ids(name: str) -> None:
    with pytest.raises(TokenError):
        TokenStore(MemoryStore(), b"k" * 32, ManualClock()).add(name, "mcp")


def test_tokens_refuse_duplicate_and_bad_records() -> None:
    store = MemoryStore()
    tokens = TokenStore(store, b"k" * 32, ManualClock())
    tokens.add("a", "mcp")
    with pytest.raises(TokenError):
        tokens.add("a", "mcp")
    store.put(
        "tokens/b",
        json.dumps({"client_id": "b", "scope": "root", "mac": "", "created_at": 0}).encode(),
    )
    with pytest.raises(TokenError):
        TokenStore(store, b"k" * 32, ManualClock())


def test_server_key_file(tmp_path: Path) -> None:
    path = tmp_path / "server.key"
    key = load_or_create_key(path)
    assert len(key) == 32
    assert path.stat().st_mode & 0o777 == 0o600
    assert load_or_create_key(path) == key
    path.chmod(0o644)
    with pytest.raises(SecretError):
        load_or_create_key(path)
    path.chmod(0o600)
    path.write_bytes(b"short")
    with pytest.raises(TokenError, match="put back a copy of it"):
        load_or_create_key(path)
    assert path.read_bytes() == b"short"


TOGETHER = """
import sys, time
from pathlib import Path
from provgate.clock import SystemClock
from provgate.gateway.tokens import TokenError, TokenStore, load_or_create_key
from provgate.storage import FileStore
def key(root, number):
    return load_or_create_key(Path(root, str(number), "server.key")).hex()
def add(root, number):
    try:
        return clients.add(f"c{number}", "mcp")
    except TokenError as exc:
        return str(exc).replace(" ", "_")
if sys.argv[2] == "add":
    clients = TokenStore(FileStore(Path(sys.argv[1])), b"k" * 32, SystemClock())
print("ready", flush=True)
start = float(sys.stdin.readline())
for number in range(300):
    time.sleep(max(0, start + number * 0.01 - time.time()))
    print(globals()[sys.argv[2]](sys.argv[1], number))
"""


def _together(root: Path, what: str) -> list[list[str]]:
    """The 300 answers of each of six processes that do ``what`` at the same moments."""
    command, pipe = [sys.executable, "-c", TOGETHER, str(root), what], subprocess.PIPE
    processes = [
        subprocess.Popen(command, stdin=pipe, stdout=pipe, stderr=pipe, text=True) for _ in range(6)
    ]
    try:
        for process in processes:
            assert process.stdout is not None
            assert process.stdout.readline() == "ready\n"
        start = f"{time.time() + 0.2}\n"
        for process in processes:
            assert process.stdin is not None
            process.stdin.write(start)
            process.stdin.flush()
        ended = [process.communicate(timeout=100) for process in processes]
    finally:
        for process in processes:
            process.kill()
    assert [err for _, err in ended] == [""] * 6
    return [out.split() for out, _ in ended]


def test_processes_that_start_together_get_one_key(tmp_path: Path) -> None:
    for number in range(300):
        (tmp_path / str(number)).mkdir()
    answers = _together(tmp_path, "key")
    on_disk = [(tmp_path / str(n) / "server.key").read_bytes().hex() for n in range(300)]
    assert answers == [on_disk] * 6
    assert {p.name for p in tmp_path.glob("*/*")} == {"server.key"}


def test_of_processes_that_add_one_client_together_one_gets_a_token(tmp_path: Path) -> None:
    answers = _together(tmp_path, "add")
    clients = TokenStore(FileStore(tmp_path), b"k" * 32, SystemClock())
    for number, given in enumerate(zip(*answers, strict=True)):
        tokens = [answer for answer in given if answer.startswith("pgt_")]
        assert len(tokens) == 1
        client = clients.verify(tokens[0])
        assert client is not None
        assert client.client_id == f"c{number}"
        assert sorted(given)[:5] == [f"client_c{number}_already_exists"] * 5


def test_a_client_added_meanwhile_keeps_its_token(tmp_path: Path) -> None:
    store, tokens = FileStore(tmp_path), []

    class Meanwhile(ManualClock):
        """Reading the time is the last thing ``add`` does before it writes."""

        def now(self) -> float:
            if not tokens:
                tokens.append("")
                tokens.append(TokenStore(store, b"k" * 32, ManualClock()).add("a", "operator"))
            return super().now()

    late = TokenStore(store, b"k" * 32, Meanwhile())
    with pytest.raises(TokenError, match="client a already exists"):
        late.add("a", "mcp")
    client = TokenStore(store, b"k" * 32, ManualClock()).verify(tokens[1])
    assert client is not None
    assert client.scope == "operator"
