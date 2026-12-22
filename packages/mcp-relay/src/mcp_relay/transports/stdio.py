"""stdio upstream: a server launched as a child process, optionally sandboxed.

Responsibility: resolve the executable, start it directly or through the
sandbox launcher (the ``SandboxSpec`` travels through an inherited pipe, never
argv or disk), read the launcher's one-line report from stderr, turn exit code
71 into ``SandboxRefusedError``, and describe the server for pinning: executable
path and SHA-256, argv, and environment variable names only. It must never
log or record environment values, and it must not log server stderr text.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import shutil
import stat
from collections.abc import Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Final

import anyio
from mcp import Client

from mcp_relay.errors import SandboxRefusedError, UpstreamError
from mcp_relay.sandbox.launch import build_launch_argv, spec_fd_slot
from mcp_relay.sandbox.plan import REPORT_KEY, plan
from mcp_relay.sandbox.probe import launch_capabilities
from mcp_relay.sandbox.spec import SandboxSpec
from mcp_relay.transports._client import (
    DEFAULT_TIMEOUT_SECONDS,
    STDIO_OPEN_SECONDS,
    ClientUpstream,
)
from mcp_relay.transports._connection import Connection
from mcp_relay.transports._process import ProcessLaunch, process_transport
from mcp_relay.upstream import UpstreamIdentity

logger = logging.getLogger(__name__)

REPORT_WAIT_SECONDS: Final = 2.0
STABLE_SECONDS: Final = 30.0
"""A server that ran this long before it exited is not in a crash loop."""


@dataclass(frozen=True, slots=True)
class SandboxReport:
    """What the launcher said it applied, from its single stderr line."""

    applied: tuple[str, ...]
    missing: tuple[str, ...]
    landlock_abi: int

    @staticmethod
    def parse(line: str) -> SandboxReport | None:
        """The report in ``line``, or ``None`` when the line is not a launcher report."""
        try:
            body = json.loads(line)[REPORT_KEY]
            return SandboxReport(
                applied=tuple(str(x) for x in body["applied"]),
                missing=tuple(str(x) for x in body["missing"]),
                landlock_abi=int(body["landlock_abi"]),
            )
        except (ValueError, KeyError, TypeError):
            return None


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


class StdioUpstream(ClientUpstream):
    """A stdio server; sandboxed through the launcher when ``sandbox`` is given.

    Without a sandbox the child environment is exactly ``env``; with one it is
    exactly ``sandbox.env`` and ``env`` must be empty.
    """

    def __init__(
        self,
        server_id: str,
        command: str,
        args: Sequence[str] = (),
        cwd: str | None = None,
        *,
        sandbox: SandboxSpec | None = None,
        env: Sequence[tuple[str, str]] = (),
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        super().__init__(
            server_id, timeout_seconds, open_seconds=max(timeout_seconds, STDIO_OPEN_SECONDS)
        )
        if sandbox is not None and env:
            raise ValueError("a sandboxed server takes its environment from sandbox.env")
        self._command = command
        self._args = tuple(args)
        self._cwd = cwd
        self._sandbox = sandbox
        self._env = tuple(env) if sandbox is None else sandbox.env
        self._report: SandboxReport | None = None
        self._report_seen: anyio.Event | None = None

    @property
    def sandbox_report(self) -> SandboxReport | None:
        """The launcher's report once the server has started; ``None`` when unsandboxed."""
        return self._report

    def identity(self) -> UpstreamIdentity:
        executable = self._resolve()
        return UpstreamIdentity(
            kind="stdio",
            executable=executable,
            executable_sha256=file_sha256(executable),
            argv=(self._command, *self._args),
            env_names=tuple(sorted(name for name, _ in self._env)),
        )

    def _resolve(self) -> str:
        path = shutil.which(self._command)
        if path is None:
            raise UpstreamError(self.server_id, "executable not found")
        return path

    def check_host(self) -> None:
        """Raise ``UpstreamError`` when this host cannot start the server at all: no such
        program, no such working directory, or a required sandbox that the kernel does
        not offer. It starts no server and does not wait. It forks short-lived children
        to ask the kernel, so call it before the process has threads."""
        self._resolve()
        try:
            if self._cwd is not None and not stat.S_ISDIR(os.stat(self._cwd).st_mode):
                raise NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), self._cwd)
        except OSError as exc:
            raise UpstreamError(self.server_id, "unusable working directory") from exc
        if self._sandbox is not None and self._sandbox.mode == "required":
            planned = plan(self._sandbox, launch_capabilities())
            if planned.refuse:
                raise SandboxRefusedError(self.server_id, planned.missing)

    def launch(self) -> ProcessLaunch:
        """How the child is started. The spec bytes are a payload, never argv."""
        executable = self._resolve()
        if self._sandbox is None:
            return ProcessLaunch(argv=(executable, *self._args), env=dict(self._env), cwd=self._cwd)
        argv = build_launch_argv(-1, executable, self._args)
        return ProcessLaunch(
            argv=tuple(argv),
            env={},
            cwd=self._cwd,
            payload=self._sandbox.to_json().encode("utf-8"),
            payload_fd_slot=spec_fd_slot(argv),
        )

    def _healthy(self, lived_seconds: float) -> bool:
        return lived_seconds >= STABLE_SECONDS

    async def _open(self, stack: AsyncExitStack, connection: Connection) -> Client:
        self._report, self._report_seen = None, anyio.Event()
        transport = process_transport(self.launch(), self._on_stderr, connection.retire)
        try:
            return await stack.enter_async_context(self.client(transport))
        except Exception as exc:
            raise await self._refusal_or(exc) from exc

    async def _refusal_or(self, exc: Exception) -> Exception:
        if self._sandbox is None:
            return exc
        seen = self._report_seen
        if seen is not None:
            with anyio.move_on_after(REPORT_WAIT_SECONDS):
                await seen.wait()
        report = self._report
        if report is not None and report.missing and self._sandbox.mode == "required":
            return SandboxRefusedError(self.server_id, report.missing)
        return exc

    def _on_stderr(self, line: str) -> None:
        if self._sandbox is not None and self._report is None:
            report = SandboxReport.parse(line)
            if report is not None:
                self._report = report
                if self._report_seen is not None:
                    self._report_seen.set()
                return
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug("upstream %s wrote %d bytes to stderr", self.server_id, len(line))
