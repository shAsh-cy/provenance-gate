"""Child-process transport for stdio servers, with an inherited spec pipe.

Responsibility: spawn a server process in its own session with an exact
environment, optionally hand it bytes through an inherited pipe (the sandbox
spec), bridge its stdin and stdout to the SDK's message streams one JSON line
at a time within a size bound, pass each stderr line to a sink, and on exit
close stdin, wait, then terminate and kill the process group. The SDK's
``stdio_client`` cannot pass file descriptors, hence this module. It must not
parse anything on stderr itself and must not log stderr text.
"""

from __future__ import annotations

import contextlib
import os
import signal
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Final

import anyio
import anyio.to_thread
import mcp_types
from anyio.abc import ByteReceiveStream, Process
from anyio.streams.buffered import BufferedByteReceiveStream
from anyio.streams.memory import MemoryObjectReceiveStream, MemoryObjectSendStream
from mcp.client import Transport
from mcp.shared.message import SessionMessage

MAX_LINE_BYTES: Final = 32 * 1024 * 1024
"""Longest JSON-RPC message accepted from a server's stdout."""
MAX_STDERR_LINE_BYTES: Final = 64 * 1024
EXIT_GRACE_SECONDS: Final = 2.0
TERM_GRACE_SECONDS: Final = 2.0

type StderrSink = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class ProcessLaunch:
    """How to start the server. ``payload`` is written to an inherited pipe if set."""

    argv: tuple[str, ...]
    env: Mapping[str, str]
    cwd: str | None = None
    payload: bytes | None = None
    payload_fd_slot: int = field(default=-1)
    """Index in ``argv`` whose value is replaced by the inherited fd number."""


def process_transport(launch: ProcessLaunch, sink: StderrSink) -> Transport:
    """An SDK ``Transport`` that runs ``launch`` and forwards stderr lines to ``sink``."""
    return _spawn(launch, sink)


@asynccontextmanager
async def _spawn(
    launch: ProcessLaunch, sink: StderrSink
) -> AsyncIterator[
    tuple[
        MemoryObjectReceiveStream[SessionMessage | Exception],
        MemoryObjectSendStream[SessionMessage],
    ]
]:
    process, payload_fd = await _start(launch)
    read_writer, read_stream = anyio.create_memory_object_stream[SessionMessage | Exception](0)
    write_stream, write_reader = anyio.create_memory_object_stream[SessionMessage](0)
    async with anyio.create_task_group() as tg:
        if payload_fd is not None and launch.payload is not None:
            tg.start_soon(_write_payload, payload_fd, launch.payload)
        tg.start_soon(_pump_stdout, process, read_writer)
        tg.start_soon(_pump_stdin, process, write_reader)
        tg.start_soon(_pump_stderr, process, sink)
        try:
            yield read_stream, write_stream
        finally:
            with anyio.CancelScope(shield=True):
                await _stop(process)
                for stream in (read_stream, write_stream):
                    await stream.aclose()
            tg.cancel_scope.cancel()


async def _start(launch: ProcessLaunch) -> tuple[Process, int | None]:
    argv = list(launch.argv)
    if launch.payload is None:
        return await _open(argv, launch, ()), None
    read_fd, write_fd = os.pipe()
    try:
        if launch.payload_fd_slot >= 0:
            argv[launch.payload_fd_slot] = str(read_fd)
        process = await _open(argv, launch, (read_fd,))
    except BaseException:
        os.close(write_fd)
        raise
    finally:
        os.close(read_fd)
    return process, write_fd


async def _open(argv: list[str], launch: ProcessLaunch, pass_fds: Sequence[int]) -> Process:
    return await anyio.open_process(
        argv,
        env=dict(launch.env),
        cwd=launch.cwd,
        start_new_session=True,
        pass_fds=pass_fds,
    )


async def _write_payload(fd: int, payload: bytes) -> None:
    def write_all() -> None:
        try:
            view = memoryview(payload)
            while view:
                view = view[os.write(fd, view) :]
        except BrokenPipeError:
            pass  # the child exited before reading; its exit status says why
        finally:
            os.close(fd)

    await anyio.to_thread.run_sync(write_all)


async def _lines(stream: ByteReceiveStream, limit: int) -> AsyncIterator[bytes]:
    buffered = BufferedByteReceiveStream(stream)
    with contextlib.suppress(anyio.EndOfStream, anyio.IncompleteRead, anyio.ClosedResourceError):
        while True:
            yield await buffered.receive_until(b"\n", limit)


def _parse(line: bytes) -> SessionMessage | Exception:
    try:
        return SessionMessage(mcp_types.jsonrpc_message_adapter.validate_json(line, by_name=False))
    except ValueError as exc:
        return exc


async def _pump_stdout(
    process: Process, out: MemoryObjectSendStream[SessionMessage | Exception]
) -> None:
    assert process.stdout is not None
    async with out:
        try:
            async for line in _lines(process.stdout, MAX_LINE_BYTES):
                if line.strip():
                    await out.send(_parse(line))
        except (anyio.BrokenResourceError, anyio.ClosedResourceError, anyio.DelimiterNotFound):
            return


async def _pump_stdin(process: Process, source: MemoryObjectReceiveStream[SessionMessage]) -> None:
    assert process.stdin is not None
    async with source:
        try:
            async for message in source:
                data = message.message.model_dump_json(by_alias=True, exclude_unset=True)
                await process.stdin.send(data.encode("utf-8") + b"\n")
        except (anyio.BrokenResourceError, anyio.ClosedResourceError, OSError):
            return


async def _pump_stderr(process: Process, sink: StderrSink) -> None:
    assert process.stderr is not None
    with contextlib.suppress(anyio.DelimiterNotFound, anyio.BrokenResourceError):
        async for line in _lines(process.stderr, MAX_STDERR_LINE_BYTES):
            sink(line.decode("utf-8", errors="replace"))


async def _stop(process: Process) -> None:
    if process.stdin is not None:
        with contextlib.suppress(OSError, anyio.BrokenResourceError, anyio.ClosedResourceError):
            await process.stdin.aclose()
    for sig, grace in ((None, EXIT_GRACE_SECONDS), (signal.SIGTERM, TERM_GRACE_SECONDS)):
        if sig is not None:
            _signal_group(process.pid, sig)
        with anyio.move_on_after(grace):
            await process.wait()
            return
    _signal_group(process.pid, signal.SIGKILL)
    with anyio.move_on_after(TERM_GRACE_SECONDS):
        await process.wait()


def _signal_group(pid: int, sig: signal.Signals) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, sig)
