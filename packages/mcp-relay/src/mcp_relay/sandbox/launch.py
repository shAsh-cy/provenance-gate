"""Sandbox launcher: ``python -I -m mcp_relay.sandbox.launch --spec-fd N -- command args...``.

Responsibility: read a ``SandboxSpec`` as JSON from the inherited pipe ``N``
(so resolved environment values never appear in argv, ``/proc/<pid>/cmdline``
or on disk), probe the kernel, plan with ``mcp_relay.sandbox.plan``, apply the
plan to this process (new session, rlimits, user and network namespaces,
``PR_SET_NO_NEW_PRIVS``, Landlock), write exactly one JSON line
``{"provgate_sandbox": {"applied": [...], "missing": [...], "landlock_abi": N}}``
to stderr, then exec the command with exactly ``spec.env``. In ``required``
mode a missing or failed protection means exit code 71 without exec. It also
provides ``build_launch_argv`` for the relay side. It must never print an
environment value and must not decide policy beyond the plan.
"""

from __future__ import annotations

import os
import resource
import sys
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Final, NoReturn, Protocol

from mcp_relay.sandbox import plan as sandbox_plan
from mcp_relay.sandbox import syscalls
from mcp_relay.sandbox.plan import EXIT_REFUSED, Capabilities, SandboxPlan
from mcp_relay.sandbox.probe import launch_capabilities
from mcp_relay.sandbox.spec import RLimitSpec, SandboxSpec

LAUNCH_MODULE: Final = "mcp_relay.sandbox.launch"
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
    return [python, "-I", "-m", LAUNCH_MODULE, "--spec-fd", str(spec_fd), "--", command, *args]


def parse_argv(argv: Sequence[str]) -> tuple[int, list[str]]:
    """``(spec_fd, command)`` from ``--spec-fd N -- command args...``."""
    if len(argv) < 4 or argv[0] != "--spec-fd" or argv[2] != "--":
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
    if os.getsid(0) != os.getpid():
        os.setsid()


def steps(planned: SandboxPlan) -> list[tuple[tuple[str, ...], Step]]:
    """The protections of ``planned`` as named steps, in the order they must run.

    Namespaces come before rlimits so ``RLIMIT_NPROC`` is counted inside the
    new user namespace, and before Landlock because writing the uid and gid
    maps needs ``/proc``, which Landlock may then deny.
    """
    out: list[tuple[tuple[str, ...], Step]] = [((sandbox_plan.NEW_SESSION,), new_session)]
    entered: list[bool] = []

    def enter(flags: int) -> None:
        syscalls.enter_namespaces(flags)
        entered.append(True)

    if planned.network_namespace:
        out.append(
            (
                (sandbox_plan.USER_NAMESPACE, sandbox_plan.NETWORK_NAMESPACE),
                lambda: enter(os.CLONE_NEWNET),
            )
        )
    elif planned.user_namespace:
        out.append(((sandbox_plan.USER_NAMESPACE,), lambda: enter(0)))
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
    sys.exit(run(sys.argv[1:], launch_capabilities, lambda p: apply_steps(steps(p)), exec_command))


if __name__ == "__main__":
    main()
