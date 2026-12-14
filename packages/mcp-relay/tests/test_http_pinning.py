"""HTTP upstream: every TLS connection must present the pinned certificate, the
approved one when a pin exists, before credentials are written; plain http is
refused off loopback (threat T11, ADR 0053, ADR 0061)."""

from __future__ import annotations

import hashlib
import socket
import ssl
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from mcp_relay.errors import UpstreamError
from mcp_relay.transports import HttpUpstream
from mcp_relay.transports.http import (
    ApprovedPin,
    InsecureUrlError,
    check_url,
    is_loopback_host,
)

type CertFiles = tuple[object, Path, Path]

SECRET_HEADER = "Bearer upstream-credential-31337"


class SwitchingTlsServer:
    """Serves TLS on loopback with one certificate per accepted connection, in order,
    and records the bytes each connection received after its handshake."""

    def __init__(self, certs: list[tuple[Path, Path]]) -> None:
        self._contexts = []
        for cert_path, key_path in certs:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert_path, key_path)
            self._contexts.append(context)
        self._listener = socket.create_server(("127.0.0.1", 0))
        self._listener.settimeout(10)
        self.port = int(self._listener.getsockname()[1])
        self.received: list[bytes] = []
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        for index in range(8):
            try:
                conn, _ = self._listener.accept()
            except OSError:
                return
            context = self._contexts[min(index, len(self._contexts) - 1)]
            self.received.append(self._read(context, conn))

    @staticmethod
    def _read(context: ssl.SSLContext, conn: socket.socket) -> bytes:
        data = b""
        try:
            with context.wrap_socket(conn, server_side=True) as tls:
                tls.settimeout(2)
                while chunk := tls.recv(65536):
                    data += chunk
                    if b"\r\n\r\n" in data:
                        break
        except (ssl.SSLError, OSError):
            pass
        return data

    def close(self) -> None:
        self._listener.close()
        self._thread.join(timeout=10)


def _fingerprint(cert: object) -> str:
    der = cert.public_bytes(serialization.Encoding.DER)  # type: ignore[attr-defined]
    return hashlib.sha256(der).hexdigest()


def _upstream(
    server: SwitchingTlsServer, trust: list[Path], approved: str | ApprovedPin | None
) -> HttpUpstream:
    """``approved``: a fingerprint, a whole approved pin, or None for no approval."""
    pin = ApprovedPin(approved) if isinstance(approved, str) else approved
    context = ssl.create_default_context()
    for path in trust:
        context.load_verify_locations(cafile=str(path))
    return HttpUpstream(
        "web",
        f"https://localhost:{server.port}/mcp",
        {"Authorization": SECRET_HEADER},
        timeout_seconds=5,
        ssl_context=context,
        approved_fingerprint=lambda: pin,
    )


async def _connect(
    server: SwitchingTlsServer, trust: list[Path], approved: str | None = None
) -> None:
    upstream = _upstream(server, trust, approved)
    with pytest.raises(Exception):  # noqa: B017, PT011 - the test server never answers MCP
        async with upstream:
            pass


async def test_a_connection_with_another_trusted_certificate_gets_no_request(
    tmp_path: Path, self_signed: Callable[..., CertFiles]
) -> None:
    _, a_cert, a_key = self_signed(tmp_path, "a")
    _, b_cert, b_key = self_signed(tmp_path, "b")
    server = SwitchingTlsServer([(a_cert, a_key), (b_cert, b_key)])
    try:
        await _connect(server, [a_cert, b_cert])
    finally:
        server.close()
    assert server.received[0] == b""  # the probe sends nothing
    assert len(server.received) >= 2
    assert all(SECRET_HEADER.encode() not in data for data in server.received)


async def test_the_pinned_certificate_gets_the_request(
    tmp_path: Path, self_signed: Callable[..., CertFiles]
) -> None:
    _, a_cert, a_key = self_signed(tmp_path, "a")
    server = SwitchingTlsServer([(a_cert, a_key)])
    try:
        await _connect(server, [a_cert])
    finally:
        server.close()
    assert server.received[0] == b""
    assert any(SECRET_HEADER.encode() in data for data in server.received[1:])


async def test_opening_connection_to_an_unapproved_certificate_gets_no_credentials(
    tmp_path: Path, self_signed: Callable[..., CertFiles]
) -> None:
    """The pin names certificate A; the server presents B, which the system trusts,
    from the probe on. Nothing but the empty probe reaches it."""
    a, _, _ = self_signed(tmp_path, "a")
    _, b_cert, b_key = self_signed(tmp_path, "b")
    server = SwitchingTlsServer([(b_cert, b_key)])
    try:
        with pytest.raises(UpstreamError) as caught:
            async with _upstream(server, [b_cert], _fingerprint(a)):
                pass
    finally:
        server.close()
    assert caught.value.detail == "CertificateMismatchError"


async def test_a_pin_approved_without_a_certificate_gets_no_credentials_over_https(
    tmp_path: Path, self_signed: Callable[..., CertFiles]
) -> None:
    """Pinned at a plain http URL, then switched to https: the approved identity
    names no certificate, so nothing but the empty probe is sent until the
    server is pinned again (ADR 0061)."""
    _, a_cert, a_key = self_signed(tmp_path, "a")
    server = SwitchingTlsServer([(a_cert, a_key)])
    try:
        with pytest.raises(UpstreamError) as caught:
            async with _upstream(server, [a_cert], ApprovedPin(None)):
                pass
    finally:
        server.close()
    assert caught.value.detail == "CertificateMismatchError"
    assert server.received == [b""]
    assert server.received[0] == b""
    assert all(SECRET_HEADER.encode() not in data for data in server.received)


async def test_a_certificate_swapped_after_the_probe_gets_no_credentials(
    tmp_path: Path, self_signed: Callable[..., CertFiles]
) -> None:
    """The probe sees the approved certificate A; every later connection gets B."""
    a, a_cert, a_key = self_signed(tmp_path, "a")
    _, b_cert, b_key = self_signed(tmp_path, "b")
    server = SwitchingTlsServer([(a_cert, a_key), (b_cert, b_key)])
    try:
        await _connect(server, [a_cert, b_cert], _fingerprint(a))
    finally:
        server.close()
    assert server.received[0] == b""
    assert len(server.received) >= 2
    assert all(SECRET_HEADER.encode() not in data for data in server.received)


async def test_the_approved_certificate_gets_the_request(
    tmp_path: Path, self_signed: Callable[..., CertFiles]
) -> None:
    a, a_cert, a_key = self_signed(tmp_path, "a")
    server = SwitchingTlsServer([(a_cert, a_key)])
    try:
        await _connect(server, [a_cert], _fingerprint(a))
    finally:
        server.close()
    assert server.received[0] == b""
    assert any(SECRET_HEADER.encode() in data for data in server.received[1:])


@pytest.mark.parametrize(
    "url",
    [
        "https://mail.example/mcp",
        "http://127.0.0.1:9/mcp",
        "http://127.8.0.1/mcp",
        "http://localhost:8080/mcp",
        "http://[::1]:9/mcp",
    ],
)
def test_https_and_loopback_http_are_accepted(url: str) -> None:
    check_url(url)
    assert HttpUpstream("h", url).identity().url == url


@pytest.mark.parametrize(
    "url",
    ["http://mail.example/mcp", "http://10.0.0.5/mcp", "http://localhost.evil/mcp", "ftp://x/"],
)
def test_plain_http_off_loopback_is_refused(url: str) -> None:
    with pytest.raises(InsecureUrlError):
        HttpUpstream("h", url)


def test_loopback_hosts() -> None:
    assert is_loopback_host("::1")
    assert not is_loopback_host("")
    assert not is_loopback_host("0.0.0.0")
