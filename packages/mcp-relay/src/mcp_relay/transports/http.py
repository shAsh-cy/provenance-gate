"""Streamable HTTP upstream.

Responsibility: connect an SDK ``Client`` to a Streamable HTTP endpoint with
fixed request headers and a timeout, and for ``https`` URLs record the SHA-256
fingerprint of the server's leaf certificate at connect time so a pin can
notice a changed certificate (threat T11). Header values are credentials:
they are never logged and never appear in ``identity()``. It must not follow
redirects off the endpoint's origin (the SDK enforces this).
"""

from __future__ import annotations

import hashlib
import socket
import ssl
from collections.abc import Mapping
from contextlib import AsyncExitStack
from urllib.parse import urlsplit

import anyio.to_thread
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from mcp_relay.transports._client import DEFAULT_TIMEOUT_SECONDS, ClientUpstream
from mcp_relay.upstream import UpstreamIdentity

HTTPS_DEFAULT_PORT = 443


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


class HttpUpstream(ClientUpstream):
    """A Streamable HTTP server at ``url``."""

    def __init__(
        self,
        server_id: str,
        url: str,
        headers: Mapping[str, str] | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        super().__init__(server_id, timeout_seconds)
        self._url = url
        self._headers = dict(headers or {})
        self._ssl_context = ssl_context
        self._fingerprint: str | None = None

    def identity(self) -> UpstreamIdentity:
        return UpstreamIdentity(
            kind="http", url=self._url, tls_fingerprint_sha256=self._fingerprint
        )

    async def _open(self, stack: AsyncExitStack) -> Client:
        if urlsplit(self._url).scheme == "https":
            context = self._ssl_context or ssl.create_default_context()
            self._fingerprint = await anyio.to_thread.run_sync(
                leaf_certificate_sha256, self._url, context, self._timeout
            )
        http = await stack.enter_async_context(
            httpx2.AsyncClient(
                headers=self._headers,
                timeout=httpx2.Timeout(self._timeout),
                verify=self._ssl_context or True,
            )
        )
        transport = streamable_http_client(self._url, http_client=http)
        return await stack.enter_async_context(self.client(transport))
