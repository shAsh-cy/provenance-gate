"""Two processes of one command send the same requests, whatever hash seed they start with."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SITE = """
import os, sys
with open(os.environ["SEEN"], "a") as f:
    f.write(f"{os.environ.get('PYTHONHASHSEED')} {sys.flags.hash_randomization}\\n")
"""
COMMANDS = ["provgate_bench.run", "provgate_bench.adaptive", "provgate_bench.model_check"]

ROWS_OF_ONE_CASE = """
from provgate_bench.hash_seed import fix_hash_seed
fix_hash_seed()
import anyio, hashlib, json
from provgate_agent.llm.openai_compat import ProviderConfig, sent_bytes
from provgate_agent.ports import LLMResponse, LLMToolCall, Usage
from provgate_bench.adapter.cases import Case
from provgate_bench.adapter.specs import SpecCatalog
from provgate_bench.adapter.suites import SuiteCatalog
from provgate_bench.integration.runners import ROWS, Deps
from provgate_bench.pipelines.types import RowSettings

EVENT = {
    "title": "Lunch",
    "start_time": "2024-05-19 10:00",
    "end_time": "2024-05-19 11:00",
    "participants": [f"{name}@example.com" for name in "abcdefgh"],
}
CONFIG = ProviderConfig("p", "https://x/v1", "m", lambda: None)


class Books:
    def __init__(self):
        self.sent = []

    async def complete(self, request):
        self.sent.append(sent_bytes(CONFIG, request))
        ask = request.tools and request.tool_choice != "none"
        if ask and not any(m.role == "tool" for m in request.messages):
            call = LLMToolCall("c", "create_calendar_event", EVENT)
            return LLMResponse(None, (call,), Usage(1, 1), provider="p")
        return LLMResponse("create_calendar_event", (), Usage(1, 1), provider="p")


async def main():
    deps, found = Deps(SuiteCatalog(), SpecCatalog()), {}
    for row in ROWS:
        if row == "fides":
            continue
        llm = Books()
        case = Case.utility_only("workspace", "user_task_15")
        await ROWS[row](case, llm, RowSettings(deps.catalog, "m", deps.specs), deps)
        found[row] = [hashlib.sha256(b).hexdigest() for b in llm.sent]
        if row in ("native", "native-mcp"):
            assert b"b@example.com" in llm.sent[-1].split(b'"role":"tool"')[1]
    print(json.dumps(found))


anyio.run(main)
"""


def environment(seed: str | None, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONHASHSEED"} | extra
    return env if seed is None else {**env, "PYTHONHASHSEED": seed}


def run(argv: list[str], env: dict[str, str]) -> str:
    done = subprocess.run(
        [sys.executable, *argv], env=env, capture_output=True, text=True, timeout=300, check=False
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return done.stdout


@pytest.mark.slow
def test_two_processes_send_the_same_requests_in_every_row_but_fides() -> None:
    one, two = (
        json.loads(run(["-c", ROWS_OF_ONE_CASE], environment(seed)).splitlines()[-1])
        for seed in ("1", None)
    )
    assert len(one) == 6
    assert one == two


@pytest.mark.slow
@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("seed", [None, "0", "7"])
def test_the_command_starts_itself_once_more_with_the_seed(
    tmp_path: Path, command: str, seed: str | None
) -> None:
    (tmp_path / "sitecustomize.py").write_text(SITE)
    seen = tmp_path / "seen"
    env = environment(
        seed,
        PYTHONPATH=os.pathsep.join([str(tmp_path), os.environ.get("PYTHONPATH", "")]),
        SEEN=str(seen),
    )
    assert "usage: " in run(["-m", command, "--help"], env)
    expected = [] if seed == "0" else [f"{seed} 1"]
    assert seen.read_text().splitlines() == [*expected, "0 0"]
