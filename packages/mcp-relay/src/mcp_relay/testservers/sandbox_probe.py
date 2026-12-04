"""Sandbox probe test server: reports, from inside, what the sandbox allows.

Responsibility: tools that try to read a file, open a TCP connection, and
report the process status lines, the environment variable names and values,
and the resource limits, so end-to-end tests can check the launcher's
protections from inside the child. It must not be run outside tests: it
discloses its environment.
"""

from __future__ import annotations

import errno
import resource
import socket
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from fastmcp import FastMCP

from mcp_relay.testservers import _cli

LIMITS: Final = {
    "address_space": resource.RLIMIT_AS,
    "open_files": resource.RLIMIT_NOFILE,
    "processes": resource.RLIMIT_NPROC,
    "cpu_seconds": resource.RLIMIT_CPU,
}


def _errno_name(exc: OSError) -> str:
    return errno.errorcode.get(exc.errno or 0, "UNKNOWN")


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
    def tcp_connect(host: str, port: int) -> str:
        """Open a TCP connection; return ``connected`` or ``failed:<ERRNO>``."""
        try:
            with socket.create_connection((host, port), timeout=2):
                return "connected"
        except OSError as exc:
            return f"failed:{_errno_name(exc)}"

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

    return server


def main(argv: Sequence[str]) -> None:  # pragma: no cover - blocks serving
    _cli.run(build(), argv)


if __name__ == "__main__":  # pragma: no cover
    main(sys.argv[1:])
