"""Who besides the current user can change what is in ``state_dir``.

Responsibility: the one answer that every command and ``doctor`` give, in the
same words. Whoever can write to the directory, to an entry in it or to a
directory on the way to it can replace the pins, the client records and the
key. Modes, owners and the presence of an access control list are read. A
directory that others can only open, or one reached through a link, is a
warning. It must not change any file.
"""

from __future__ import annotations

import errno
import grp
import os
import pwd
import re
import shlex
import stat
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from provgate.cli.services import ServicesUnavailableError

_OTHERS_WRITE = stat.S_IWGRP | stat.S_IWOTH
_MAX_STEPS = 1000
"""Path components followed, links included; more are a loop."""
MAX_DEPTH = 32
"""Directories below ``state_dir`` that are looked at. The gateway makes three levels."""
_ACL = "system.posix_acl_access"
_MODELESS = frozenset({"9p", "drvfs", "vfat", "msdos", "exfat", "ntfs", "ntfs3", "fuseblk", "cifs"})
"""File systems where, unless mounted for it, ``chmod`` succeeds and changes nothing."""
_MOUNTS = Path("/proc/self/mountinfo")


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
    _accounts_of.cache_clear()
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
    close = _chmod("700", path, info)
    if mode & _OTHERS_WRITE:
        raise _writable(path, mode, close)
    _check_entries(path, info)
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


def _chmod(change: str, path: Path, info: os.stat_result) -> str:
    """The command that closes ``path``, or what to do where it would change nothing."""
    if _is_modeless(info.st_dev):
        return (
            "set state_dir to a path in your home directory on a Linux file system, such as"
            f" ~/.local/state/provgate, because chmod changes nothing on the mount of {path}"
        )
    return f"chmod {change} {shlex.quote(str(path))}"


def _is_modeless(device: int) -> bool:
    try:
        lines = _MOUNTS.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return False
    for line in lines:
        mount, _, source = line.partition(" - ")
        if mount.split()[2] == f"{os.major(device)}:{os.minor(device)}":
            kind, *rest = source.split()
            return kind in _MODELESS and "metadata" not in re.split("[;, ]", " ".join(rest))
    return False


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
    if not _others_write(directory, above):
        return
    if above.st_mode & stat.S_ISVTX and (below is None or below.st_uid in trusted):
        return  # as in /tmp: only the owner can rename or remove an entry
    mode = stat.S_IMODE(above.st_mode)
    raise StateDirError(
        f"{directory}, above state_dir, has mode {mode:o}, so other users can write to it",
        _chmod("go-w", directory, above) if above.st_uid == os.getuid() else elsewhere,
    )


def _trusted() -> set[int]:
    """This user, root, and the owner of ``/``: in a user namespace root has another id."""
    return {os.getuid(), 0, Path("/").stat().st_uid}


def _others_write(path: Path, info: os.stat_result) -> bool:
    """With umask 002 a checkout, and a directory an older gateway made, is open to the
    user's private group, which has no other member. With an access control list the
    group's write bit stands for every user and group the list names."""
    if info.st_mode & stat.S_IWOTH:
        return True
    if not info.st_mode & stat.S_IWGRP:
        return False
    return not _is_private(info.st_gid) or _has_acl(path)


def _has_acl(path: Path) -> bool:
    try:
        os.getxattr(path, _ACL)
    except OSError as exc:
        if exc.errno in (errno.ENODATA, errno.ENOTSUP):
            return False
        raise
    return True


def _is_private(gid: int) -> bool:
    try:
        user, group = pwd.getpwuid(os.getuid()), grp.getgrgid(gid)
    except KeyError:
        return False
    named = (group.gr_name, gid) == (user.pw_name, user.pw_gid)
    if not named or not set(group.gr_mem) <= {user.pw_name}:
        return False
    # The accounts of a group that have it as their own are not listed as its members.
    return _accounts_of(gid) <= {user.pw_uid}


@cache
def _accounts_of(gid: int) -> frozenset[int]:
    """Kept for one check only: a directory service may take long to list all accounts."""
    return frozenset(account.pw_uid for account in pwd.getpwall() if account.pw_gid == gid)


# ---- what is in it -------------------------------------------------------------------


def _check_entries(top: Path, info: os.stat_result) -> None:
    """Every file and directory the gateway stores. One that a running gateway removes
    meanwhile is left out."""
    seen = {(info.st_dev, info.st_ino)}
    waiting = [(top, 0)]
    while waiting:
        directory, depth = waiting.pop()
        if depth > MAX_DEPTH:
            raise StateDirError(
                f"{top} holds directories nested more than {MAX_DEPTH} deep, which the gateway"
                " never makes",
                "find out who put them there, then remove them or set state_dir to another"
                " directory",
            )
        try:
            entries = sorted(directory.iterdir())
        except FileNotFoundError:
            continue
        for entry in entries:
            found = _check_entry(entry)
            if found is None or not stat.S_ISDIR(found.st_mode):
                continue
            key = (found.st_dev, found.st_ino)
            if key not in seen and os.access(entry, os.R_OK | os.X_OK):
                seen.add(key)
                waiting.append((entry, depth + 1))


def _check_entry(entry: Path) -> os.stat_result | None:
    """None when there is nothing at ``entry`` any more."""
    try:
        if entry.is_symlink() and not _check_way(entry):
            return None
        info = entry.stat()
        open_to_others = _others_write(entry, info)
    except FileNotFoundError:
        return None
    if info.st_uid != os.getuid():
        raise StateDirError(
            f"{entry} is not owned by the current user",
            "find out who put it there, then remove it or set state_dir to another directory",
        )
    if open_to_others:
        raise _writable(entry, stat.S_IMODE(info.st_mode), _chmod("go-w", entry, info))
    return info
