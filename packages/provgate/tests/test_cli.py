import pytest
from provgate.cli import main


def test_doctor_prints_table(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "landlock_filesystem" in out
    assert "per_host_egress" in out


def test_requires_command() -> None:
    with pytest.raises(SystemExit):
        main([])
