"""Streamable HTTP upstream.

Responsibility: connect an SDK ``Client`` to a Streamable HTTP endpoint with
fixed request headers and a timeout. For ``https`` URLs it records the SHA-256
fingerprint of the server's leaf certificate on a probe connection that sends
nothing, for ``identity()``. Every TLS connection the HTTP client opens,
including the opening one, is then checked after its handshake and before any
request byte is written: against the approved fingerprint when the caller
supplies one (the pinned certificate), otherwise, when no pin is approved at
all (initial contact), against the probed one. A connection that presents
another certificate is closed, so credentials in the headers only ever reach
the approved certificate (threat T11, ADR 0061). When the probe already sees
another certificate than the approved one, or the approved pin names no
certificate (it was approved for a plain ``http`` URL), the client is not
built at all. Plain ``http`` URLs are refused unless the host is a
loopback address. Header values are credentials: they are never logged and
never appear in ``identity()``. Once connected, a failed or oversized answer
ends its own call only (``_contained``). It must not follow redirects off the
endpoint's origin (the SDK enforces this).
"""

from __future__ import annotations

import hashlib
import ipaddress
import socket
import ssl
import threading
from asyncio import get_running_loop, wrap_future
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import Future
from contextlib import AsyncExitStack
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpcore2
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from mcp_relay.transports._client import DEFAULT_TIMEOUT_SECONDS, ClientUpstream
from mcp_relay.transports._connection import Connection
from mcp_relay.transports._contained import ContainedTransport
from mcp_relay.transports._limits import MAX_ANSWER_BYTES
from mcp_relay.upstream import UpstreamIdentity

HTTPS_DEFAULT_PORT = 443
READ_MARGIN_SECONDS = 5.0
"""How much later than the relay the HTTP client times out. The relay's timeout
ends the call; the HTTP client's only frees a request the relay has given up. It
bounds each read and, for a POST, also the whole answer."""


class InsecureUrlError(ValueError):
    """An upstream URL is plain ``http`` to a host that is not a loopback address."""


class CertificateMismatchError(httpcore2.ConnectError):
    """A TLS connection presented a certificate other than the pinned one."""


def is_loopback_host(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_url(url: str) -> None:
    """Refuse a URL that would send credentials and results in clear text off this host."""
    parts = urlsplit(url)
    if parts.scheme == "https":
        return
    if parts.scheme != "http":
        raise InsecureUrlError(f"unsupported URL scheme {parts.scheme!r}")
    if not is_loopback_host(parts.hostname or ""):
        raise InsecureUrlError("plain http is allowed to loopback hosts only; use https")


def leaf_certificate_sha256(url: str, context: ssl.SSLContext, timeout_seconds: float) -> str:
    """SHA-256 (hex) of the DER leaf certificate the server at ``url`` presents."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    port = parts.port or HTTPS_DEFAULT_PORT
    with (
        socket.create_connection((host, port), timeout=timeout_seconds) as raw,
        context.wrap_socket(raw, server_hostname=host) as tls,
    ):
        der = tls.getpeercert(binary_form=True)
    if der is None:
        raise ssl.SSLError("server presented no certificate")
    return hashlib.sha256(der).hexdigest()


async def _probe(url: str, context: ssl.SSLContext, timeout_seconds: float) -> str:
    """``leaf_certificate_sha256`` on a thread of its own. Cancelling the caller ends the
    wait at once, and the thread does not keep the process from ending."""
    done: Future[str] = Future()

    def run() -> None:
        try:
            done.set_result(leaf_certificate_sha256(url, context, timeout_seconds))
        except BaseException as exc:
            done.set_exception(exc)

    done.set_running_or_notify_cancel()  # from here on a cancelled caller leaves it alone
    threading.Thread(target=run, name="mcp-relay-probe", daemon=True).start()
    return await wrap_future(done, loop=get_running_loop())


def _fingerprint(stream: httpcore2.AsyncNetworkStream) -> str | None:
    ssl_object = stream.get_extra_info("ssl_object")
    if not isinstance(ssl_object, ssl.SSLObject | ssl.SSLSocket):
        return None
    der = ssl_object.getpeercert(binary_form=True)
    return None if der is None else hashlib.sha256(der).hexdigest()


class _PinnedStream(httpcore2.AsyncNetworkStream):
    """A network stream whose TLS upgrade must present the pinned certificate."""

    def __init__(self, inner: httpcore2.AsyncNetworkStream, fingerprint: str) -> None:
        self._inner = inner
        self._fingerprint = fingerprint

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return await self._inner.read(max_bytes, timeout)

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        await self._inner.write(buffer, timeout)

    async def aclose(self) -> None:
        await self._inner.aclose()

    def get_extra_info(self, info: str) -> object:
        return self._inner.get_extra_info(info)

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        tls = await self._inner.start_tls(ssl_context, server_hostname, timeout)
        if _fingerprint(tls) != self._fingerprint:
            await tls.aclose()
            raise CertificateMismatchError("upstream certificate does not match the pinned one")
        return tls


class PinnedBackend(httpcore2.AsyncNetworkBackend):
    """Opens TCP connections whose TLS upgrade is checked against ``fingerprint``."""

    def __init__(self, fingerprint: str) -> None:
        self._inner = httpcore2.AutoBackend()
        self._fingerprint = fingerprint

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore2.SOCKET_OPTION] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        stream = await self._inner.connect_tcp(host, port, timeout, local_address, socket_options)
        return _PinnedStream(stream, self._fingerprint)

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[httpcore2.SOCKET_OPTION] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        stream = await self._inner.connect_unix_socket(path, timeout, socket_options)
        return _PinnedStream(stream, self._fingerprint)

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def pinned_transport(context: ssl.SSLContext, fingerprint: str) -> httpx2.AsyncHTTPTransport:
    """An httpx transport whose every TLS connection must present ``fingerprint``.

    httpx2 has no public hook for the network backend, so the transport's
    connection pool is replaced with one built on :class:`PinnedBackend`; a
    test fails if httpx2 renames the attribute.
    """
    transport = httpx2.AsyncHTTPTransport(verify=context, trust_env=False)
    if not hasattr(transport, "_pool"):  # pragma: no cover - httpx2 changed shape
        raise RuntimeError("httpx2 transport has no connection pool to pin")
    transport._pool = httpcore2.AsyncConnectionPool(
        ssl_context=context,
        max_connections=100,
        max_keepalive_connections=20,
        keepalive_expiry=5.0,
        network_backend=PinnedBackend(fingerprint),
    )
    return transport


@dataclass(frozen=True, slots=True)
class ApprovedPin:
    """The certificate an approved pin names: the SHA-256 (hex) of its leaf
    certificate, or None when the approved identity names none."""

    tls_fingerprint_sha256: str | None


type ApprovedFingerprint = Callable[[], ApprovedPin | None]
"""The approved pin's certificate, or None when no pin is approved (initial contact)."""


def _none() -> ApprovedPin | None:
    return None


def expected_certificate(approved: ApprovedPin | None, probed: str) -> str:
    """The certificate every connection must present. Raises
    CertificateMismatchError when the probe saw another one, or when a pin is
    approved but names no certificate: credentials then wait for re-approval."""
    if approved is None:
        return probed
    if approved.tls_fingerprint_sha256 is None:
        raise CertificateMismatchError("the approved pin names no certificate")
    if approved.tls_fingerprint_sha256 != probed:
        raise CertificateMismatchError("upstream certificate is not the approved one")
    return approved.tls_fingerprint_sha256


class HttpUpstream(ClientUpstream):
    """A Streamable HTTP server at ``url``.

    ``approved_fingerprint`` is read on each connect; when it names a
    certificate, every TLS connection must present exactly that one.
    """

    def __init__(
        self,
        server_id: str,
        url: str,
        headers: Mapping[str, str] | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        ssl_context: ssl.SSLContext | None = None,
        *,
        approved_fingerprint: ApprovedFingerprint = _none,
    ) -> None:
        check_url(url)
        super().__init__(server_id, timeout_seconds)
        self._url = url
        self._headers = dict(headers or {})
        self._ssl_context = ssl_context
        self._approved = approved_fingerprint
        self._fingerprint: str | None = None

    def identity(self) -> UpstreamIdentity:
        return UpstreamIdentity(
            kind="http", url=self._url, tls_fingerprint_sha256=self._fingerprint
        )

    async def _open(self, stack: AsyncExitStack, connection: Connection) -> Client:
        inner = httpx2.AsyncHTTPTransport(trust_env=False)
        if urlsplit(self._url).scheme == "https":
            context = self._ssl_context or ssl.create_default_context()
            probed = await _probe(self._url, context, self._timeout)
            self._fingerprint = probed
            expected = expected_certificate(self._approved(), probed)
            inner = pinned_transport(context, expected)
        give_up = self._timeout + READ_MARGIN_SECONDS
        contained = ContainedTransport(inner, MAX_ANSWER_BYTES, give_up)
        http = await stack.enter_async_context(
            httpx2.AsyncClient(
                headers=self._headers,
                timeout=httpx2.Timeout(give_up),
                transport=contained,
                trust_env=False,
            )
        )
        transport = streamable_http_client(
            self._url, http_client=http, max_sse_event_size=MAX_ANSWER_BYTES
        )
        client = await stack.enter_async_context(self.client(transport))
        contained.contain(connection.retire)
        return client
