"""The raw syscalls, each applied in a forked child so the test process stays unrestricted.

A child reports through its exit code: 0 means every expectation held.
"""

import os

import pytest
from mcp_relay.sandbox import plan as p
from mcp_relay.sandbox import syscalls
from mcp_relay.sandbox.probe import landlock_abi
from mcp_relay.sandbox.spec import SandboxSpec


def in_child(body) -> int:
    pid = os.fork()
    if pid == 0:  # pragma: no cover - runs in the forked child
        try:
            os._exit(0 if body() else 1)
        except BaseException:
            os._exit(2)
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status)


def read_ok(path) -> bool:
    try:
        with open(path, encoding="utf-8") as handle:
            handle.read()
    except PermissionError:
        return False
    return True


@pytest.mark.skipif(landlock_abi() < 1, reason="kernel without Landlock")
@pytest.mark.slow
def test_landlock_at_the_reported_abi_denies_reads_outside_the_rules(tmp_path):
    allowed, outside = tmp_path / "allowed", tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    (allowed / "a.txt").write_text("a")
    (outside / "b.txt").write_text("b")
    single_file = tmp_path / "single.txt"
    single_file.write_text("s")
    landlock = p.landlock_plan(
        SandboxSpec(read_only=(str(allowed), str(single_file), str(tmp_path / "absent"))),
        landlock_abi(),
    )

    def body():
        syscalls.set_no_new_privs()
        syscalls.restrict_landlock(landlock)
        return (
            read_ok(allowed / "a.txt") and read_ok(single_file) and not read_ok(outside / "b.txt")
        )

    assert in_child(body) == 0


@pytest.mark.skipif(landlock_abi() < 1, reason="kernel without Landlock")
@pytest.mark.slow
def test_landlock_read_only_rule_denies_writes(tmp_path):
    landlock = p.landlock_plan(SandboxSpec(read_only=(str(tmp_path),)), landlock_abi())

    def body():
        syscalls.set_no_new_privs()
        syscalls.restrict_landlock(landlock)
        try:
            (tmp_path / "new.txt").write_text("x")
        except PermissionError:
            return True
        return False

    assert in_child(body) == 0


@pytest.mark.slow
def test_landlock_failure_raises_oserror():
    bad = p.LandlockPlan(abi=1, handled_access=0, rules=())

    def body():
        try:
            syscalls.restrict_landlock(bad)
        except OSError:
            return True
        return False

    assert in_child(body) == 0


@pytest.mark.slow
def test_namespaces_map_the_current_ids():
    uid, gid = os.getuid(), os.getgid()

    def body():
        syscalls.enter_namespaces(os.CLONE_NEWNET)
        with open("/proc/self/uid_map", encoding="ascii") as handle:
            mapped = handle.read().split()
        return os.getuid() == uid and os.getgid() == gid and mapped[:3] == [str(uid)] * 2 + ["1"]

    assert in_child(body) == 0
