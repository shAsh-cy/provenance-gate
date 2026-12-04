"""The relay over real transports: HTTP upstreams, TLS fingerprints, HTTP and stdio downstreams."""

import datetime
import hashlib
import socket
import ssl
import subprocess
import sys
import threading
from pathlib import Path

import anyio
import httpx2
import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from mcp import Client, StdioServerParameters
from mcp.client.streamable_http import streamable_http_client
from mcp_relay.errors import UpstreamError
from mcp_relay.interceptor import PassthroughInterceptor
from mcp_relay.registry import UpstreamRegistry
from mcp_relay.server import RelayServer
from mcp_relay.transports import HttpUpstream, StdioUpstream
from mcp_relay.transports.http import leaf_certificate_sha256
from starlette.middleware import Middleware
from starlette.responses import PlainTextResponse
from starlette.routing import Route

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

HERE = Path(__file__).resolve().parent


@pytest.fixture
def fetch_url(port, await_port):
    proc = subprocess.Popen(
        [sys.executable, "-m", "mcp_relay.testservers.fetch", "--http", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        await_port(port)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        proc.terminate()
        proc.wait(timeout=10)


async def test_http_upstream_lists_and_calls(fetch_url):
    async with HttpUpstream("web", fetch_url, {"X-Test": "1"}, timeout_seconds=20) as up:
        assert [t.name for t in await up.list_tools()] == ["fetch"]
        page = await up.call_tool("fetch", {"url": "https://weather.example/berlin"}, {})
        missing = await up.call_tool("fetch", {"url": "https://nowhere.example/"}, {})
        identity = up.identity()
    assert page.content[0]["text"].startswith("Berlin")
    assert missing.is_error
    assert identity.url == fetch_url
    assert identity.tls_fingerprint_sha256 is None


async def test_http_upstream_unreachable_is_typed(port):
    with pytest.raises(UpstreamError):
        async with HttpUpstream("web", f"http://127.0.0.1:{port}/mcp", timeout_seconds=3):
            pass


def self_signed(tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), False)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert, cert_path, key_path


def test_leaf_certificate_fingerprint(tmp_path):
    cert, cert_path, key_path = self_signed(tmp_path)
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(cert_path, key_path)
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]

    def serve_once():
        conn, _ = listener.accept()
        try:
            with server_ctx.wrap_socket(conn, server_side=True):
                pass
        except (ssl.SSLError, OSError):
            pass

    thread = threading.Thread(target=serve_once)
    thread.start()
    client_ctx = ssl.create_default_context(cafile=str(cert_path))
    try:
        got = leaf_certificate_sha256(f"https://localhost:{port}/mcp", client_ctx, 5)
    finally:
        thread.join(timeout=5)
        listener.close()
    assert got == hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()


class StampContext(PassthroughInterceptor):
    async def on_call(self, call, call_next):
        result = await call_next(call)
        return result.with_meta({"test/context": call.context_id})


class TagResponses:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def tagged(message):
            if message["type"] == "http.response.start":
                message["headers"] = [*message["headers"], (b"x-relay-test", b"1")]
            await send(message)

        await self.app(scope, receive, tagged)


def bearer_resolver(request):
    return "ctx-" + request.headers["authorization"].removeprefix("Bearer ")


async def events(request):
    return PlainTextResponse("events")


async def test_relay_over_http_to_stdio_and_http_upstreams(fetch_url, await_port, new_port):
    relay = RelayServer(
        UpstreamRegistry(
            [
                StdioUpstream(
                    "noop",
                    sys.executable,
                    ["-m", "mcp_relay.testservers.noop"],
                    env=(("PATH", "/usr/bin"),),
                    timeout_seconds=30,
                ),
                HttpUpstream("web", fetch_url, timeout_seconds=30),
            ]
        ),
        [StampContext()],
        bearer_resolver,
    )
    app = relay.http_app(routes=[Route("/events", events)], middleware=[Middleware(TagResponses)])
    port = new_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="on")
    )
    async with anyio.create_task_group() as tg:
        tg.start_soon(server.serve)
        await anyio.to_thread.run_sync(await_port, port)
        try:
            base = f"http://127.0.0.1:{port}"
            async with httpx2.AsyncClient() as http:
                extra = await http.get(base + "/events")
            assert extra.text == "events"
            assert extra.headers["x-relay-test"] == "1"
            for token in ("alpha", "beta"):
                headers = {"Authorization": f"Bearer {token}"}
                async with (
                    httpx2.AsyncClient(headers=headers) as h,
                    Client(
                        streamable_http_client(base + "/mcp", http_client=h), cache=None
                    ) as client,
                ):
                    tools = await client.list_tools()
                    assert [t.name for t in tools.tools] == ["fetch", "noop"]
                    ok = await client.call_tool("noop", {})
                    page = await client.call_tool(
                        "fetch", {"url": "https://news.example/today"}, meta={"trace": "x"}
                    )
                assert ok.content[0].text == "ok"
                assert ok.meta["test/context"] == f"ctx-{token}"
                assert "attacker@evil.example" in page.content[0].text
                assert page.meta["test/context"] == f"ctx-{token}"
        finally:
            server.should_exit = True
            tg.cancel_scope.deadline = anyio.current_time() + 15


async def test_relay_over_stdio(fetch_url):
    params = StdioServerParameters(
        command=sys.executable, args=[str(HERE / "relay_stdio_main.py"), fetch_url]
    )
    async with Client(params, cache=None, read_timeout_seconds=60) as client:
        tools = await client.list_tools()
        assert [t.name for t in tools.tools] == ["fetch", "noop"]
        ok = await client.call_tool("noop", {})
        again = await client.call_tool("noop", {})
        page = await client.call_tool("fetch", {"url": "https://docs.example/install"})
        unknown = await client.call_tool("nope", {})
    assert ok.content[0].text == "ok"
    assert ok.meta["test/context"] == again.meta["test/context"] == "stdio-context"
    assert page.content[0].text.startswith("Installation")
    assert unknown.is_error
    assert unknown.content[0].text.startswith("RELAY_UNKNOWN_TOOL")
