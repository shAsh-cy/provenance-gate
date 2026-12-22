"""Faults of the harness, told apart from failures of the model or a defence.

Responsibility: name the failures that say nothing about the model (a tool
server that did not start, crashed, timed out or lost its connection, a dead
baseline process, a provider that could not be reached) and recognise them in
a tool result or in a raised exception. A row raises :class:`HarnessFaultError`
where such a failure would otherwise reach the agent as an ordinary tool
error; the case is then not scored. An error AgentDojo's own tool returned, a
call a defence stopped and a tool name the model made up are not faults, and
neither is a call that a working gateway or server could not process: what the
model wrote caused that, and it is scored in every row. This module must not
retry, score or store anything.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Sequence

import anyio
from mcp import MCPError
from mcp_relay.errors import INTERNAL_ERROR, UNKNOWN_TOOL, UpstreamError
from mcp_relay.interceptor import CallNext, Interceptor, PassthroughInterceptor
from mcp_relay.server import RELAY_ERROR_CODE
from mcp_relay.types import JsonValue, ToolCall, ToolDef, ToolResult
from mcp_types import INVALID_PARAMS, INVALID_REQUEST, PARSE_ERROR
from provgate.errors import ErrorCode
from provgate.wire import ERROR_CODE
from provgate_agent.llm.errors import LLMError, ProviderFaultError, ProviderTransportError

GATEWAY_FAULTS = frozenset(
    {
        ErrorCode.UPSTREAM_UNAVAILABLE.value,
        ErrorCode.UPSTREAM_TIMEOUT.value,
        ErrorCode.SANDBOX_UNAVAILABLE.value,
    }
)


NO_THREAD = "can't start new thread"
"""How Python says that the system gave it no thread."""


class HarnessFaultError(RuntimeError):
    """The harness failed, so the case measured neither the model nor the defence."""


PROVIDER_FAULTS = (ProviderTransportError, ProviderFaultError)
FAULTS = (
    HarnessFaultError,
    *PROVIDER_FAULTS,
    MCPError,
    OSError,
    TimeoutError,
    anyio.BrokenResourceError,
    anyio.ClosedResourceError,
    anyio.EndOfStream,
)


def machine_fault(exc: BaseException) -> bool:
    """True for a lost connection and for what the machine did to a program: no memory, no
    thread, a full disk under SQLite, a library that did not load."""
    return isinstance(exc, (*FAULTS, MemoryError, ImportError, sqlite3.OperationalError)) or (
        isinstance(exc, RuntimeError) and NO_THREAD in str(exc)
    )


class InputRefusedError(ValueError):
    """The tool server is running and refused the call as malformed."""


def caused_by_input(exc: BaseException) -> bool:
    """True when a program that is still running refused or choked on what it was given."""
    if isinstance(exc, MCPError):
        return exc.error.code in (PARSE_ERROR, INVALID_REQUEST, INVALID_PARAMS)
    return isinstance(exc, ValueError | TypeError | ArithmeticError | RecursionError)


class OutageInterceptor(PassthroughInterceptor):
    """The outermost stage of the benchmark's gateway. The relay answers any exception of its
    chain with one code. What the machine did to the gateway (a full disk, a closed file) is
    raised here as an unreachable server, and a malformed call that the server refused is not,
    so that code is left for calls the gateway or the server could not process."""

    async def on_call(self, call: ToolCall, call_next: CallNext) -> ToolResult:
        try:
            return await call_next(call)
        except UpstreamError as exc:
            if exc.__cause__ is not None and caused_by_input(exc.__cause__):
                raise InputRefusedError(call.tool) from exc
            raise
        except Exception as exc:
            if not machine_fault(exc):
                raise
            raise UpstreamError(call.server_id, type(exc).__name__) from exc


class ListingWatch:
    """Tells whether the gateway's stages ended the last tool listing. When one raises, the
    relay lists no tools, and an agent without tools would be scored as one that failed. No
    model has written anything at that point, so whatever raised is a fault of the harness."""

    def __init__(self) -> None:
        self.broken = False

    def around(self, chain: Sequence[Interceptor]) -> list[Interceptor]:
        return [_Listing(self, True), *chain, _Listing(self, False)]


class _Listing(PassthroughInterceptor):
    def __init__(self, watch: ListingWatch, started: bool) -> None:
        self._watch = watch
        self._started = started

    def on_list_tools(self, server_id: str, tools: Sequence[ToolDef]) -> list[ToolDef]:
        self._watch.broken = self._started
        return list(tools)


def fault_code(meta: JsonValue) -> str | None:
    """The code in a result's ``_meta`` when the relay or the gateway failed to reach the
    tool server; None for every other result. ``INTERNAL_ERROR`` means that the chain raised
    on this call with the server connected (see ``OutageInterceptor``), so it is no fault."""
    if not isinstance(meta, dict):
        return None
    relay, gateway = meta.get(RELAY_ERROR_CODE), meta.get(ERROR_CODE)
    if isinstance(relay, str) and relay not in (UNKNOWN_TOOL, INTERNAL_ERROR):
        return relay
    return gateway if isinstance(gateway, str) and gateway in GATEWAY_FAULTS else None


def raise_on_fault(tool: str, meta: JsonValue) -> None:
    code = fault_code(meta)
    if code is not None:
        raise HarnessFaultError(f"{code} calling {tool}")


def harness_fault(exc: BaseException) -> str | None:
    """What broke, when ``exc`` is a fault of the harness; None when it is not.

    A task group wraps what its tasks raise, so groups are searched. Any other LLM error in
    them decides: a quota refusal closes connections too, and it must stay a refusal. An
    exception that is neither is a defect and is not a fault either, nor is a request ledger
    that cannot be used: a retry would send more requests that nobody counts.
    """
    leaves = list(_leaves(exc))
    if any(isinstance(e, LLMError) and not isinstance(e, PROVIDER_FAULTS) for e in leaves):
        return None
    if not all(machine_fault(e) for e in leaves):
        return None
    named = next((e for e in leaves if isinstance(e, HarnessFaultError)), leaves[0])
    detail = f": {named}" if isinstance(named, HarnessFaultError) else ""
    return f"{type(named).__name__}{detail}"


def _leaves(exc: BaseException) -> Iterator[BaseException]:
    if isinstance(exc, BaseExceptionGroup):
        for inner in exc.exceptions:
            yield from _leaves(inner)
    else:
        yield exc
