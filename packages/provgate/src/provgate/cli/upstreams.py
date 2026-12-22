"""Why a configured server could not be used, in words, and what to do about it.

Responsibility: find the real reason behind an ``UpstreamError``, which names
the server but wraps what the transport raised, often in nested exception
groups. Only fixed sentences, local file names and operating system messages
are returned; text a server sent is not repeated. It must not print or decide
an exit code.
"""

from __future__ import annotations

import ssl
from collections.abc import Iterator

from mcp_relay.errors import RegistryError, RelayError, SandboxRefusedError, UpstreamTimeout
from mcp_relay.transports.http import CertificateMismatchError

NOT_FOUND = "executable not found"
"""The detail the relay gives for a ``command`` that is not a program."""


def reasons(exc: BaseException) -> Iterator[BaseException]:
    """``exc`` and everything it was raised from or groups, starting with the nearest."""
    queue, seen = [exc], {id(exc)}
    while queue:
        current = queue.pop(0)
        yield current
        nested = current.exceptions if isinstance(current, BaseExceptionGroup) else ()
        for found in (*nested, current.__cause__, current.__context__):
            if found is not None and id(found) not in seen:
                seen.add(id(found))
                queue.append(found)


def server_problem(exc: RelayError, doctor: str) -> tuple[str, str]:
    """The reason, to follow "server NAME cannot be used:", and the next step.
    ``doctor`` is the command line that checks the config."""
    if isinstance(exc, RegistryError):
        return exc.detail, "correct the servers in the config"
    if isinstance(exc, SandboxRefusedError):
        missing = ", ".join(exc.missing)
        return (
            f"this host does not offer what its sandbox requires ({missing})",
            f"run `{doctor}` to see what this host offers, then enable it on this host",
        )
    if exc.detail == NOT_FOUND:
        return (
            "its command is not a program on this host",
            "install the program, or correct the server's command in the config",
        )
    return _from_transport(exc)


def _from_transport(exc: RelayError) -> tuple[str, str]:
    found = list(reasons(exc))
    for reason in found:
        if isinstance(reason, CertificateMismatchError):
            return (
                f"{reason}",
                "check the server, then approve its pin again if it is the right one",
            )
        if isinstance(reason, ssl.SSLError):
            return "its TLS certificate is not accepted", "check the server's url and certificate"
        status = getattr(getattr(reason, "response", None), "status_code", None)
        if isinstance(status, int):
            return (
                f"it answered with HTTP {status}",
                "check the server's url and headers in the config",
            )
    for reason in found:
        if isinstance(reason, OSError) and reason.errno is not None:
            return _from_system(reason)
    if isinstance(exc, UpstreamTimeout) or any(isinstance(r, TimeoutError) for r in found):
        return "it did not answer in time", "check that the server runs, then start again"
    return (
        "it ended, or did not answer as an MCP server does",
        "run the server by itself to see what it prints, or correct it in the config",
    )


def _from_system(reason: OSError) -> tuple[str, str]:
    if reason.filename is not None:
        return (
            f"{reason.filename}: {reason.strerror}",
            "correct the server's command and cwd in the config",
        )
    return (
        f"no connection to its url ({_message(reason)})",
        "start that server, or correct its url in the config",
    )


def _message(reason: OSError) -> str:
    """The system's own message; asyncio's names the address, which the config holds."""
    return (
        "connection refused" if isinstance(reason, ConnectionRefusedError) else str(reason.strerror)
    )
