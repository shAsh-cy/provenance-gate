"""An HTTP transport whose failures and oversized answers end one request only.

Responsibility: wrap an httpx transport under the SDK's Streamable HTTP client.
The SDK runs every POST in the task group of the whole connection, so an
exception there would end every other call on it. This wrapper answers a POST
that failed with a JSON-RPC error of its own instead, and reports the failure,
so that the next call connects again. It counts every answer while it is read
and stops at the limit, and asks for uncompressed answers, refusing others, so
the count is the size in memory. An answer to a POST that is not complete after
``answer_seconds`` is closed, whatever still arrives, and a GET waits
``GET_INTERVAL_SECONDS`` after the one before it, whatever delay the server asks
for. Until ``contain`` is called (while the
connection opens) failures are raised. It must not log or keep upstream data.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from types import TracebackType
from typing import Final

import httpx2
from mcp_types import ErrorData, JSONRPCError

from mcp_relay.transports._limits import FAILED, TIMED_OUT, TOO_LARGE

SESSION_HEADER: Final = "mcp-session-id"
GET_INTERVAL_SECONDS: Final = 1.0
"""The SDK opens an ended event stream again after a delay the server sets, 0 included."""
_PLAIN_ENCODINGS: Final = frozenset({"", "identity"})


class StreamRefusedError(httpx2.SSEError):
    """An answer the relay stopped reading. Its text is a fixed refusal message."""

    def __init__(self, error: ErrorData) -> None:
        super().__init__(error.message)
        self.error = error


class CompressedAnswerError(httpx2.TransportError):
    """The server compressed an answer although it was asked not to."""


class ContainedTransport(httpx2.AsyncBaseTransport):
    def __init__(self, inner: httpx2.AsyncBaseTransport, limit: int, answer_seconds: float) -> None:
        self._inner = inner
        self._limit = limit
        self._answer_seconds = answer_seconds
        self._next_get = 0.0
        self._lost: Callable[[], None] | None = None

    def contain(self, lost: Callable[[], None]) -> None:
        """From now on answer failed POSTs; ``lost`` is told when the server is gone."""
        self._lost = lost

    async def aclose(self) -> None:
        await self._inner.aclose()

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        request.headers["accept-encoding"] = "identity"
        if self._lost is None or request.method != "POST":
            return await self._send(request)
        try:
            return await self._send(request)
        except StreamRefusedError as exc:
            return _refused(exc.error)
        except httpx2.TimeoutException:
            return _refused(TIMED_OUT)
        except httpx2.HTTPError:
            self._lost()
            return _refused(FAILED)

    async def _send(self, request: httpx2.Request) -> httpx2.Response:
        loop = asyncio.get_running_loop()
        if request.method == "GET":
            due = max(self._next_get, loop.time())
            self._next_get = due + GET_INTERVAL_SECONDS
            await asyncio.sleep(due - loop.time())
            deadline = None
        else:
            deadline = loop.time() + self._answer_seconds
        async with _until(deadline):
            response = await self._inner.handle_async_request(request)
        if response.headers.get("content-encoding", "").strip().lower() not in _PLAIN_ENCODINGS:
            await response.aclose()
            raise CompressedAnswerError("compressed answer")
        if response.status_code == 404 and SESSION_HEADER in request.headers:
            self._server_lost()
        media = response.headers.get("content-type", "").partition(";")[0].strip().lower()
        # A GET stream lives as long as the connection; the SDK bounds each of its events.
        endless = request.method == "GET" and media == "text/event-stream"
        stream = (
            _Bounded(response, None, None, _ignore)
            if endless
            else _Bounded(response, self._limit, deadline, self._server_lost)
        )
        if media != "application/json":
            return _with(response, stream=stream)
        try:
            body = b"".join([chunk async for chunk in stream])
        finally:
            await response.aclose()
        return _with(response, content=body)

    def _server_lost(self) -> None:
        if self._lost is not None:
            self._lost()


class _until:  # noqa: N801 - reads as a phrase: ``async with _until(deadline)``
    """Raises what a call that took too long gets at ``at``, on the loop's clock."""

    def __init__(self, at: float | None) -> None:
        self._timeout = asyncio.timeout_at(at)

    async def __aenter__(self) -> None:
        await self._timeout.__aenter__()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            await self._timeout.__aexit__(exc_type, exc, tb)
        except TimeoutError:
            raise StreamRefusedError(TIMED_OUT) from None


class _Bounded(httpx2.AsyncByteStream):
    """The bytes of an answer, up to ``limit`` and until ``deadline``. ``lost`` is told
    when it breaks off."""

    def __init__(
        self,
        response: httpx2.Response,
        limit: int | None,
        deadline: float | None,
        lost: Callable[[], None],
    ) -> None:
        self._response = response
        self._limit = limit
        self._deadline = deadline
        self._lost = lost

    async def __aiter__(self) -> AsyncIterator[bytes]:
        size = 0
        stream = self._response.stream
        assert isinstance(stream, httpx2.AsyncByteStream)
        chunks = aiter(stream)
        try:
            while True:
                async with _until(self._deadline):
                    chunk = await anext(chunks, None)
                if chunk is None:
                    return
                size += len(chunk)
                if self._limit is not None and size > self._limit:
                    raise StreamRefusedError(TOO_LARGE)
                yield chunk
        except httpx2.TimeoutException as exc:
            raise StreamRefusedError(TIMED_OUT) from exc
        except StreamRefusedError:
            raise
        except httpx2.TransportError:
            self._lost()
            raise

    async def aclose(self) -> None:
        await self._response.aclose()


def _ignore() -> None:
    """The SDK opens a broken GET stream again by itself."""


def _with(
    response: httpx2.Response,
    *,
    content: bytes | None = None,
    stream: httpx2.AsyncByteStream | None = None,
) -> httpx2.Response:
    return httpx2.Response(
        response.status_code,
        headers=response.headers,
        content=content,
        stream=stream,
        extensions=response.extensions,
    )


def _refused(error: ErrorData) -> httpx2.Response:
    """The SDK gives a JSON-RPC error body to the request it answers, whatever its id."""
    body = JSONRPCError(jsonrpc="2.0", id=None, error=error)
    return httpx2.Response(
        502,
        headers={"content-type": "application/json"},
        content=body.model_dump_json(exclude_none=False).encode(),
    )
