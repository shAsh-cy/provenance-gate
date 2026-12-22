"""Real stdio servers through the sandbox launcher on this kernel.

Each test launches ``mcp_relay.testservers.sandbox_probe`` and asks it, from
inside the child, what it can do. An unsandboxed control shows the same
probes succeed without the sandbox, so the sandboxed assertions are not
vacuous.
"""

import ctypes
import os
import platform
import socket
import subprocess
import sys

import pytest
from mcp_relay.errors import SandboxRefusedError
from mcp_relay.sandbox.probe import landlock_abi
from mcp_relay.sandbox.spec import RLimitSpec, SandboxSpec
from mcp_relay.sandbox.syscalls import SYS_KEYCTL
from mcp_relay.testservers.sandbox_paths import PACKAGES, interpreter_paths
from mcp_relay.transports import StdioUpstream

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

PROBE = ["-m", "mcp_relay.testservers.sandbox_probe"]
LIMITS = RLimitSpec(
    address_space_mb=1536, open_files=200, processes=48, cpu_seconds=120, file_size_mb=8
)


def text_of(result):
    return result.content[0]["text"]


@pytest.fixture
def listener():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        yield server.getsockname()[1]


@pytest.fixture
def unix_listener(tmp_path):
    """A Unix socket outside every listed path, like a session bus or a container engine."""
    path = tmp_path / "outside-sock" / "bus"
    path.parent.mkdir()
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(path))
        server.listen()
        yield str(path)


@pytest.fixture
def bystander():
    """A process of this user outside the sandbox."""
    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) as proc:
        yield proc.pid
        proc.kill()


@pytest.fixture
def segment():
    """The key of a System V shared memory segment of this user."""
    libc = ctypes.CDLL(None, use_errno=True)
    key = 0x50470000 + os.getpid() % 0x10000
    ident = libc.shmget(key, 4096, 0o1600)
    assert ident >= 0
    yield key
    libc.shmctl(ident, 0, None)


@pytest.fixture
def session_key():
    """The serial number of a key in the session keyring that servers inherit."""
    libc = ctypes.CDLL(None, use_errno=True)
    add_key = {"x86_64": 248, "aarch64": 217}[platform.machine()]
    serial = libc.syscall(add_key, b"user", b"mcp-relay-test", b"host key", ctypes.c_size_t(8), -3)
    assert serial > 0
    yield serial
    libc.syscall(SYS_KEYCTL[platform.machine()], 3, serial)


@pytest.fixture
def secret(tmp_path):
    path = tmp_path / "outside" / "secret.txt"
    path.parent.mkdir()
    path.write_text("do not read")
    return path


def probe(spec=None, env=()):
    return StdioUpstream("probe", sys.executable, PROBE, sandbox=spec, env=env, timeout_seconds=30)


async def test_unsandboxed_control_can_read_and_connect(secret, listener, unix_listener, bystander):
    async with probe(env=(("PATH", "/usr/bin"),)) as up:
        assert text_of(await up.call_tool("unix_connect", {"path": unix_listener}, {})) == (
            "connected"
        )
        signalled = await up.call_tool("signal_process", {"pid": bystander}, {})
        assert text_of(signalled) == "signalled"
        assert text_of(await up.call_tool("read_path", {"path": str(secret)}, {})) == "do not read"
        planted = PACKAGES / "planted-control.txt"
        try:
            written = await up.call_tool("write_path", {"path": str(planted), "text": "x"}, {})
            assert text_of(written) == "written"
        finally:
            planted.unlink(missing_ok=True)
        connect = await up.call_tool("tcp_connect", {"host": "127.0.0.1", "port": listener}, {})
        assert text_of(connect) == "connected"


async def test_required_sandbox_enforces_every_protection(secret, listener, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    spec = SandboxSpec(
        mode="required",
        network="none",
        read_only=interpreter_paths(),
        read_write=(str(work),),
        rlimits=LIMITS,
        env=(("ONLY", "declared"), ("SECOND", "value")),
    )
    up = probe(spec)
    async with up:
        report = up.sandbox_report
        assert report is not None
        assert report.missing == ()
        assert report.landlock_abi == landlock_abi()
        assert {
            "landlock_filesystem",
            "network_namespace",
            "no_new_privs",
            "rlimits",
            "scrubbed_environment",
        } <= set(report.applied)

        # (a) a file outside read_only and read_write does not exist in the root,
        # and Landlock refuses writes to a listed read-only path that does
        denied = await up.call_tool("read_path", {"path": str(secret)}, {})
        assert text_of(denied) == "denied:ENOENT"
        planted = {"path": str(PACKAGES / "planted.txt"), "text": "x"}
        assert text_of(await up.call_tool("write_path", planted, {})) == "denied:EACCES"
        assert not (PACKAGES / "planted.txt").exists()
        written = {"path": str(work / "written.txt"), "text": "ok"}
        assert text_of(await up.call_tool("write_path", written, {})) == "written"
        assert (work / "written.txt").read_text() == "ok"
        (work / "inside.txt").write_text("allowed")
        assert (
            text_of(await up.call_tool("read_path", {"path": str(work / "inside.txt")}, {}))
            == "allowed"
        )

        # (b) no TCP to 127.0.0.1 under network: none, though the parent listens there
        connect = await up.call_tool("tcp_connect", {"host": "127.0.0.1", "port": listener}, {})
        assert text_of(connect).startswith("failed:")

        # (c) no_new_privs
        status = (await up.call_tool("proc_status", {}, {})).structured_content
        assert status["NoNewPrivs"] == "1"

        # (d) only the declared environment
        env = (await up.call_tool("environment", {}, {})).structured_content
        assert env == {"ONLY": "declared", "SECOND": "value"}

        # (e) rlimits as declared
        limits = (await up.call_tool("rlimits", {}, {})).structured_content
        assert limits == {
            "address_space": [1536 << 20, 1536 << 20],
            "open_files": [200, 200],
            "processes": [48, 48],
            "cpu_seconds": [120, 120],
            "file_size": [8 << 20, 8 << 20],
        }
        too_big = {"path": str(work / "big.bin"), "text": "x" * ((8 << 20) + 1)}
        assert text_of(await up.call_tool("write_path", too_big, {})) == "denied:EFBIG"
    assert up.identity().env_names == ("ONLY", "SECOND")


async def test_sandbox_cannot_reach_host_sockets_or_processes(unix_listener, bystander):
    """Neither a Unix socket outside the listed paths nor another process is reachable.

    The socket is in a directory Landlock does not list, but Landlock does not
    mediate ``connect``; the private root makes it absent. Signals across the
    PID namespace boundary fail because the bystander has no pid inside.
    """
    for network in ("none", "host"):
        spec = SandboxSpec(mode="required", network=network, read_only=interpreter_paths())
        async with probe(spec) as up:
            assert {"private_root", "pid_namespace"} <= set(up.sandbox_report.applied)
            sock = await up.call_tool("unix_connect", {"path": unix_listener}, {})
            assert text_of(sock) == "failed:ENOENT"
            signalled = await up.call_tool("signal_process", {"pid": bystander}, {})
            assert text_of(signalled) == "failed:ESRCH"
            seen = (await up.call_tool("processes", {}, {})).structured_content
            assert seen["pid"] == 1
            assert seen["ppid"] == 0
            assert seen["visible"] == [1]
            assert os.getpid() not in seen["visible"]


async def test_sandbox_shares_neither_shared_memory_nor_the_session_keyring(segment, session_key):
    async with probe(env=(("PATH", "/usr/bin"),)) as up:
        assert text_of(await up.call_tool("shared_memory", {"key": segment}, {})) == "found"
        assert text_of(await up.call_tool("read_key", {"serial": session_key}, {})) == "host key"
    for network in ("none", "host"):
        spec = SandboxSpec(mode="required", network=network, read_only=interpreter_paths())
        async with probe(spec) as up:
            assert {"ipc_namespace", "session_keyring"} <= set(up.sandbox_report.applied)
            found = await up.call_tool("shared_memory", {"key": segment}, {})
            assert text_of(found) == "failed:ENOENT"
            read = await up.call_tool("read_key", {"serial": session_key}, {})
            assert text_of(read) == "failed:EACCES"


async def test_host_network_keeps_landlock(secret, listener):
    spec = SandboxSpec(mode="required", network="host", read_only=interpreter_paths())
    async with probe(spec) as up:
        assert "network_namespace" not in up.sandbox_report.applied
        connect = await up.call_tool("tcp_connect", {"host": "127.0.0.1", "port": listener}, {})
        assert text_of(connect) == "connected"
        denied = await up.call_tool("read_path", {"path": str(secret)}, {})
        assert text_of(denied) == "denied:ENOENT"
        planted = {"path": str(PACKAGES / "planted.txt"), "text": "x"}
        assert text_of(await up.call_tool("write_path", planted, {})) == "denied:EACCES"


async def test_required_refuses_when_a_protection_fails():
    spec = SandboxSpec(
        mode="required", read_only=interpreter_paths(), rlimits=RLimitSpec(open_files=-1)
    )
    with pytest.raises(SandboxRefusedError) as caught:
        async with probe(spec):
            pass
    assert caught.value.missing == ("rlimits",)


async def test_best_effort_starts_and_reports_the_failure():
    spec = SandboxSpec(
        mode="best_effort", read_only=interpreter_paths(), rlimits=RLimitSpec(open_files=-1)
    )
    up = probe(spec)
    async with up:
        assert up.sandbox_report.missing == ("rlimits",)
        assert "landlock_filesystem" in up.sandbox_report.applied
        status = (await up.call_tool("proc_status", {}, {})).structured_content
        assert status["NoNewPrivs"] == "1"
