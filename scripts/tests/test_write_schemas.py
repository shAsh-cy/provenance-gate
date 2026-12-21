"""The committed schemas are what scripts/write_schemas.py writes."""

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_regenerating_changes_no_committed_schema(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "schemas").mkdir()
    script = shutil.copy(ROOT / "scripts" / "write_schemas.py", tmp_path / "scripts")
    subprocess.run([sys.executable, script], check=True, capture_output=True)
    written = sorted((tmp_path / "schemas").glob("*.json"))
    assert len(written) >= 9
    for path in written:
        committed = (ROOT / "schemas" / path.name).read_text(encoding="utf-8")
        assert path.read_text(encoding="utf-8") == committed, path.name
