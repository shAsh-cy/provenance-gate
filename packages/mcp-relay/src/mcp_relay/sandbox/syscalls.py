"""The few raw syscalls the launcher needs, through ``ctypes``.

Responsibility: create a Landlock ruleset, add path-beneath rules, restrict
the calling process, set ``PR_SET_NO_NEW_PRIVS``, and enter new user and
network namespaces with the current uid and gid mapped to themselves. Each
function changes the calling process irreversibly and raises ``OSError`` on
failure. It must only be called from the launcher child, never from the
relay or a test process, and must not decide what to apply.
"""

from __future__ import annotations

import ctypes
import os
from typing import Final

from mcp_relay.sandbox.plan import ACCESS_FILE_ONLY, LandlockPlan

SYS_LANDLOCK_CREATE_RULESET: Final = 444
SYS_LANDLOCK_ADD_RULE: Final = 445
SYS_LANDLOCK_RESTRICT_SELF: Final = 446
LANDLOCK_RULE_PATH_BENEATH: Final = 1
PR_SET_NO_NEW_PRIVS: Final = 38


class _RulesetAttr(ctypes.Structure):
    _fields_ = (("handled_access_fs", ctypes.c_uint64),)


class _PathBeneathAttr(ctypes.Structure):
    _pack_ = 1
    _fields_ = (("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32))


def _libc() -> ctypes.CDLL:
    return ctypes.CDLL(None, use_errno=True)


def _check(result: int) -> int:
    if result < 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))
    return result


def set_no_new_privs() -> None:
    _check(_libc().prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0))


def enter_namespaces(extra_flags: int) -> None:
    """A new user namespace plus ``extra_flags`` namespaces; ids map to themselves.

    ``setgroups`` is denied, as an unprivileged uid and gid map requires.
    """
    uid, gid = os.getuid(), os.getgid()
    os.unshare(os.CLONE_NEWUSER | extra_flags)
    _write("/proc/self/setgroups", "deny")
    _write("/proc/self/uid_map", f"{uid} {uid} 1\n")
    _write("/proc/self/gid_map", f"{gid} {gid} 1\n")


def _write(path: str, text: str) -> None:
    with open(path, "w", encoding="ascii") as handle:
        handle.write(text)


def restrict_landlock(landlock: LandlockPlan) -> None:
    """Build the ruleset, add every existing path, and restrict this process."""
    libc = _libc()
    attr = _RulesetAttr(landlock.handled_access)
    ruleset = _check(
        libc.syscall(
            ctypes.c_long(SYS_LANDLOCK_CREATE_RULESET),
            ctypes.byref(attr),
            ctypes.c_size_t(ctypes.sizeof(attr)),
            ctypes.c_uint32(0),
        )
    )
    try:
        for rule in landlock.rules:
            _add_rule(libc, ruleset, rule.path, rule.access)
        _check(
            libc.syscall(
                ctypes.c_long(SYS_LANDLOCK_RESTRICT_SELF), ctypes.c_int(ruleset), ctypes.c_uint32(0)
            )
        )
    finally:
        os.close(ruleset)


def _add_rule(libc: ctypes.CDLL, ruleset: int, path: str, access: int) -> None:
    try:
        fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
    except FileNotFoundError:
        return  # granting nothing for an absent path is the safe direction
    try:
        if not os.path.isdir(path):
            access &= ACCESS_FILE_ONLY
        attr = _PathBeneathAttr(access, fd)
        _check(
            libc.syscall(
                ctypes.c_long(SYS_LANDLOCK_ADD_RULE),
                ctypes.c_int(ruleset),
                ctypes.c_int(LANDLOCK_RULE_PATH_BENEATH),
                ctypes.byref(attr),
                ctypes.c_uint32(0),
            )
        )
    finally:
        os.close(fd)
