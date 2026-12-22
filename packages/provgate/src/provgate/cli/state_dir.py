"""Who besides the current user can change what is in ``state_dir``.

Responsibility: the one answer that every command and ``doctor`` give, in the
same words. Whoever can write to the directory, to an entry in it or to a
directory on the way to it can replace the pins, the client records and the
key. Only modes and owners are read, not access control lists. A directory
that others can only open, or one reached through a link, is a warning. It
must not change any file.
"""

from __future__ import annotations

import errno
import grp
import os
import pwd
import shlex
import stat
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from provgate.cli.services import ServicesUnavailableError

_OTHERS_WRITE = stat.S_IWGRP | stat.S_IWOTH
_MAX_STEPS = 1000
"""Path components followed, links included; more are a loop."""


class StateDirError(ServicesUnavailableError):
    """``state_dir`` cannot be trusted. ``step`` is what the operator does about it."""

    def __init__(self, problem: str, step: str) -> None:
        super().__init__(problem)
        self.problem = f"{problem}."
        self.step = step


@dataclass(frozen=True, slots=True)
class Access:
    mode: int
    warnings: tuple[str, ...]


def check_access(path: Path) -> Access | None:
    """The mode of ``path`` and what to warn about, or None if there is nothing there.
    Raises NotADirectoryError, or StateDirError when another user can change it."""
    link = path.is_symlink()
    if not _check_way(path):
        if link:
            raise _no_directory(path)
        return None
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode):
        raise _no_directory(path)
    if info.st_uid != os.getuid():
        raise StateDirError(
            f"{path} is not owned by the current user", "set state_dir to a directory of your own"
        )
    mode = stat.S_IMODE(info.st_mode)
    close = f"chmod 700 {shlex.quote(str(path))}"
    if mode & _OTHERS_WRITE:
        raise _writable(path, mode, close)
    _check_entries(path, {(info.st_dev, info.st_ino)})
    warnings = []
    if link:
        warnings.append(f"{path} is a symbolic link to {path.resolve()}; name that path instead")
    if mode & 0o077:
        warnings.append(f"{path} has mode {mode:o}, must be 700 to be closed to others: {close}")
    return Access(mode, tuple(warnings))


def _no_directory(path: Path) -> NotADirectoryError:
    return NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), str(path))


def _writable(path: Path, mode: int, step: str) -> StateDirError:
    return StateDirError(f"{path} has mode {mode:o}, so other users can write to it", step)


def _close(path: Path) -> str:
    return f"chmod go-w {shlex.quote(str(path))}"


# ---- the way to the directory --------------------------------------------------------


def _steps(path: Path) -> Iterator[tuple[Path, Path]]:
    """Each directory on the way to ``path`` with the entry used in it, links followed."""
    at, names = Path("/"), list(reversed(path.absolute().parts[1:]))
    for _ in range(_MAX_STEPS):
        if not names:
            return
        name = names.pop()
        if name == "..":
            at = at.parent
            continue
        entry = at / name
        yield at, entry
        if not entry.is_symlink():
            at = entry
            continue
        target = entry.readlink()
        if target.is_absolute():
            at = Path("/")
        names += reversed(target.parts[1:] if target.is_absolute() else target.parts)
    raise OSError(errno.ELOOP, os.strerror(errno.ELOOP), str(path))


def _check_way(path: Path) -> bool:
    """Whether ``path`` exists. Raises StateDirError when another user can put something
    else in the place of a part of it, also of a part that is not there yet."""
    for directory, entry in _steps(path):
        above = directory.stat()
        try:
            below = entry.lstat()
        except FileNotFoundError:
            below = None
        _check_parent(directory, above, below)
        if below is None:
            return False
    return True


def _check_parent(directory: Path, above: os.stat_result, below: os.stat_result | None) -> None:
    elsewhere = "set state_dir to a path below a directory of your own"
    trusted = _trusted()
    if above.st_uid not in trusted:
        raise StateDirError(
            f"{directory}, above state_dir, belongs to another user, who can change it",
            elsewhere,
        )
    if not _others_write(above):
        return
    if above.st_mode & stat.S_ISVTX and (below is None or below.st_uid in trusted):
        return  # as in /tmp: only the owner can rename or remove an entry
    mode = stat.S_IMODE(above.st_mode)
    raise StateDirError(
        f"{directory}, above state_dir, has mode {mode:o}, so other users can write to it",
        _close(directory) if above.st_uid == os.getuid() else elsewhere,
    )


def _trusted() -> set[int]:
    """This user, root, and the owner of ``/``: in a user namespace root has another id."""
    return {os.getuid(), 0, Path("/").stat().st_uid}


def _others_write(info: os.stat_result) -> bool:
    """With umask 002 a checkout, and a directory an older gateway made, is open to the
    user's private group, which has no other member."""
    if info.st_mode & stat.S_IWOTH:
        return True
    return bool(info.st_mode & stat.S_IWGRP) and not _is_private(info.st_gid)


def _is_private(gid: int) -> bool:
    try:
        user, group = pwd.getpwuid(os.getuid()), grp.getgrgid(gid)
    except KeyError:
        return False
    named = (group.gr_name, gid) == (user.pw_name, user.pw_gid)
    return named and set(group.gr_mem) <= {user.pw_name}


# ---- what is in it -------------------------------------------------------------------


def _check_entries(directory: Path, seen: set[tuple[int, int]]) -> None:
    """Every file and directory the gateway stores, at any depth. One that a running
    gateway removes meanwhile is left out."""
    for entry in sorted(directory.iterdir()):
        try:
            if entry.is_symlink() and not _check_way(entry):
                continue
            info = entry.stat()
        except FileNotFoundError:
            continue
        if info.st_uid != os.getuid():
            raise StateDirError(
                f"{entry} is not owned by the current user",
                "find out who put it there, then remove it or set state_dir to another directory",
            )
        if _others_write(info):
            raise _writable(entry, stat.S_IMODE(info.st_mode), _close(entry))
        key = (info.st_dev, info.st_ino)
        if stat.S_ISDIR(info.st_mode) and key not in seen and os.access(entry, os.R_OK | os.X_OK):
            seen.add(key)
            _check_entries(entry, seen)
