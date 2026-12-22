"""Decide which sandbox protections to apply, as a pure function.

Responsibility: given a ``SandboxSpec`` and the capabilities the kernel
reported, produce the plan the launcher carries out: the Landlock access
masks for the reported ABI (rights the ABI does not know are dropped, as the
kernel documentation's best-effort pattern prescribes), whether to create a
network namespace, which protections are applied and which are missing, and
whether to refuse. Nothing is silently skipped: every requested protection is
either in ``applied`` or in ``missing``. This module must not make syscalls,
touch the filesystem or read the environment.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Final

from mcp_relay.sandbox.spec import RLimitSpec, SandboxSpec

# Landlock filesystem access rights (include/uapi/linux/landlock.h).
ACCESS_FS_EXECUTE: Final = 1 << 0
ACCESS_FS_WRITE_FILE: Final = 1 << 1
ACCESS_FS_READ_FILE: Final = 1 << 2
ACCESS_FS_READ_DIR: Final = 1 << 3
ACCESS_FS_REMOVE_DIR: Final = 1 << 4
ACCESS_FS_REMOVE_FILE: Final = 1 << 5
ACCESS_FS_MAKE_CHAR: Final = 1 << 6
ACCESS_FS_MAKE_DIR: Final = 1 << 7
ACCESS_FS_MAKE_REG: Final = 1 << 8
ACCESS_FS_MAKE_SOCK: Final = 1 << 9
ACCESS_FS_MAKE_FIFO: Final = 1 << 10
ACCESS_FS_MAKE_BLOCK: Final = 1 << 11
ACCESS_FS_MAKE_SYM: Final = 1 << 12
ACCESS_FS_REFER: Final = 1 << 13
ACCESS_FS_TRUNCATE: Final = 1 << 14
ACCESS_FS_IOCTL_DEV: Final = 1 << 15

ACCESS_FS_ABI_1: Final = (1 << 13) - 1
"""Every right ABI 1 knows: EXECUTE through MAKE_SYM."""

RIGHTS_ADDED_BY_ABI: Final = {
    2: ACCESS_FS_REFER,
    3: ACCESS_FS_TRUNCATE,
    5: ACCESS_FS_IOCTL_DEV,
}

ACCESS_READ_ONLY: Final = ACCESS_FS_EXECUTE | ACCESS_FS_READ_FILE | ACCESS_FS_READ_DIR
ACCESS_FILE_ONLY: Final = (
    ACCESS_FS_EXECUTE
    | ACCESS_FS_WRITE_FILE
    | ACCESS_FS_READ_FILE
    | ACCESS_FS_TRUNCATE
    | ACCESS_FS_IOCTL_DEV
)
"""Rights that a rule on a regular file (not a directory) may carry."""

LANDLOCK: Final = "landlock_filesystem"
NETWORK_NAMESPACE: Final = "network_namespace"
NO_NEW_PRIVS: Final = "no_new_privs"
USER_NAMESPACE: Final = "user_namespace"
PRIVATE_ROOT: Final = "private_root"
"""A root holding only the listed paths (mount namespace, ``pivot_root``)."""
PID_NAMESPACE: Final = "pid_namespace"
"""Own process ids: the server cannot see or signal the user's other processes."""
IPC_NAMESPACE: Final = "ipc_namespace"
"""Own System V shared memory, semaphores and message queues, and POSIX message queues."""
SESSION_KEYRING: Final = "session_keyring"
"""A new, empty session keyring instead of the one inherited from the user's session."""
RLIMITS: Final = "rlimits"
NEW_SESSION: Final = "new_session"
SCRUBBED_ENVIRONMENT: Final = "scrubbed_environment"

ALWAYS_APPLIED: Final = (NEW_SESSION, RLIMITS, SCRUBBED_ENVIRONMENT)

REPORT_KEY: Final = "provgate_sandbox"
EXIT_REFUSED: Final = 71
"""Launcher exit code when ``mode == "required"`` and a protection is missing (EX_OSERR)."""


@dataclass(frozen=True, slots=True)
class Capabilities:
    """What the kernel grants this unprivileged user, as probed at launch."""

    landlock_abi: int
    user_namespace: bool
    network_namespace: bool
    no_new_privs: bool
    mount_namespace: bool
    pid_namespace: bool
    ipc_namespace: bool
    session_keyring: bool


@dataclass(frozen=True, slots=True)
class LandlockRule:
    path: str
    access: int


@dataclass(frozen=True, slots=True)
class LandlockPlan:
    abi: int
    handled_access: int
    rules: tuple[LandlockRule, ...]


@dataclass(frozen=True, slots=True)
class SandboxPlan:
    """What the launcher does before exec, in the order it does it."""

    rlimits: RLimitSpec
    env: tuple[tuple[str, str], ...]
    user_namespace: bool
    network_namespace: bool
    no_new_privs: bool
    landlock: LandlockPlan | None
    private_root: bool
    visible: tuple[str, ...]
    """The paths the private root holds: the spec's read-only and read-write paths."""
    pid_namespace: bool
    ipc_namespace: bool
    session_keyring: bool
    applied: tuple[str, ...]
    missing: tuple[str, ...]
    landlock_abi: int
    refuse: bool

    def report_line(self) -> str:
        """The single JSON line the launcher writes to stderr. Holds no env values."""
        return report_line(self.applied, self.missing, self.landlock_abi)


def report_line(applied: tuple[str, ...], missing: tuple[str, ...], landlock_abi: int) -> str:
    body = {"applied": list(applied), "missing": list(missing), "landlock_abi": landlock_abi}
    return json.dumps({REPORT_KEY: body}, sort_keys=True, separators=(",", ":"))


def handled_access(abi: int) -> int:
    """Every filesystem right Landlock ABI ``abi`` can restrict; 0 when Landlock is absent."""
    if abi < 1:
        return 0
    mask = ACCESS_FS_ABI_1
    for version, right in RIGHTS_ADDED_BY_ABI.items():
        if abi >= version:
            mask |= right
    return mask


def landlock_plan(spec: SandboxSpec, abi: int) -> LandlockPlan:
    """Rules for ``spec`` at ``abi``: read-only paths get read and execute, read-write all."""
    handled = handled_access(abi)
    rules = [LandlockRule(path, ACCESS_READ_ONLY & handled) for path in spec.read_only]
    rules += [LandlockRule(path, handled) for path in spec.read_write]
    return LandlockPlan(abi=abi, handled_access=handled, rules=tuple(rules))


def plan(spec: SandboxSpec, caps: Capabilities) -> SandboxPlan:
    """The protections to apply for ``spec`` given ``caps``.

    Outside ``off`` mode a user namespace is entered whenever the kernel allows
    it, even with ``network: host``, because ``RLIMIT_NPROC`` then counts only
    the sandbox's own processes instead of every process of the user. It is
    listed in ``applied`` when entered; it counts as missing only through
    ``network_namespace``, which needs it.
    """
    enforce = spec.mode != "off"
    user_ns = enforce and caps.user_namespace
    requested = {
        NETWORK_NAMESPACE: enforce and spec.network == "none",
        PRIVATE_ROOT: enforce,
        PID_NAMESPACE: enforce,
        IPC_NAMESPACE: enforce,
        SESSION_KEYRING: enforce,
        NO_NEW_PRIVS: enforce,
        LANDLOCK: enforce,
    }
    granted = {
        NETWORK_NAMESPACE: caps.user_namespace and caps.network_namespace,
        PRIVATE_ROOT: caps.user_namespace and caps.mount_namespace,
        PID_NAMESPACE: caps.user_namespace and caps.pid_namespace,
        IPC_NAMESPACE: caps.user_namespace and caps.ipc_namespace,
        SESSION_KEYRING: caps.session_keyring,
        NO_NEW_PRIVS: caps.no_new_privs,
        LANDLOCK: caps.landlock_abi >= 1 and caps.no_new_privs,
    }
    chosen = {name for name, wanted in requested.items() if wanted and granted[name]}
    missing = tuple(name for name, wanted in requested.items() if wanted and not granted[name])
    return SandboxPlan(
        rlimits=spec.rlimits,
        env=spec.env,
        user_namespace=user_ns,
        network_namespace=NETWORK_NAMESPACE in chosen,
        no_new_privs=NO_NEW_PRIVS in chosen,
        landlock=landlock_plan(spec, caps.landlock_abi) if LANDLOCK in chosen else None,
        private_root=PRIVATE_ROOT in chosen,
        visible=(*spec.read_only, *spec.read_write),
        pid_namespace=PID_NAMESPACE in chosen,
        ipc_namespace=IPC_NAMESPACE in chosen,
        session_keyring=SESSION_KEYRING in chosen,
        applied=(
            *ALWAYS_APPLIED,
            *((USER_NAMESPACE,) if user_ns else ()),
            *(name for name in requested if name in chosen),
        ),
        missing=missing,
        landlock_abi=caps.landlock_abi,
        refuse=spec.mode == "required" and bool(missing),
    )
