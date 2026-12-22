"""A file-backed key-value store for small pieces of gateway state.

Responsibility: implement :class:`provgate.ports.Store` over a directory. Keys
are ``/``-separated names of letters, digits, ``.``, ``_`` and ``-``; each key
is one file. Writes are atomic (write a temporary file, fsync, rename, fsync
the directory) and files are created with mode 600, directories with mode 700.
This module must not interpret values and must not hold them in memory.
"""

from __future__ import annotations

import errno
import fcntl
import os
import re
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

_KEY = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]*(/[A-Za-z0-9_-][A-Za-z0-9._-]*)*$")
_TMP_PREFIX = ".tmp-"
FILE_MODE = 0o600
DIR_MODE = 0o700
_NO_LINKS = frozenset(
    {errno.EPERM, errno.EACCES, errno.EINVAL, errno.EOPNOTSUPP, errno.ENOSYS, errno.EMLINK}
)
"""What ``link`` fails with on file systems without hard links, some of them in user space."""


class InvalidKeyError(ValueError):
    """A key is empty, absolute, contains ``..`` or characters outside the allowed set."""


class NoExclusiveCreateError(Exception):
    """The file system has neither hard links nor locks, so two processes that start
    together could each create the same file."""

    def __init__(self, directory: Path) -> None:
        self.problem = (
            f"the file system of {directory} has neither hard links nor file locks, and the"
            " gateway needs one of them to create a file only once."
        )
        self.step = "set state_dir to a path on a Linux file system"
        super().__init__(self.problem)


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_atomic(path: Path, data: bytes) -> None:
    """Replace ``path`` with ``data`` atomically; the file has mode 600."""
    with _written(path, data) as tmp:
        os.replace(tmp, path)
    _fsync_dir(path.parent)


def write_new(path: Path, data: bytes) -> None:
    """Create ``path`` holding all of ``data``, with mode 600. Raises FileExistsError
    when anything is there, so of several processes exactly one creates it."""
    with _written(path, data) as tmp:
        try:
            os.link(tmp, path)
        except OSError as exc:
            if exc.errno not in _NO_LINKS:
                raise
            _rename_new(tmp, path)
    _fsync_dir(path.parent)


def _rename_new(tmp: Path, path: Path) -> None:
    """Without hard links: rename, which would replace a file, but only one process at a
    time looks and renames. The lock is on the directory and ends with the process."""
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(directory, fcntl.LOCK_EX)
        except OSError as exc:
            raise NoExclusiveCreateError(path.parent) from exc
        if os.path.lexists(path):
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(path))
        os.rename(tmp, path)
    finally:
        os.close(directory)


@contextmanager
def _written(path: Path, data: bytes) -> Iterator[Path]:
    """``data``, synced, in a temporary file next to ``path``; removed at the end."""
    tmp = path.with_name(f"{_TMP_PREFIX}{secrets.token_hex(8)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, FILE_MODE)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        yield tmp
    finally:
        tmp.unlink(missing_ok=True)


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
        write_atomic(self._place(key), value)

    def create(self, key: str, value: bytes) -> bool:
        try:
            write_new(self._place(key), value)
        except FileExistsError:
            return False
        return True

    def _place(self, key: str) -> Path:
        """The path of ``key``, with the directories it needs."""
        path = self._path(key)
        # ``parents=True`` would create the directories above the last with the umask's mode.
        for directory in reversed(path.parents[: key.count("/")]):
            directory.mkdir(mode=DIR_MODE, exist_ok=True)
        return path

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

    def create(self, key: str, value: bytes) -> bool:
        if key in self._data:
            return False
        self._data[key] = value
        return True

    def delete(self, key: str) -> None:
        self._data.pop(key, None)

    def keys(self, prefix: str) -> list[str]:
        return sorted(k for k in self._data if k.startswith(prefix))
