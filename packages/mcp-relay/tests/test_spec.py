from mcp_relay.sandbox.spec import RLimitSpec, SandboxSpec
from mcp_relay.upstream import UpstreamIdentity


def test_spec_round_trip() -> None:
    spec = SandboxSpec(read_only=("/usr",), env=(("A", "1"),), rlimits=RLimitSpec(open_files=9))
    assert SandboxSpec.from_json(spec.to_json()) == spec


def test_identity_json_sorts_env_names() -> None:
    ident = UpstreamIdentity("stdio", executable="/bin/x", env_names=("B", "A"))
    assert ident.to_json()["env_names"] == ["A", "B"]
