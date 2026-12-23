"""``scripts/lighthouse.sh`` with stand-ins for vite, Chromium and Lighthouse."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SERVER = f"""#!{sys.executable}
import http.server, re, sys
port = int(re.search(r"--(?:remote-debugging-)?port[= ](\\d+)", " ".join(sys.argv))[1])
class Any(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"{{}}")
    def log_message(self, *_): pass
http.server.HTTPServer(("127.0.0.1", port), Any).serve_forever()
"""
LIGHTHOUSE = f"""#!{sys.executable}
import json, os, pathlib, sys
plan = pathlib.Path(os.environ["PLAN"])
step, *rest = plan.read_text().split()
plan.write_text(" ".join(rest))
if not step.isdigit():
    sys.exit(f"Runtime error encountered: Something went wrong. ({{step}})")
out = next(a.split("=", 1)[1] for a in sys.argv if a.startswith("--output-path="))
score = {{"score": int(step) / 100, "auditRefs": []}}
pathlib.Path(out).write_text(json.dumps({{
    "audits": {{"largest-contentful-paint": {{"numericValue": 700}},
               "cumulative-layout-shift": {{"numericValue": 0}}}},
    "categories": {{"performance": score, "accessibility": {{"score": 1, "auditRefs": []}}}},
    "lighthouseVersion": "0", "environment": {{"hostUserAgent": "none"}}}}))
"""


def _program(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


def _run(root: Path, plan: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """The script's result for these outcomes in turn, and the outcomes it did not use."""
    (root / "scripts").mkdir()
    shutil.copy(ROOT / "scripts" / "lighthouse.sh", root / "scripts")
    modules = root / "web" / "node_modules"
    _program(modules / ".bin" / "vite", SERVER)
    _program(root / "tools" / "npm", "#!/bin/sh\n")
    _program(root / "tools" / "npx", LIGHTHOUSE)
    _program(root / "chrome", SERVER)
    package = modules / "@playwright" / "test"
    package.mkdir(parents=True)
    (package / "package.json").write_text('{"type": "module", "exports": "./index.js"}')
    (package / "index.js").write_text(
        f"export const chromium = {{ executablePath: () => {json.dumps(str(root / 'chrome'))} }};"
    )
    (root / "plan").write_text(plan)
    env = {
        **os.environ,
        "PATH": f"{root / 'tools'}:{os.environ['PATH']}",
        "PLAN": str(root / "plan"),
    }
    script = root / "scripts" / "lighthouse.sh"
    done = subprocess.run(
        [script], check=False, env=env, capture_output=True, text=True, timeout=60
    )
    return done, (root / "plan").read_text().split()


def _summary(root: Path) -> dict[str, object]:
    summary: dict[str, object] = json.loads((root / "web/lighthouse/summary.json").read_text())
    return summary


def test_a_run_without_a_trace_is_measured_again_and_counted(tmp_path: Path) -> None:
    done, unused = _run(tmp_path, "99 NO_NAVSTART 98 NO_TRACING_STARTED 97 60")
    assert done.returncode == 0, done.stderr
    assert unused == ["60"]
    summary = _summary(tmp_path)
    assert summary["repeated_without_trace"] == 2
    assert summary["each"]["performance"] == [99, 98, 97]  # type: ignore[index]


def test_a_low_score_is_never_measured_again(tmp_path: Path) -> None:
    done, unused = _run(tmp_path, "90 90 100 100 100")
    assert done.returncode == 1
    assert unused == ["100", "100"]
    assert "performance score 90 is below 95" in done.stderr
    assert _summary(tmp_path)["repeated_without_trace"] == 0


@pytest.mark.parametrize(
    ("plan", "left"),
    [
        ("NO_FCP 100 100 100", 3),
        ("100 PAGE_HUNG 100 100", 2),
        ("NO_NAVSTART NO_NAVSTART NO_NAVSTART 100 100 100", 3),
    ],
)
def test_other_errors_and_a_third_lost_trace_end_the_script(
    tmp_path: Path, plan: str, left: int
) -> None:
    done, unused = _run(tmp_path, plan)
    assert done.returncode == 1
    assert len(unused) == left
    assert "ended without a report" in done.stderr
    assert not (tmp_path / "web/lighthouse/summary.json").exists()
