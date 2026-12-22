"""The few raw syscalls the launcher needs, through ``ctypes``.

Responsibility: create a Landlock ruleset, add path-beneath rules, restrict
the calling process, set ``PR_SET_NO_NEW_PRIVS``, enter new namespaces with
the current uid and gid mapped to themselves, join a new session
keyring, and mount, detach and pivot the root for
``mcp_relay.sandbox.rootfs``. Each function changes the calling
process irreversibly and raises ``OSError`` on
failure. It must only be called from the launcher child, never from the
relay or a test process, and must not decide what to apply.
"""

from __future__ import annotations

import ctypes
import errno
import os
import platform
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


MS_RDONLY: Final = 1
MS_NOSUID: Final = 2
MS_NODEV: Final = 4
MS_NOEXEC: Final = 8
MS_REMOUNT: Final = 32
MS_BIND: Final = 4096
MS_REC: Final = 16384
MS_PRIVATE: Final = 1 << 18
MNT_DETACH: Final = 2
PR_SET_PDEATHSIG: Final = 1
SYS_PIVOT_ROOT: Final = {"x86_64": 155, "aarch64": 41}

SYS_KEYCTL: Final = {"x86_64": 250, "aarch64": 219}
KEYCTL_JOIN_SESSION_KEYRING: Final = 1


def mount(source: str | None, target: str, fstype: str | None, flags: int, data: str = "") -> None:
    def arg(value: str | None) -> bytes | None:
        return value.encode() if value is not None else None

    _check(
        _libc().mount(
            arg(source), target.encode(), arg(fstype), ctypes.c_ulong(flags), arg(data or None)
        )
    )


def detach(target: str) -> None:
    _check(_libc().umount2(target.encode(), MNT_DETACH))


def pivot_root(new_root: str, put_old: str) -> None:
    number = SYS_PIVOT_ROOT.get(platform.machine())
    if number is None:
        raise OSError(errno.ENOSYS, f"pivot_root number unknown for {platform.machine()}")
    _check(_libc().syscall(ctypes.c_long(number), new_root.encode(), put_old.encode()))


def join_new_session_keyring() -> None:
    """Leave the inherited session keyring for a new, empty one without a name."""
    number = SYS_KEYCTL.get(platform.machine())
    if number is None:
        raise OSError(errno.ENOSYS, f"keyctl number unknown for {platform.machine()}")
    _check(_libc().syscall(ctypes.c_long(number), ctypes.c_int(KEYCTL_JOIN_SESSION_KEYRING), None))


def kill_with_parent(signal_number: int) -> None:
    """Have the kernel send ``signal_number`` to this process when its parent exits.

    The kernel follows the thread that started this process, not the parent process: who
    embeds the relay must start servers from a thread that lives as long as they should.
    """
    _check(_libc().prctl(PR_SET_PDEATHSIG, signal_number, 0, 0, 0))
