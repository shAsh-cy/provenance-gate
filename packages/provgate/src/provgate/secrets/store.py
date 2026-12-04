"""The operator's secrets file and ``secret://`` handle resolution.

Responsibility: read ``name=value`` lines from a file that is owned by the
current user, is a regular file (not a link) and has no group or other
permission bits (mode 600 or stricter), and resolve ``secret://name`` handles
in config values (stdio environment, HTTP headers) at spawn time or per
request. It must never put a secret value in an exception message, a log
line or a ``repr``.
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Mapping
from pathlib import Path

HANDLE_PREFIX = "secret://"
_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


class SecretError(Exception):
    """The secrets file is unsafe or malformed, or a handle does not resolve.

    Messages name files, line numbers and handles, never values.
    """


def check_private_file(path: Path) -> None:
    """Raise SecretError unless ``path`` is a regular file of ours with mode 600 or stricter."""
    try:
        info = path.lstat()
    except FileNotFoundError as exc:
        raise SecretError(f"{path}: does not exist") from exc
    if not stat.S_ISREG(info.st_mode):
        raise SecretError(f"{path}: not a regular file")
    if info.st_uid != os.getuid():
        raise SecretError(f"{path}: not owned by the current user")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise SecretError(f"{path}: mode {stat.S_IMODE(info.st_mode):o}, must be 600")


def is_handle(value: str) -> bool:
    return value.startswith(HANDLE_PREFIX)


class SecretStore:
    """Secrets loaded once from the operator file. Holds at most one value per name."""

    __slots__ = ("_path", "_values")

    def __init__(self, path: Path) -> None:
        check_private_file(path)
        self._path = path
        self._values = _parse(path.read_text(encoding="utf-8"), path)

    def __repr__(self) -> str:
        return f"SecretStore({str(self._path)!r}, {len(self._values)} names)"

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._values))

    def values(self) -> tuple[str, ...]:
        """Every known value, for the redactor. Callers must not log them."""
        return tuple(self._values.values())

    def resolve(self, handle: str) -> str:
        """The value behind ``secret://name``. Raises SecretError."""
        if not is_handle(handle):
            raise SecretError("not a secret:// handle")
        name = handle.removeprefix(HANDLE_PREFIX)
        if name not in self._values:
            raise SecretError(f"unknown secret {handle}")
        return self._values[name]

    def resolve_all(self, values: Mapping[str, str]) -> dict[str, str]:
        """Resolve every handle in a mapping (environment or headers); keep other values."""
        return {k: self.resolve(v) if is_handle(v) else v for k, v in values.items()}


def _parse(text: str, path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition("=")
        name = name.strip()
        if not sep or not _NAME.match(name):
            raise SecretError(f"{path}:{number}: expected name=value")
        if name in values:
            raise SecretError(f"{path}:{number}: duplicate name {name}")
        values[name] = value.strip()
    return values
