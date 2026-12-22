"""The launcher with its effects injected: argv, spec pipe, refusal, report line, exec."""

import json
import os
import resource
import subprocess
import sys

import pytest
from mcp_relay.sandbox import launch
from mcp_relay.sandbox import plan as p
from mcp_relay.sandbox.spec import RLimitSpec, SandboxSpec

FULL = p.Capabilities(
    landlock_abi=3,
    user_namespace=True,
    network_namespace=True,
    no_new_privs=True,
    mount_namespace=True,
    pid_namespace=True,
    ipc_namespace=True,
    session_keyring=True,
)
NONE = p.Capabilities(
    landlock_abi=0,
    user_namespace=False,
    network_namespace=False,
    no_new_privs=False,
    mount_namespace=False,
    pid_namespace=False,
    ipc_namespace=False,
    session_keyring=False,
)


class ExecCalledError(Exception):
    def __init__(self, file, args, env):
        super().__init__(file)
        self.file, self.argv, self.env = file, list(args), env


def fake_exec(file, args, env):
    raise ExecCalledError(file, args, env)


def spec_fd(spec: SandboxSpec) -> int:
    r, w = os.pipe()
    os.write(w, spec.to_json().encode())
    os.close(w)
    return r


def report_of(capfd) -> dict:
    lines = [line for line in capfd.readouterr().err.splitlines() if line]
    assert len(lines) == 1
    return json.loads(lines[0])["provgate_sandbox"]


def run(spec, caps, apply=lambda plan: (), execute=fake_exec, command=("/bin/true", "-x")):
    fd = spec_fd(spec)
    return launch.run(["--spec-fd", str(fd), "--", *command], lambda: caps, apply, execute)


def test_build_launch_argv_keeps_the_spec_out_of_argv():
    argv = launch.build_launch_argv(7, "/usr/bin/server", ["--flag"], python="/py")
    assert argv == [
        "/py",
        "-I",
        "-m",
        "mcp_relay.sandbox.launch",
        "--spec-fd",
        "7",
        "--",
        "/usr/bin/server",
        "--flag",
    ]
    assert argv[5] == "7"


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--spec-fd", "3", "--"],
        ["--fd", "3", "--", "x"],
        ["--spec-fd", "3", "x", "y"],
        ["--spec-fd", "three", "--", "x"],
    ],
)
def test_parse_argv_rejects_malformed(argv):
    with pytest.raises(launch.UsageError):
        launch.parse_argv(argv)


def test_parse_argv():
    assert launch.parse_argv(["--spec-fd", "3", "--", "a", "b"]) == (3, ["a", "b"])


def test_read_spec_reads_to_eof_and_closes():
    spec = SandboxSpec(env=(("K", "v"),))
    fd = spec_fd(spec)
    assert launch.read_spec(fd) == spec
    with pytest.raises(OSError, match="Bad file descriptor"):
        os.fstat(fd)


def test_read_spec_rejects_garbage():
    r, w = os.pipe()
    os.write(w, b"{not json")
    os.close(w)
    with pytest.raises(launch.UsageError):
        launch.read_spec(r)


def test_read_spec_rejects_oversized(monkeypatch):
    monkeypatch.setattr(launch, "MAX_SPEC_BYTES", 10)
    with pytest.raises(launch.UsageError):
        launch.read_spec(spec_fd(SandboxSpec()))


def test_full_capabilities_exec_with_exactly_the_spec_env(capfd):
    spec = SandboxSpec(env=(("ONLY", "this"),))
    with pytest.raises(ExecCalledError) as caught:
        run(spec, FULL)
    assert caught.value.file == "/bin/true"
    assert caught.value.argv == ["/bin/true", "-x"]
    assert caught.value.env == {"ONLY": "this"}
    report = report_of(capfd)
    assert report["missing"] == []
    assert report["landlock_abi"] == 3
    assert "landlock_filesystem" in report["applied"]
    assert "this" not in json.dumps(report)


def test_required_with_missing_protection_exits_71_without_exec_or_apply(capfd):
    applied = []
    code = run(SandboxSpec(mode="required"), NONE, apply=applied.append)
    assert code == p.EXIT_REFUSED == 71
    assert applied == []
    report = report_of(capfd)
    assert set(report["missing"]) == {
        "network_namespace",
        "private_root",
        "pid_namespace",
        "ipc_namespace",
        "session_keyring",
        "no_new_privs",
        "landlock_filesystem",
    }
    assert report["landlock_abi"] == 0


def test_lower_abi_is_reported_not_skipped(capfd):
    caps = p.Capabilities(
        landlock_abi=1,
        user_namespace=True,
        network_namespace=True,
        no_new_privs=True,
        mount_namespace=True,
        pid_namespace=True,
        ipc_namespace=True,
        session_keyring=True,
    )
    seen = []

    def apply(plan):
        seen.append(plan)
        return ()

    with pytest.raises(ExecCalledError):
        run(SandboxSpec(read_only=("/usr",)), caps, apply=apply)
    assert seen[0].landlock is not None
    assert seen[0].landlock.abi == 1
    report = report_of(capfd)
    assert "landlock_filesystem" in report["applied"]
    assert report["landlock_abi"] == 1


def test_best_effort_starts_and_reports_missing(capfd):
    with pytest.raises(ExecCalledError):
        run(SandboxSpec(mode="best_effort"), NONE)
    report = report_of(capfd)
    assert "landlock_filesystem" in report["missing"]


def test_failed_step_in_required_mode_refuses(capfd):
    code = run(SandboxSpec(mode="required"), FULL, apply=lambda plan: ("landlock_filesystem",))
    assert code == 71
    report = report_of(capfd)
    assert report["missing"] == ["landlock_filesystem"]
    assert "landlock_filesystem" not in report["applied"]


def test_failed_step_in_best_effort_mode_starts(capfd):
    with pytest.raises(ExecCalledError):
        run(SandboxSpec(mode="best_effort"), FULL, apply=lambda plan: ("no_new_privs",))
    assert report_of(capfd)["missing"] == ["no_new_privs"]


def test_failed_rlimits_in_off_mode_still_starts(capfd):
    with pytest.raises(ExecCalledError):
        run(SandboxSpec(mode="off"), NONE, apply=lambda plan: ("rlimits",))
    assert report_of(capfd)["missing"] == ["rlimits"]


def test_usage_error_exits_64(capfd):
    assert launch.run(["--spec-fd"], lambda: FULL, lambda plan: (), fake_exec) == 64
    assert "UsageError" in capfd.readouterr().err


def test_unreadable_spec_fd_exits_64(capfd):
    r, w = os.pipe()
    os.close(r)
    os.close(w)
    assert (
        launch.run(["--spec-fd", str(r), "--", "x"], lambda: FULL, lambda plan: (), fake_exec) == 64
    )


def test_exec_failure_exits_127(capfd):
    def failing(file, args, env):
        raise FileNotFoundError(file)

    assert run(SandboxSpec(), FULL, execute=failing) == 127


def test_steps_run_namespaces_before_rlimits_and_landlock_last():
    planned = p.plan(SandboxSpec(read_only=("/usr",)), FULL)
    names = [names for names, _ in launch.steps(planned)]
    assert names == [
        ("new_session",),
        ("user_namespace", "network_namespace", "private_root", "pid_namespace", "ipc_namespace"),
        ("private_root",),
        ("session_keyring",),
        ("rlimits",),
        ("no_new_privs",),
        ("landlock_filesystem",),
    ]


def test_steps_for_host_network_enter_no_network_namespace():
    planned = p.plan(SandboxSpec(network="host"), FULL)
    names = [names for names, _ in launch.steps(planned)]
    assert ("user_namespace", "private_root", "pid_namespace", "ipc_namespace") in names
    assert all("network_namespace" not in n for n in names)


def test_steps_off_mode():
    planned = p.plan(SandboxSpec(mode="off"), FULL)
    assert [n for n, _ in launch.steps(planned)] == [("new_session",), ("rlimits",)]


def test_apply_steps_collects_failures():
    def boom():
        raise OSError("no")

    failed = launch.apply_steps([(("a",), lambda: None), (("b", "c"), boom)])
    assert failed == ("b", "c")


def test_settle_without_failures_is_identity():
    planned = p.plan(SandboxSpec(), FULL)
    assert launch.settle(planned, (), "required") is planned


def test_set_rlimits_rejects_impossible_values_as_oserror():
    # In a process of its own: the limits set before the bad one cannot be lifted again.
    code = (
        "from mcp_relay.sandbox import launch; from mcp_relay.sandbox.spec import RLimitSpec\n"
        "try: launch.set_rlimits(RLimitSpec(open_files=-5))\n"
        "except OSError as exc: print('OSError', exc)"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert done.stdout.startswith("OSError")
    assert "negative" in done.stdout


@pytest.mark.slow
def test_set_rlimits_in_a_child_process():
    pid = os.fork()
    if pid == 0:  # pragma: no cover - child
        try:
            launch.set_rlimits(
                RLimitSpec(address_space_mb=1024, open_files=64, processes=4096, cpu_seconds=30)
            )
            ok = resource.getrlimit(resource.RLIMIT_NOFILE) == (64, 64)
            ok = ok and resource.getrlimit(resource.RLIMIT_CPU) == (30, 30)
            launch.new_session()
            launch.new_session()
            os._exit(0 if ok else 1)
        except BaseException:
            os._exit(2)
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 0


@pytest.mark.slow
@pytest.mark.parametrize("in_user_namespace", [False, True])
def test_process_limit_is_set_only_inside_a_user_namespace(in_user_namespace: bool) -> None:
    before = resource.getrlimit(resource.RLIMIT_NPROC)
    pid = os.fork()
    if pid == 0:  # pragma: no cover - child
        try:
            limits = RLimitSpec(address_space_mb=4096, open_files=128, processes=7, cpu_seconds=60)
            launch.set_rlimits(limits, in_user_namespace=in_user_namespace)
            nproc = resource.getrlimit(resource.RLIMIT_NPROC)
            expected = (7, 7) if in_user_namespace else before
            os._exit(0 if nproc == expected else 1)
        except BaseException:
            os._exit(2)
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 0


def test_the_fd_written_into_the_spec_slot_is_the_one_the_launcher_reads() -> None:
    argv = launch.build_launch_argv(-1, "/bin/server", ["--stdio"])
    argv[launch.spec_fd_slot(argv)] = "7"
    after_module = argv[argv.index(launch.LAUNCH_MODULE) + 1 :]
    assert launch.parse_argv(after_module) == (7, ["/bin/server", "--stdio"])
