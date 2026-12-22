"""Probe which sandbox protections this kernel grants an unprivileged user.

Responsibility: report, without changing the calling process, the Landlock ABI
version, whether the unprivileged namespaces can be created, and whether a new
session keyring, no_new_privs and rlimits are available. Probes that change process
state run in a forked child. This module must not apply any protection to the
caller.
"""

from __future__ import annotations

import ctypes
import os
import resource
from dataclasses import dataclass

from mcp_relay.sandbox import syscalls
from mcp_relay.sandbox.plan import Capabilities

SYS_LANDLOCK_CREATE_RULESET = 444
LANDLOCK_CREATE_RULESET_VERSION = 1
PR_SET_NO_NEW_PRIVS = 38


@dataclass(frozen=True, slots=True)
class Capability:
    protection: str
    available: bool
    detail: str


def landlock_abi() -> int:
    """Highest Landlock ABI the kernel reports, or 0 when Landlock is unavailable."""
    libc = ctypes.CDLL(None, use_errno=True)
    version = int(
        libc.syscall(SYS_LANDLOCK_CREATE_RULESET, None, 0, LANDLOCK_CREATE_RULESET_VERSION)
    )
    return max(version, 0)


def _child_succeeds(flags: int) -> bool:
    pid = os.fork()
    if pid == 0:  # pragma: no cover - runs in the forked child
        try:
            os.unshare(flags)
        except OSError:
            os._exit(1)
        os._exit(0)
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status) == 0


def _no_new_privs_settable() -> bool:
    pid = os.fork()
    if pid == 0:  # pragma: no cover - runs in the forked child
        libc = ctypes.CDLL(None, use_errno=True)
        os._exit(0 if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) == 0 else 1)
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status) == 0


def _session_keyring_joinable() -> bool:
    pid = os.fork()
    if pid == 0:  # pragma: no cover - runs in the forked child
        try:
            syscalls.join_new_session_keyring()
        except OSError:
            os._exit(1)
        os._exit(0)
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status) == 0


def probe() -> list[Capability]:
    """The capability table, in a fixed order."""
    abi = landlock_abi()
    userns = _child_succeeds(os.CLONE_NEWUSER)
    netns = _child_succeeds(os.CLONE_NEWUSER | os.CLONE_NEWNET)
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    return [
        Capability("landlock_filesystem", abi >= 1, f"ABI {abi}"),
        Capability("landlock_network_ports", abi >= 4, f"needs ABI 4, kernel reports {abi}"),
        Capability("user_namespace", userns, "unshare(CLONE_NEWUSER) in a child"),
        Capability("network_namespace", netns, "unshare(CLONE_NEWUSER|CLONE_NEWNET) in a child"),
        Capability(
            "mount_namespace",
            _child_succeeds(os.CLONE_NEWUSER | os.CLONE_NEWNS),
            "unshare(CLONE_NEWUSER|CLONE_NEWNS) in a child",
        ),
        Capability(
            "pid_namespace",
            _child_succeeds(os.CLONE_NEWUSER | os.CLONE_NEWPID),
            "unshare(CLONE_NEWUSER|CLONE_NEWPID) in a child",
        ),
        Capability(
            "ipc_namespace",
            _child_succeeds(os.CLONE_NEWUSER | os.CLONE_NEWIPC),
            "unshare(CLONE_NEWUSER|CLONE_NEWIPC) in a child",
        ),
        Capability(
            "session_keyring",
            _session_keyring_joinable(),
            "keyctl(KEYCTL_JOIN_SESSION_KEYRING) in a child",
        ),
        Capability("no_new_privs", _no_new_privs_settable(), "prctl(PR_SET_NO_NEW_PRIVS)"),
        Capability("rlimits", True, f"RLIMIT_NOFILE soft {soft} hard {hard}"),
        Capability("per_host_egress", False, "out of scope (ADR 0006)"),
    ]


def launch_capabilities() -> Capabilities:
    """The capabilities the sandbox launcher plans against, probed in forked children."""
    return Capabilities(
        landlock_abi=landlock_abi(),
        user_namespace=_child_succeeds(os.CLONE_NEWUSER),
        network_namespace=_child_succeeds(os.CLONE_NEWUSER | os.CLONE_NEWNET),
        no_new_privs=_no_new_privs_settable(),
        mount_namespace=_child_succeeds(os.CLONE_NEWUSER | os.CLONE_NEWNS),
        pid_namespace=_child_succeeds(os.CLONE_NEWUSER | os.CLONE_NEWPID),
        ipc_namespace=_child_succeeds(os.CLONE_NEWUSER | os.CLONE_NEWIPC),
        session_keyring=_session_keyring_joinable(),
    )
