"""The console's HTTP client for the gateway.

Responsibility: the four operator requests (event stream, pending approvals,
approve, deny) with the operator token, bounded in time and size, and their
outcomes as typed errors. Environment proxies, redirects, cookies and content
encodings are not used, so the token goes to the configured loopback address
and nowhere else. An answer that contains the token is refused. It must not
retry an approval, and must not put text from the gateway in an error.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Literal

import httpx

from provgate_console.contract import (
    Approvals,
    check_approval,
    check_approvals,
    dump,
    parse_object,
)
from provgate_console.errors import (
    ApprovalNotPendingError,
    GatewayAnswerError,
    GatewayError,
    GatewayUnreachableError,
    TokenRejectedError,
    UnknownApprovalError,
)
from provgate_console.link import GatewayAddress
from provgate_console.shapes import JsonObject
from provgate_console.token import OperatorToken

type Resolution = Literal["approve", "deny"]

CONNECT_SECONDS = 3.0
REQUEST_SECONDS = 10.0
# The gateway sends a heartbeat every 15 s; three missed ones mean it is gone.
SILENCE_SECONDS = 45.0
MAX_ANSWER_BYTES = 16 * 1024 * 1024
_REFUSALS: Mapping[int, type[GatewayError]] = {
    401: TokenRejectedError,
    403: TokenRejectedError,
}
_RESOLVE_REFUSALS: Mapping[int, type[GatewayError]] = {
    **_REFUSALS,
    404: UnknownApprovalError,
    409: ApprovalNotPendingError,
}


class GatewayClient:
    __slots__ = ("_http", "_max_answer", "_seconds", "_token")

    def __init__(
        self,
        address: GatewayAddress,
        token: OperatorToken,
        *,
        silence_seconds: float = SILENCE_SECONDS,
        request_seconds: float = REQUEST_SECONDS,
        max_answer_bytes: int = MAX_ANSWER_BYTES,
    ) -> None:
        # At debug level this library logs headers and quotes what a server sent, and a
        # hostile gateway could send the token back.
        logging.getLogger("httpcore").setLevel(logging.WARNING)
        self._token = token
        self._seconds = request_seconds
        self._max_answer = max_answer_bytes
        self._http = httpx.AsyncClient(
            base_url=address.url,
            headers={"accept-encoding": "identity", "user-agent": "provgate-console"},
            timeout=httpx.Timeout(silence_seconds, connect=CONNECT_SECONDS),
            trust_env=False,
            follow_redirects=False,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    def leaks_token(self, text: str) -> bool:
        return self._token.appears_in(text)

    @asynccontextmanager
    async def events(self) -> AsyncGenerator[AsyncIterator[bytes]]:
        """The raw bytes of ``GET /events``, once the gateway accepted the token."""
        async with self._send("GET", "/events") as response:
            _check_status(response.status_code, _REFUSALS)
            if not response.headers.get("content-type", "").startswith("text/event-stream"):
                raise GatewayAnswerError("the gateway sent no event stream")
            yield response.aiter_raw()

    async def approvals(self) -> Approvals:
        return check_approvals(await self._call("GET", "/approvals"))

    async def resolve(self, approval_id: str, resolution: Resolution) -> JsonObject:
        """Sent at most once: a lost answer is reported, never tried again."""
        path = f"/approvals/{approval_id}/{resolution}"
        return check_approval(await self._call("POST", path, _RESOLVE_REFUSALS))

    @asynccontextmanager
    async def _send(self, method: str, path: str) -> AsyncGenerator[httpx.Response]:
        headers = {"authorization": self._token.authorization()}
        answered = False
        try:
            async with self._http.stream(method, path, headers=headers) as response:
                answered = True
                yield response
        except httpx.ProtocolError:
            if answered:  # the connection was cut inside an answer
                raise GatewayUnreachableError("the gateway stopped answering") from None
            raise GatewayAnswerError("the answer is not HTTP") from None
        except httpx.RequestError:
            raise GatewayUnreachableError("the gateway did not answer") from None

    async def _call(
        self, method: str, path: str, refusals: Mapping[int, type[GatewayError]] = _REFUSALS
    ) -> JsonObject:
        try:
            async with asyncio.timeout(self._seconds), self._send(method, path) as response:
                _check_status(response.status_code, refusals)
                answer = parse_object(await self._read(response))
        except TimeoutError:
            raise GatewayUnreachableError("the gateway did not answer in time") from None
        if self.leaks_token(dump(answer)):
            raise GatewayAnswerError("the gateway sent an answer the console does not pass on")
        return answer

    async def _read(self, response: httpx.Response) -> bytes:
        body = bytearray()
        async for chunk in response.aiter_raw():
            body += chunk
            if len(body) > self._max_answer:
                raise GatewayAnswerError("the gateway sent an answer above the size limit")
        return bytes(body)


def _check_status(status: int, refusals: Mapping[int, type[GatewayError]]) -> None:
    refusal = refusals.get(status)
    if refusal is not None:
        raise refusal(f"the gateway answered {status}")
    if status != 200:
        raise GatewayAnswerError("the gateway answered with an error")
