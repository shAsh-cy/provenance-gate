"""Child-process transport for stdio servers, with an inherited spec pipe.

Responsibility: spawn a server process in its own session with an exact
environment, optionally hand it bytes through an inherited pipe (the sandbox
spec), bridge its stdin and stdout to the SDK's message streams one JSON line
at a time within a size bound (an answer over it becomes an error for its call
only), pass each stderr line to a sink, and on exit
close stdin, wait, then terminate and kill the process group, which also ends
what a server that is gone has left running. ``end_processes`` does the same at
once and without the event loop, for a program that is about to end. The SDK's
``stdio_client`` cannot pass file descriptors, hence this module. It must not
parse anything on stderr itself and must not log stderr text.
"""

from __future__ import annotations

import contextlib
import os
import signal
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Final

import anyio
import anyio.to_thread
import mcp_types
from anyio.abc import Process
from anyio.streams.memory import MemoryObjectReceiveStream, MemoryObjectSendStream
from mcp.client import Transport
from mcp.shared.message import SessionMessage

from mcp_relay.transports._frames import Oversized, frames
from mcp_relay.transports._limits import MAX_ANSWER_BYTES, TOO_LARGE

MAX_STDERR_LINE_BYTES: Final = 64 * 1024
EXIT_GRACE_SECONDS: Final = 2.0
TERM_GRACE_SECONDS: Final = 2.0
GROUP_POLL_SECONDS: Final = 0.05
END_SECONDS: Final = 1.0
_STREAM_ENDED: Final = (
    anyio.EndOfStream,
    anyio.BrokenResourceError,
    anyio.ClosedResourceError,
)

_GROUPS: Final[set[int]] = set()
"""Leaders of the process groups that may still run: one per live connection."""

type StderrSink = Callable[[str], None]
type OnLost = Callable[[], None]


@dataclass(frozen=True, slots=True)
class ProcessLaunch:
    """How to start the server. ``payload`` is written to an inherited pipe if set."""

    argv: tuple[str, ...]
    env: Mapping[str, str]
    cwd: str | None = None
    payload: bytes | None = None
    payload_fd_slot: int = field(default=-1)
    """Index in ``argv`` whose value is replaced by the inherited fd number."""


def process_transport(launch: ProcessLaunch, sink: StderrSink, on_lost: OnLost) -> Transport:
    """An SDK ``Transport`` that runs ``launch`` and forwards stderr lines to ``sink``.

    ``on_lost`` is called when the server can no longer be talked to: it exited,
    or closed its stdin or stdout.
    """
    return _spawn(launch, sink, on_lost)


@asynccontextmanager
async def _spawn(
    launch: ProcessLaunch, sink: StderrSink, on_lost: OnLost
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
        tg.start_soon(_pump_stdout, process, read_writer, on_lost)
        tg.start_soon(_pump_stdin, process, write_reader, on_lost)
        tg.start_soon(_watch_exit, process)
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
    process = await anyio.open_process(
        argv,
        env=dict(launch.env),
        cwd=launch.cwd,
        start_new_session=True,
        pass_fds=pass_fds,
    )
    _GROUPS.add(process.pid)
    return process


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


async def _watch_exit(process: Process) -> None:
    """End what the server left behind when it has exited, and then stdout, which such a
    process may still hold; otherwise the pump reads what is left and ends by itself."""
    await process.wait()
    await _end_group(process.pid)
    if process.stdout is not None:
        await process.stdout.aclose()


def _parse(line: bytes) -> SessionMessage | Exception:
    try:
        return SessionMessage(mcp_types.jsonrpc_message_adapter.validate_json(line, by_name=False))
    except ValueError as exc:
        return exc


async def _pump_stdout(
    process: Process, out: MemoryObjectSendStream[SessionMessage | Exception], on_lost: OnLost
) -> None:
    assert process.stdout is not None
    async with out:
        try:
            async for line in frames(process.stdout.receive, MAX_ANSWER_BYTES):
                if not isinstance(line, Oversized):
                    if line.strip():
                        await out.send(_parse(line))
                elif line.request_id is not None:
                    await out.send(_too_large(line.request_id))
                else:
                    return  # nobody to answer: end the connection, which fails its calls
        except _STREAM_ENDED:
            return
        finally:
            on_lost()


def _too_large(request_id: int | str) -> SessionMessage:
    return SessionMessage(mcp_types.JSONRPCError(jsonrpc="2.0", id=request_id, error=TOO_LARGE))


async def _pump_stdin(
    process: Process, source: MemoryObjectReceiveStream[SessionMessage], on_lost: OnLost
) -> None:
    assert process.stdin is not None
    async with source:
        try:
            async for message in source:
                data = message.message.model_dump_json(by_alias=True, exclude_unset=True)
                await process.stdin.send(data.encode("utf-8") + b"\n")
        except (anyio.BrokenResourceError, anyio.ClosedResourceError, OSError):
            return
        finally:
            on_lost()


async def _pump_stderr(process: Process, sink: StderrSink) -> None:
    assert process.stderr is not None
    with contextlib.suppress(*_STREAM_ENDED):
        async for line in frames(process.stderr.receive, MAX_STDERR_LINE_BYTES):
            if not isinstance(line, Oversized):
                sink(line.decode("utf-8", errors="replace"))


async def _stop(process: Process) -> None:
    if process.stdin is not None:
        with contextlib.suppress(OSError, anyio.BrokenResourceError, anyio.ClosedResourceError):
            await process.stdin.aclose()
    with anyio.move_on_after(EXIT_GRACE_SECONDS):
        await process.wait()
    await _end_group(process.pid)
    with anyio.move_on_after(TERM_GRACE_SECONDS):
        await process.wait()


async def _end_group(pid: int) -> None:
    """End the group of ``pid``, also when only what that process started still runs. The
    kernel gives ``pid`` to no other process while one of them lives; once the group is
    gone it may, so it gets no signal after that."""
    if pid not in _GROUPS:
        return
    _signal_group(pid, signal.SIGTERM)
    with anyio.move_on_after(TERM_GRACE_SECONDS) as grace:
        while _signal_group(pid, None):
            await anyio.sleep(GROUP_POLL_SECONDS)
    if grace.cancelled_caught:
        _signal_group(pid, signal.SIGKILL)
    _GROUPS.discard(pid)


def end_processes(grace_seconds: float = END_SECONDS) -> None:
    """End every server that still runs, with its process group: SIGTERM, then SIGKILL
    after ``grace_seconds``. Blocks; call it from any thread when nothing else will run."""
    left = {pid for pid in tuple(_GROUPS) if _signal_group(pid, signal.SIGTERM)}
    deadline = time.monotonic() + grace_seconds
    while left and time.monotonic() < deadline:
        time.sleep(GROUP_POLL_SECONDS)
        for pid in left:
            _reap(pid)
        left = {pid for pid in left if _signal_group(pid, None)}
    for pid in left:
        _signal_group(pid, signal.SIGKILL)


def _reap(pid: int) -> None:
    """A child nobody waited for would keep its group alive as a zombie."""
    with contextlib.suppress(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)


def _signal_group(pid: int, sig: signal.Signals | None) -> bool:
    """Whether the group had a process to signal; None only asks."""
    try:
        os.killpg(pid, sig or 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass  # it is there, but not ours to signal
    return True
