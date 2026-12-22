"""Sandbox launcher: ``python -I -m mcp_relay.sandbox.launch --spec-fd N -- command args...``.

Responsibility: read a ``SandboxSpec`` as JSON from the inherited pipe ``N``
(so resolved environment values never appear in argv, ``/proc/<pid>/cmdline``
or on disk), probe the kernel, plan with ``mcp_relay.sandbox.plan``, apply the
plan to this process (new session; user, network, mount and PID namespaces;
a private root holding only the listed paths; rlimits;
``PR_SET_NO_NEW_PRIVS``; Landlock), write exactly one JSON line
``{"provgate_sandbox": {"applied": [...], "missing": [...], "landlock_abi": N}}``
to stderr, then exec the command with exactly ``spec.env``. In ``required``
mode a missing or failed protection means exit code 71 without exec. It also
provides ``build_launch_argv`` for the relay side. It must never print an
environment value and must not decide policy beyond the plan.
"""

from __future__ import annotations

import os
import resource
import signal
import sys
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Final, NoReturn, Protocol

from mcp_relay.sandbox import plan as sandbox_plan
from mcp_relay.sandbox import rootfs, syscalls
from mcp_relay.sandbox.plan import EXIT_REFUSED, Capabilities, SandboxPlan
from mcp_relay.sandbox.probe import launch_capabilities
from mcp_relay.sandbox.spec import RLimitSpec, SandboxSpec

LAUNCH_MODULE: Final = "mcp_relay.sandbox.launch"
SPEC_FD_FLAG: Final = "--spec-fd"
EXIT_USAGE: Final = 64
EXIT_EXEC_FAILED: Final = 127
MAX_SPEC_BYTES: Final = 1 << 20

type Step = Callable[[], None]


class Executor(Protocol):
    def __call__(self, file: str, args: Sequence[str], env: dict[str, str], /) -> NoReturn: ...


class UsageError(Exception):
    """The launcher was invoked with malformed arguments or spec."""


def build_launch_argv(
    spec_fd: int, command: str, args: Sequence[str], python: str = sys.executable
) -> list[str]:
    """The argv that runs ``command args`` through the launcher, the spec read from ``spec_fd``.

    ``-I`` keeps the launcher's interpreter from reading ``PYTHON*`` variables,
    the user site directory or the working directory.
    """
    return [python, "-I", "-m", LAUNCH_MODULE, SPEC_FD_FLAG, str(spec_fd), "--", command, *args]


def spec_fd_slot(argv: Sequence[str]) -> int:
    """Index in ``argv`` (from ``build_launch_argv``) of the spec fd number."""
    return list(argv).index(SPEC_FD_FLAG) + 1


def parse_argv(argv: Sequence[str]) -> tuple[int, list[str]]:
    """``(spec_fd, command)`` from ``--spec-fd N -- command args...``."""
    if len(argv) < 4 or argv[0] != SPEC_FD_FLAG or argv[2] != "--":
        raise UsageError("usage: --spec-fd N -- command [args...]")
    try:
        fd = int(argv[1])
    except ValueError as exc:
        raise UsageError("spec fd is not an integer") from exc
    return fd, list(argv[3:])


def read_spec(fd: int) -> SandboxSpec:
    """Read the spec JSON from ``fd`` until EOF, then close it."""
    chunks: list[bytes] = []
    size = 0
    try:
        while chunk := os.read(fd, 65536):
            size += len(chunk)
            if size > MAX_SPEC_BYTES:
                raise UsageError("spec too large")
            chunks.append(chunk)
    finally:
        os.close(fd)
    try:
        return SandboxSpec.from_json(b"".join(chunks).decode("utf-8"))
    except (ValueError, KeyError, TypeError) as exc:
        raise UsageError("spec is not a valid SandboxSpec") from exc


def set_rlimits(limits: RLimitSpec, *, in_user_namespace: bool = True) -> None:
    """Lower soft and hard limits to ``limits`` (never above the current hard limit).

    ``RLIMIT_NPROC`` counts every task of the user's uid in its user namespace.
    Outside a new user namespace that is every process and thread the user runs,
    so the limit would stop the server from starting threads while limiting
    nothing of its own; it is set only inside one.
    """
    chosen = [
        (resource.RLIMIT_AS, limits.address_space_mb * 1024 * 1024),
        (resource.RLIMIT_NOFILE, limits.open_files),
        (resource.RLIMIT_CPU, limits.cpu_seconds),
        (resource.RLIMIT_FSIZE, limits.file_size_mb * 1024 * 1024),
    ]
    if in_user_namespace:
        chosen.append((resource.RLIMIT_NPROC, limits.processes))
    for which, value in chosen:
        _, hard = resource.getrlimit(which)
        bounded = value if hard == resource.RLIM_INFINITY else min(value, hard)
        try:
            resource.setrlimit(which, (bounded, bounded))
        except ValueError as exc:
            raise OSError(str(exc)) from exc


def new_session() -> None:
    """Lead a session, and die with the relay that started this process."""
    if os.getsid(0) != os.getpid():
        os.setsid()
    syscalls.kill_with_parent(signal.SIGKILL)


def steps(planned: SandboxPlan, command: str = "") -> list[tuple[tuple[str, ...], Step]]:
    """The protections of ``planned`` as named steps, in the order they must run.

    Namespaces come before rlimits so ``RLIMIT_NPROC`` is counted inside the
    new user namespace, and before Landlock because writing the uid and gid
    maps needs ``/proc``, which Landlock may then deny. With a PID namespace
    the launcher forks there: the child, process 1 of the new namespace, goes
    on to exec the server; the parent only waits for it. The private root is
    built after the fork so its ``/proc`` shows the new namespace. The session
    keyring is joined inside the user namespace, which has its own user keyring.
    """
    out: list[tuple[tuple[str, ...], Step]] = [((sandbox_plan.NEW_SESSION,), new_session)]
    entered: list[bool] = []
    flags = 0
    names: list[str] = [sandbox_plan.USER_NAMESPACE]
    for wanted, flag, name in (
        (planned.network_namespace, os.CLONE_NEWNET, sandbox_plan.NETWORK_NAMESPACE),
        (planned.private_root, os.CLONE_NEWNS, sandbox_plan.PRIVATE_ROOT),
        (planned.pid_namespace, os.CLONE_NEWPID, sandbox_plan.PID_NAMESPACE),
        (planned.ipc_namespace, os.CLONE_NEWIPC, sandbox_plan.IPC_NAMESPACE),
    ):
        if wanted:
            flags |= flag
            names.append(name)

    def enter() -> None:
        syscalls.enter_namespaces(flags)
        # The kernel forgets this when a process gains capabilities, as it just did.
        syscalls.kill_with_parent(signal.SIGKILL)
        entered.append(True)
        if flags & os.CLONE_NEWPID:
            become_init()

    if flags or planned.user_namespace:
        out.append((tuple(names), enter))
    if planned.private_root:
        resolve = (command,) if command.startswith("/") else ()

        def build_root() -> None:
            view = rootfs.layout(planned.visible, rootfs.HostFs(), also_resolve=resolve)
            rootfs.enter(view, fresh_proc=planned.pid_namespace)

        out.append(((sandbox_plan.PRIVATE_ROOT,), build_root))
    if planned.session_keyring:
        out.append(((sandbox_plan.SESSION_KEYRING,), syscalls.join_new_session_keyring))
    out.append(
        (
            (sandbox_plan.RLIMITS,),
            lambda: set_rlimits(planned.rlimits, in_user_namespace=bool(entered)),
        )
    )
    if planned.no_new_privs:
        out.append(((sandbox_plan.NO_NEW_PRIVS,), syscalls.set_no_new_privs))
    landlock = planned.landlock
    if landlock is not None:
        out.append(((sandbox_plan.LANDLOCK,), lambda: syscalls.restrict_landlock(landlock)))
    return out


def become_init() -> None:
    """Fork into the new PID namespace; only the child returns.

    The parent stays outside, waits, and exits with the child's status. The
    child dies with the parent (``PR_SET_PDEATHSIG``): as process 1 it ignores
    signals it has no handler for, so the relay's SIGTERM ends the parent and
    the kernel then kills the child.
    """
    pid = os.fork()
    if pid == 0:
        syscalls.kill_with_parent(signal.SIGKILL)
        return
    for fd in (0, 1):
        os.close(fd)
    _, status = os.waitpid(pid, 0)
    code = os.waitstatus_to_exitcode(status)
    os._exit(code if code >= 0 else 128 - code)


def apply_steps(named: Sequence[tuple[tuple[str, ...], Step]]) -> tuple[str, ...]:
    """Run every step; return the protection names of those that failed."""
    failed: list[str] = []
    for names, step in named:
        try:
            step()
        except OSError:
            failed.extend(names)
    return tuple(failed)


def settle(planned: SandboxPlan, failed: tuple[str, ...], mode: str) -> SandboxPlan:
    """``planned`` after application: failed protections move to ``missing``."""
    failed = tuple(dict.fromkeys(failed))
    if not failed:
        return planned
    return replace(
        planned,
        applied=tuple(name for name in planned.applied if name not in failed),
        missing=(*planned.missing, *failed),
        refuse=planned.refuse or mode == "required",
    )


def report(line: str) -> None:
    os.write(2, (line + "\n").encode("utf-8"))


def run(
    argv: Sequence[str],
    probe: Callable[[], Capabilities],
    apply: Callable[[SandboxPlan], tuple[str, ...]],
    execute: Executor,
) -> int:
    """The launcher with its effects injected. Returns an exit code unless it execs."""
    try:
        fd, command = parse_argv(argv)
        spec = read_spec(fd)
    except (UsageError, OSError) as exc:
        os.write(2, f"provgate sandbox launcher: {type(exc).__name__}\n".encode())
        return EXIT_USAGE
    planned = sandbox_plan.plan(spec, probe())
    if not planned.refuse:
        planned = settle(planned, apply(planned), spec.mode)
    report(planned.report_line())
    if planned.refuse:
        return EXIT_REFUSED
    try:
        execute(command[0], command, dict(spec.env))
    except OSError:
        return EXIT_EXEC_FAILED


def exec_command(file: str, args: Sequence[str], env: dict[str, str], /) -> NoReturn:
    os.execvpe(file, list(args), env)  # noqa: S606 - exec without a shell is the intent


def main() -> NoReturn:  # pragma: no cover - replaces the process image
    args = sys.argv[1:]
    command = args[3] if len(args) > 3 else ""
    sys.exit(run(args, launch_capabilities, lambda p: apply_steps(steps(p, command)), exec_command))


if __name__ == "__main__":
    main()
