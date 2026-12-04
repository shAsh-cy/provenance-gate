import pytest
from mcp_relay.sandbox.probe import landlock_abi, probe


@pytest.mark.slow
def test_probe_reports_fixed_rows() -> None:
    rows = probe()
    assert [r.protection for r in rows][:2] == ["landlock_filesystem", "landlock_network_ports"]
    assert rows[-1].available is False
    assert landlock_abi() >= 0
