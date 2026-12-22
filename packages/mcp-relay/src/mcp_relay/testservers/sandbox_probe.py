"""Sandbox probe test server: reports, from inside, what the sandbox allows.

Responsibility: tools that try to read and write a file, open a TCP connection,
connect to a Unix socket by path, read a System V segment and a
kernel key, signal a process, list visible processes, and report the
process status lines, the environment variable names and values,
and the resource limits, so end-to-end tests can check the launcher's
protections from inside the child. It must not be run outside tests: it
discloses its environment.
"""

from __future__ import annotations

import ctypes
import errno
import os
import platform
import resource
import socket
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from fastmcp import FastMCP

from mcp_relay.sandbox.syscalls import SYS_KEYCTL
from mcp_relay.testservers import _cli

LIMITS: Final = {
    "address_space": resource.RLIMIT_AS,
    "open_files": resource.RLIMIT_NOFILE,
    "processes": resource.RLIMIT_NPROC,
    "cpu_seconds": resource.RLIMIT_CPU,
    "file_size": resource.RLIMIT_FSIZE,
}


KEYCTL_READ: Final = 11


def _errno_name(exc: OSError) -> str:
    return errno.errorcode.get(exc.errno or 0, "UNKNOWN")


def _add_kernel_object_tools(server: FastMCP) -> None:
    @server.tool
    def shared_memory(key: int) -> str:
        """Find a System V segment by key; return ``found`` or ``failed:<ERRNO>``."""
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.shmget(key, 0, 0) < 0:
            return f"failed:{errno.errorcode.get(ctypes.get_errno(), 'UNKNOWN')}"
        return "found"

    @server.tool
    def read_key(serial: int) -> str:
        """Read a kernel key by serial number; return its payload or ``failed:<ERRNO>``."""
        libc = ctypes.CDLL(None, use_errno=True)
        number = ctypes.c_long(SYS_KEYCTL[platform.machine()])
        payload = ctypes.create_string_buffer(64)
        size = libc.syscall(number, KEYCTL_READ, serial, payload, ctypes.c_size_t(64))
        if size < 0:
            return f"failed:{errno.errorcode.get(ctypes.get_errno(), 'UNKNOWN')}"
        return payload.raw[:size].decode()


def build() -> FastMCP:
    server = FastMCP("sandbox_probe")

    @server.tool
    def read_path(path: str) -> str:
        """Read a file; return its text or ``denied:<ERRNO>``."""
        try:
            return Path(path).read_text(encoding="utf-8")
        except OSError as exc:
            return f"denied:{_errno_name(exc)}"

    @server.tool
    def write_path(path: str, text: str) -> str:
        """Write a file; return ``written`` or ``denied:<ERRNO>``."""
        try:
            Path(path).write_text(text, encoding="utf-8")
        except OSError as exc:
            return f"denied:{_errno_name(exc)}"
        return "written"

    @server.tool
    def tcp_connect(host: str, port: int) -> str:
        """Open a TCP connection; return ``connected`` or ``failed:<ERRNO>``."""
        try:
            with socket.create_connection((host, port), timeout=2):
                return "connected"
        except OSError as exc:
            return f"failed:{_errno_name(exc)}"

    @server.tool
    def unix_connect(path: str) -> str:
        """Connect to a Unix socket by path; return ``connected`` or ``failed:<ERRNO>``."""
        try:
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(2)
                client.connect(path)
                return "connected"
        except OSError as exc:
            return f"failed:{_errno_name(exc)}"

    @server.tool
    def signal_process(pid: int) -> str:
        """Send signal 0 (existence and permission check) to ``pid``."""
        try:
            os.kill(pid, 0)
        except OSError as exc:
            return f"failed:{_errno_name(exc)}"
        return "signalled"

    @server.tool
    def processes() -> dict[str, object]:
        """The parent pid and the pids this process can see in /proc."""
        try:
            pids = sorted(int(name) for name in os.listdir("/proc") if name.isdigit())
        except OSError as exc:
            pids = [-1] if exc.errno else []
        return {"ppid": os.getppid(), "pid": os.getpid(), "visible": pids}

    @server.tool
    def proc_status() -> dict[str, str]:
        """Selected lines of /proc/self/status."""
        try:
            lines = Path("/proc/self/status").read_text(encoding="ascii").splitlines()
        except OSError as exc:
            return {"error": _errno_name(exc)}
        pairs = (line.split(":", 1) for line in lines if ":" in line)
        return {key: value.strip() for key, value in pairs if key in {"NoNewPrivs", "Seccomp"}}

    @server.tool
    def environment() -> dict[str, str]:
        """The environment the process was exec'd with, from /proc/self/environ.

        ``os.environ`` is not used: the interpreter adds ``LC_CTYPE`` itself
        when it coerces the C locale (PEP 538).
        """
        raw = Path("/proc/self/environ").read_bytes().split(b"\0")
        pairs = (entry.decode().split("=", 1) for entry in raw if b"=" in entry)
        return dict(sorted((key, value) for key, value in pairs))

    @server.tool
    def rlimits() -> dict[str, list[int]]:
        """Soft and hard limits of the server process."""
        return {name: list(resource.getrlimit(which)) for name, which in LIMITS.items()}

    _add_kernel_object_tools(server)
    return server


def main(argv: Sequence[str]) -> None:  # pragma: no cover - blocks serving
    _cli.run(build(), argv)


if __name__ == "__main__":  # pragma: no cover
    main(sys.argv[1:])
