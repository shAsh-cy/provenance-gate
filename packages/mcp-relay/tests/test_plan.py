"""The launcher's pure decision function: every requested protection is applied or missing."""

import json
from dataclasses import replace

import pytest
from hypothesis import given
from hypothesis import strategies as st
from mcp_relay.sandbox import plan as p
from mcp_relay.sandbox.spec import SandboxSpec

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


def caps(abi=3, userns=True, netns=True, nnp=True, keyring=True):
    return p.Capabilities(
        landlock_abi=abi,
        user_namespace=userns,
        network_namespace=netns,
        no_new_privs=nnp,
        mount_namespace=userns,
        pid_namespace=userns,
        ipc_namespace=userns,
        session_keyring=keyring,
    )


def spec(mode="required", network="none", ro=("/usr",), rw=("/tmp/work",)):
    return SandboxSpec(mode=mode, network=network, read_only=ro, read_write=rw)


def test_full_capabilities_apply_everything_requested():
    out = p.plan(spec(), FULL)
    assert out.applied == (
        "new_session",
        "rlimits",
        "scrubbed_environment",
        "user_namespace",
        "network_namespace",
        "private_root",
        "pid_namespace",
        "ipc_namespace",
        "session_keyring",
        "no_new_privs",
        "landlock_filesystem",
    )
    assert out.missing == ()
    assert out.private_root
    assert out.pid_namespace
    assert out.visible == ("/usr", "/tmp/work")
    assert out.refuse is False
    assert out.network_namespace
    assert out.user_namespace
    assert out.no_new_privs
    assert out.landlock is not None
    assert out.landlock.abi == 3


def test_handled_access_per_abi():
    assert p.handled_access(0) == 0
    assert p.handled_access(-1) == 0
    abi1 = p.handled_access(1)
    assert abi1 == (1 << 13) - 1
    assert abi1 & p.ACCESS_FS_REFER == 0
    assert p.handled_access(2) == abi1 | p.ACCESS_FS_REFER
    assert p.handled_access(3) == abi1 | p.ACCESS_FS_REFER | p.ACCESS_FS_TRUNCATE
    assert p.handled_access(4) == p.handled_access(3)
    assert p.handled_access(5) == p.handled_access(3) | p.ACCESS_FS_IOCTL_DEV
    assert p.handled_access(6) == p.handled_access(5)


@pytest.mark.parametrize("abi", [1, 2, 3, 5])
def test_landlock_is_applied_at_every_abi_with_the_rights_it_knows(abi):
    out = p.plan(spec(), caps(abi=abi))
    assert "landlock_filesystem" in out.applied
    assert out.landlock is not None
    assert out.landlock.abi == abi
    assert out.landlock.handled_access == p.handled_access(abi)
    ro, rw = out.landlock.rules
    assert ro.path == "/usr"
    assert ro.access == p.ACCESS_FS_EXECUTE | p.ACCESS_FS_READ_FILE | p.ACCESS_FS_READ_DIR
    assert rw.path == "/tmp/work"
    assert rw.access == p.handled_access(abi)
    assert out.landlock_abi == abi
    assert out.missing == ()


def test_abi_1_drops_refer_and_truncate_but_still_restricts():
    out = p.plan(spec(), caps(abi=1))
    assert out.landlock is not None
    assert out.landlock.handled_access & p.ACCESS_FS_TRUNCATE == 0
    assert out.landlock.handled_access & p.ACCESS_FS_REFER == 0
    assert out.landlock.handled_access & p.ACCESS_FS_WRITE_FILE
    assert json.loads(out.report_line())["provgate_sandbox"]["landlock_abi"] == 1


def test_abi_0_required_refuses_with_landlock_missing():
    out = p.plan(spec(), caps(abi=0))
    assert out.landlock is None
    assert "landlock_filesystem" in out.missing
    assert "landlock_filesystem" not in out.applied
    assert out.refuse is True


def test_abi_0_best_effort_starts_and_reports_missing():
    out = p.plan(spec(mode="best_effort"), caps(abi=0))
    assert out.refuse is False
    assert out.missing == ("landlock_filesystem",)
    line = json.loads(out.report_line())
    assert line == {
        "provgate_sandbox": {
            "applied": list(out.applied),
            "missing": ["landlock_filesystem"],
            "landlock_abi": 0,
        }
    }


def test_network_none_without_namespaces_is_missing():
    out = p.plan(spec(), caps(userns=False, netns=False))
    assert out.network_namespace is False
    assert out.user_namespace is False
    assert out.missing == ("network_namespace", "private_root", "pid_namespace", "ipc_namespace")
    assert out.refuse is True
    assert "user_namespace" not in out.applied


def test_network_namespace_needs_the_user_namespace():
    out = p.plan(spec(mode="best_effort"), caps(userns=False, netns=True))
    assert out.network_namespace is False
    assert out.missing == ("network_namespace", "private_root", "pid_namespace", "ipc_namespace")
    assert out.refuse is False


@pytest.mark.parametrize(("mode", "refuse"), [("required", True), ("best_effort", False)])
@pytest.mark.parametrize("network", ["none", "host"])
@pytest.mark.parametrize("name", ["ipc_namespace", "session_keyring"])
def test_ipc_and_keyring_are_missing_when_the_kernel_refuses_them(name, network, mode, refuse):
    out = p.plan(spec(mode=mode, network=network), replace(FULL, **{name: False}))
    assert out.missing == (name,)
    assert name not in out.applied
    assert getattr(out, name) is False
    assert out.refuse is refuse


def test_network_host_does_not_request_a_network_namespace():
    out = p.plan(spec(network="host"), caps(userns=True, netns=False))
    assert out.network_namespace is False
    assert out.user_namespace is True
    assert "network_namespace" not in out.applied + out.missing
    assert out.refuse is False


def test_network_host_without_user_namespace_misses_only_the_private_root_and_pids():
    """Host networking needs no namespace, but the private root and own pids still do."""
    out = p.plan(spec(network="host"), caps(userns=False, netns=False))
    assert out.user_namespace is False
    assert out.missing == ("private_root", "pid_namespace", "ipc_namespace")
    assert out.refuse is True
    assert p.plan(spec(mode="best_effort", network="host"), caps(userns=False)).refuse is False


def test_no_new_privs_missing_also_blocks_landlock():
    out = p.plan(spec(), caps(nnp=False))
    assert set(out.missing) == {"no_new_privs", "landlock_filesystem"}
    assert out.landlock is None
    assert out.refuse is True


def test_off_applies_only_rlimits_session_and_environment():
    out = p.plan(spec(mode="off"), caps(abi=0, userns=False, netns=False, nnp=False))
    assert out.applied == ("new_session", "rlimits", "scrubbed_environment")
    assert out.missing == ()
    assert out.refuse is False
    assert out.landlock is None
    assert not out.network_namespace
    assert not out.user_namespace
    assert not out.no_new_privs


def test_plan_carries_env_and_rlimits_through():
    s = SandboxSpec(env=(("A", "1"),))
    out = p.plan(s, FULL)
    assert out.env == (("A", "1"),)
    assert out.rlimits == s.rlimits


def test_report_line_never_contains_env_values():
    s = SandboxSpec(env=(("TOKEN", "s3cr3t-value"),))
    assert "s3cr3t-value" not in p.plan(s, FULL).report_line()
    assert "TOKEN" not in p.plan(s, FULL).report_line()


@given(
    mode=st.sampled_from(["required", "best_effort", "off"]),
    network=st.sampled_from(["none", "host"]),
    abi=st.integers(min_value=0, max_value=7),
    userns=st.booleans(),
    netns=st.booleans(),
    nnp=st.booleans(),
)
def test_every_requested_protection_is_applied_or_missing(mode, network, abi, userns, netns, nnp):
    out = p.plan(spec(mode=mode, network=network), caps(abi, userns, netns, nnp))
    requested = set()
    if mode != "off":
        requested |= {"no_new_privs", "landlock_filesystem", "private_root", "pid_namespace"}
        requested |= {"ipc_namespace", "session_keyring"}
        if network == "none":
            requested.add("network_namespace")
    assert requested <= set(out.applied) | set(out.missing)
    assert not set(out.applied) & set(out.missing)
    assert set(out.missing) <= requested
    assert out.refuse == (mode == "required" and bool(out.missing))
    assert (out.landlock is not None) == ("landlock_filesystem" in out.applied)
    assert out.network_namespace == ("network_namespace" in out.applied)
    assert out.private_root == ("private_root" in out.applied)
    assert out.pid_namespace == ("pid_namespace" in out.applied)
    if out.landlock is not None:
        assert out.landlock.abi == abi
        assert out.landlock.handled_access == p.handled_access(abi)
        assert out.landlock.handled_access != 0
