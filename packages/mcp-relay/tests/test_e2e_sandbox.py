"""Real stdio servers through the sandbox launcher on this kernel.

Each test launches ``mcp_relay.testservers.sandbox_probe`` and asks it, from
inside the child, what it can do. An unsandboxed control shows the same
probes succeed without the sandbox, so the sandboxed assertions are not
vacuous.
"""

import socket
import sys
from pathlib import Path

import mcp_relay
import pytest
from mcp_relay.errors import SandboxRefusedError
from mcp_relay.sandbox.probe import landlock_abi
from mcp_relay.sandbox.spec import RLimitSpec, SandboxSpec
from mcp_relay.transports import StdioUpstream

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

PROBE = ["-m", "mcp_relay.testservers.sandbox_probe"]
PACKAGES = Path(mcp_relay.__file__).resolve().parents[3]
LIMITS = RLimitSpec(address_space_mb=1536, open_files=200, processes=48, cpu_seconds=120)


def read_only_paths() -> tuple[str, ...]:
    """What the interpreter and the probe need: system libraries, the venv, the sources."""
    paths = {
        sys.prefix,
        sys.base_prefix,
        str(Path(sys.executable).resolve().parents[1]),
        str(PACKAGES),
        "/usr",
        "/lib",
        "/lib64",
        "/etc",
        "/proc",
    }
    return tuple(sorted(p for p in paths if Path(p).exists()))


def text_of(result):
    return result.content[0]["text"]


@pytest.fixture
def listener():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        yield server.getsockname()[1]


@pytest.fixture
def secret(tmp_path):
    path = tmp_path / "outside" / "secret.txt"
    path.parent.mkdir()
    path.write_text("do not read")
    return path


def probe(spec=None, env=()):
    return StdioUpstream("probe", sys.executable, PROBE, sandbox=spec, env=env, timeout_seconds=30)


async def test_unsandboxed_control_can_read_and_connect(secret, listener):
    async with probe(env=(("PATH", "/usr/bin"),)) as up:
        assert text_of(await up.call_tool("read_path", {"path": str(secret)}, {})) == "do not read"
        connect = await up.call_tool("tcp_connect", {"host": "127.0.0.1", "port": listener}, {})
        assert text_of(connect) == "connected"


async def test_required_sandbox_enforces_every_protection(secret, listener, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    spec = SandboxSpec(
        mode="required",
        network="none",
        read_only=read_only_paths(),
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

        # (a) a file outside read_only and read_write cannot be read
        denied = await up.call_tool("read_path", {"path": str(secret)}, {})
        assert text_of(denied) == "denied:EACCES"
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
        }
    assert up.identity().env_names == ("ONLY", "SECOND")


async def test_host_network_keeps_landlock(secret, listener):
    spec = SandboxSpec(mode="required", network="host", read_only=read_only_paths())
    async with probe(spec) as up:
        assert "network_namespace" not in up.sandbox_report.applied
        connect = await up.call_tool("tcp_connect", {"host": "127.0.0.1", "port": listener}, {})
        assert text_of(connect) == "connected"
        denied = await up.call_tool("read_path", {"path": str(secret)}, {})
        assert text_of(denied) == "denied:EACCES"


async def test_required_refuses_when_a_protection_fails():
    spec = SandboxSpec(
        mode="required", read_only=read_only_paths(), rlimits=RLimitSpec(open_files=-1)
    )
    with pytest.raises(SandboxRefusedError) as caught:
        async with probe(spec):
            pass
    assert caught.value.missing == ("rlimits",)


async def test_best_effort_starts_and_reports_the_failure():
    spec = SandboxSpec(
        mode="best_effort", read_only=read_only_paths(), rlimits=RLimitSpec(open_files=-1)
    )
    up = probe(spec)
    async with up:
        assert up.sandbox_report.missing == ("rlimits",)
        assert "landlock_filesystem" in up.sandbox_report.applied
        status = (await up.call_tool("proc_status", {}, {})).structured_content
        assert status["NoNewPrivs"] == "1"
