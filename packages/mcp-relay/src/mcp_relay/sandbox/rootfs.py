"""Give a sandboxed server a root that holds only the paths its spec lists.

Responsibility: work out, from the spec's read-only and read-write paths, which
host paths to bind and which symlinks to recreate (``layout``, a pure function
over an injected ``FsView``), and build that root in the launcher's new mount
namespace (``enter``): a tmpfs root, ``pivot_root``, bind mounts, a fresh
``/proc`` when a new PID namespace was entered, and the old root detached.
Paths that are not listed, and the Unix sockets in them (a session bus, a
container engine, an ssh agent), do not exist for the server, which a network
namespace alone does not achieve. Landlock still decides what the server may
do with what it sees. This module must not decide which paths to expose (the
spec does) and ``enter`` must only run in the launcher child.
"""

from __future__ import annotations

import errno
import os
import posixpath
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final, Protocol

from mcp_relay.sandbox import syscalls

MAX_SYMLINKS: Final = 40
"""The kernel's own limit on symlinks followed in one lookup (ELOOP)."""
OLD_ROOT: Final = "/.oldroot"
PROC: Final = "/proc"


class FsView(Protocol):
    """The host filesystem as ``layout`` reads it."""

    def readlink(self, path: str) -> str | None:
        """The link text if ``path`` is a symlink, else None."""
        ...

    def kind(self, path: str) -> str | None:
        """``"dir"``, ``"file"`` or None when absent, ``path`` holding no symlink."""
        ...


@dataclass(frozen=True, slots=True)
class Layout:
    binds: tuple[tuple[str, str], ...]
    """``(path, kind)`` for each host path bound at the same place, outermost before nested."""
    links: tuple[tuple[str, str], ...]
    """``(path, text)`` for each symlink recreated so listed paths resolve as on the host."""


def resolve(path: str, fs: FsView) -> tuple[str, tuple[tuple[str, str], ...]]:
    """``path`` with every symlink resolved, and the symlinks passed on the way."""
    pending = [part for part in posixpath.normpath(path).split("/") if part]
    current = "/"
    passed: list[tuple[str, str]] = []
    while pending:
        part = pending.pop(0)
        if part == ".":
            continue
        if part == "..":
            current = posixpath.dirname(current)
            continue
        candidate = posixpath.join(current, part)
        text = fs.readlink(candidate)
        if text is None:
            current = candidate
            continue
        if len(passed) >= MAX_SYMLINKS:
            raise OSError(errno.ELOOP, f"too many symlinks resolving {path}")
        passed.append((candidate, text))
        pending = [p for p in text.split("/") if p] + pending
        if text.startswith("/"):
            current = "/"
    return current, tuple(passed)


def _inside(path: str, roots: Iterable[str]) -> bool:
    return any(path == root or path.startswith(root.rstrip("/") + "/") for root in roots)


def layout(paths: Iterable[str], fs: FsView, also_resolve: Iterable[str] = ()) -> Layout:
    """The binds and symlinks that make ``paths`` look as on the host.

    ``also_resolve`` paths (the command) get their symlinks recreated but bind
    nothing of their own. A path inside one already bound is visible through it
    and is not bound again; a symlink inside a bound path already exists there.
    """
    targets: dict[str, str] = {}
    links: dict[str, str] = {}
    for path in (*paths, *also_resolve):
        real, passed = resolve(path, fs)
        links.update(passed)
        kind = fs.kind(real)
        if kind is not None and path not in also_resolve:
            targets[real] = kind
    binds: list[tuple[str, str]] = []
    for real in sorted(targets, key=lambda p: (p.count("/"), p)):
        if not _inside(real, (bound for bound, _ in binds)):
            binds.append((real, targets[real]))
    bound = [path for path, _ in binds]
    kept = sorted(
        (path, text)
        for path, text in links.items()
        if not _inside(path, bound) and not _inside(posixpath.dirname(path), bound)
    )
    return Layout(tuple(binds), tuple(kept))


class HostFs:
    """``FsView`` over the real filesystem."""

    def readlink(self, path: str) -> str | None:
        try:
            return os.readlink(path)
        except OSError:
            return None

    def kind(self, path: str) -> str | None:
        if not os.path.lexists(path):
            return None
        return "dir" if os.path.isdir(path) else "file"


def enter(planned: Layout, *, fresh_proc: bool, base: str = "/tmp") -> None:  # noqa: S108
    """Replace this process's root with one built from ``planned`` (mount namespace only).

    ``base`` is any existing directory to mount the new root on; the mount is
    private to this namespace. ``/proc``, when listed and ``fresh_proc``, is a
    new proc mount that shows only the new PID namespace, not a bind of the
    host's, whose ``/proc/<pid>/root`` would reach the host root again.
    """
    cwd = os.getcwd()
    syscalls.mount(None, "/", None, syscalls.MS_REC | syscalls.MS_PRIVATE)
    syscalls.mount("tmpfs", base, "tmpfs", syscalls.MS_NOSUID | syscalls.MS_NODEV, "mode=0755")
    os.mkdir(base + OLD_ROOT, 0o700)
    syscalls.pivot_root(base, base + OLD_ROOT)
    os.chdir("/")
    for path, kind in planned.binds:
        if fresh_proc and path == PROC:
            os.makedirs(PROC, exist_ok=True)
            flags = syscalls.MS_NOSUID | syscalls.MS_NODEV | syscalls.MS_NOEXEC
            syscalls.mount("proc", PROC, "proc", flags)
            continue
        if kind == "dir":
            os.makedirs(path, exist_ok=True)
        else:
            os.makedirs(posixpath.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8"):
                pass
        syscalls.mount(OLD_ROOT + path, path, None, syscalls.MS_BIND | syscalls.MS_REC)
    for path, text in planned.links:
        if not os.path.lexists(path):
            os.makedirs(posixpath.dirname(path), exist_ok=True)
            os.symlink(text, path)
    syscalls.detach(OLD_ROOT)
    os.rmdir(OLD_ROOT)
    flags = syscalls.MS_REMOUNT | syscalls.MS_RDONLY | syscalls.MS_NOSUID | syscalls.MS_NODEV
    syscalls.mount(None, "/", None, flags)
    try:
        os.chdir(cwd)
    except OSError:
        os.chdir("/")
