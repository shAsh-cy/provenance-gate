"""A file-backed key-value store for small pieces of gateway state.

Responsibility: implement :class:`provgate.ports.Store` over a directory. Keys
are ``/``-separated names of letters, digits, ``.``, ``_`` and ``-``; each key
is one file. Writes are atomic (write a temporary file, fsync, rename, fsync
the directory) and files are created with mode 600, directories with mode 700.
This module must not interpret values and must not hold them in memory.
"""

from __future__ import annotations

import os
import re
import secrets
from pathlib import Path

_KEY = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]*(/[A-Za-z0-9_-][A-Za-z0-9._-]*)*$")
_TMP_PREFIX = ".tmp-"
FILE_MODE = 0o600
DIR_MODE = 0o700


class InvalidKeyError(ValueError):
    """A key is empty, absolute, contains ``..`` or characters outside the allowed set."""


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_atomic(path: Path, data: bytes) -> None:
    """Replace ``path`` with ``data`` atomically; the file has mode 600."""
    tmp = path.with_name(f"{_TMP_PREFIX}{secrets.token_hex(8)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, FILE_MODE)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _fsync_dir(path.parent)


class FileStore:
    """One file per key under ``root``.

    Bound: holds no values in memory; disk use is whatever callers store.
    """

    def __init__(self, root: Path) -> None:
        self._root = root
        root.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        if not _KEY.match(key):
            raise InvalidKeyError(key)
        return self._root / key

    def get(self, key: str) -> bytes | None:
        try:
            return self._path(key).read_bytes()
        except FileNotFoundError:
            return None

    def put(self, key: str, value: bytes) -> None:
        path = self._path(key)
        # ``parents=True`` would create the directories above the last with the umask's mode.
        for directory in reversed(path.parents[: key.count("/")]):
            directory.mkdir(mode=DIR_MODE, exist_ok=True)
        write_atomic(path, value)

    def delete(self, key: str) -> None:
        path = self._path(key)
        try:
            path.unlink()
        except FileNotFoundError:
            return
        _fsync_dir(path.parent)

    def keys(self, prefix: str) -> list[str]:
        out = []
        for path in self._root.rglob("*"):
            if path.is_file() and not path.name.startswith(_TMP_PREFIX):
                key = path.relative_to(self._root).as_posix()
                if key.startswith(prefix):
                    out.append(key)
        return sorted(out)


class MemoryStore:
    """A dict-backed Store for tests and in-memory gateways.

    Bound: none beyond what callers store; meant for tests and short runs.
    """

    def __init__(self) -> None:
        self._data: dict[str, bytes] = {}

    def get(self, key: str) -> bytes | None:
        return self._data.get(key)

    def put(self, key: str, value: bytes) -> None:
        self._data[key] = value

    def delete(self, key: str) -> None:
        self._data.pop(key, None)

    def keys(self, prefix: str) -> list[str]:
        return sorted(k for k in self._data if k.startswith(prefix))
