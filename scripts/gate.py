"""Resumable main-branch gate: the stages of ``make full``, stamped per commit.

Responsibility: run the named stages of ``make full`` in order, each as make
targets; after a stage passes on a clean working tree, write
``.gate/<full commit SHA>/<stage>.ok`` with the command, its duration and the
tool versions; skip a stage whose stamp for HEAD exists while the tree is
clean; and report which stages are done for HEAD (``make gate-status``). A
gate is complete only when every stage has a stamp for the same commit. A
stage left out with ``--not-here`` (a CI runner cannot measure latency) is
reported as not run here, and the gate as incomplete, never as passed. This
module must not decide what a stage checks: that is the make target's job.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GATE_DIR = ".gate"


@dataclass(frozen=True, slots=True)
class Stage:
    name: str
    targets: tuple[str, ...]
    """Make targets run in order; the stage passes when make exits 0."""


# Stage name to make targets, in run order. To add a stage, append a line here
# and add its make target. The oracle stage is deterministic: if it rewrites
# its committed outputs, the tree turns dirty and the gate cannot stamp.
STAGES: tuple[Stage, ...] = (
    Stage("check", ("check",)),
    Stage("test-full", ("test-full",)),
    Stage("e2e", ("e2e",)),
    Stage("audit-crash", ("audit-crash",)),
    Stage("mutants", ("mutants",)),
    Stage("perf", ("perf",)),
    Stage("lighthouse", ("lighthouse",)),
    Stage("replay", ("bench-replay",)),
    Stage("oracle", ("oracle",)),
    Stage("soak-short", ("soak-short",)),
    Stage("guide", ("guide-check",)),
    Stage("audits", ("pip-audit", "npm-audit")),
)

OUTPUTS = frozenset(
    {
        "mutants/RESULTS.md",
        "mutants/results.json",
        "web/lighthouse/summary.json",
        "web/public/data/perf.json",
    }
)
"""Tracked files that stages rewrite with their measurements. A change to one of
them does not make the tree dirty, or the mutants stage would void every later
stage of the same run."""

PACKAGES = ("hypothesis", "pytest", "mcp", "fastmcp", "cedarpy", "agentdojo")


# ---- pure functions ----------------------------------------------------------


def stamp_path(root: Path, sha: str, stage: str) -> Path:
    return root / GATE_DIR / sha / f"{stage}.ok"


def changed_paths(porcelain: str) -> list[str]:
    """Paths named by ``git status --porcelain`` output; both sides of a rename."""
    paths: list[str] = []
    for line in porcelain.splitlines():
        if len(line) < 4:
            continue
        for part in line[3:].split(" -> "):
            paths.append(part.strip().strip('"'))
    return paths


def is_dirty(porcelain: str, outputs: Iterable[str] = OUTPUTS) -> bool:
    """True if anything changed outside ``.gate/`` and the stage outputs."""
    ignored = set(outputs)
    return any(
        not (path == GATE_DIR or path.startswith(f"{GATE_DIR}/")) and path not in ignored
        for path in changed_paths(porcelain)
    )


def by_name(stages: Sequence[Stage], names: Iterable[str]) -> list[Stage]:
    """The named stages in run order; an unknown name is an error."""
    wanted = set(names)
    unknown = wanted - {s.name for s in stages}
    if unknown:
        raise SystemExit(f"gate: unknown stage {', '.join(sorted(unknown))}")
    return [s for s in stages if s.name in wanted]


def is_dry_run(makeflags: str) -> bool:
    """True if ``MAKEFLAGS`` asks make only to print commands (``-n``, ``--just-print``)."""
    words = makeflags.split()
    if not words:
        return False
    short = words[0] if not words[0].startswith("-") else ""
    return "n" in short or any(w in ("-n", "--just-print", "--dry-run", "--recon") for w in words)


def to_run(stages: Sequence[Stage], done: set[str], dirty: bool) -> list[Stage]:
    """Stages that must run: all of them on a dirty tree, else those without a stamp."""
    if dirty:
        return list(stages)
    return [s for s in stages if s.name not in done]


def missing(stages: Sequence[Stage], done: set[str]) -> list[str]:
    return [s.name for s in stages if s.name not in done]


def command_of(make: str, stage: Stage) -> list[str]:
    return [make, "--no-print-directory", *stage.targets]


def stamp_text(
    stage: Stage, sha: str, command: Sequence[str], seconds: float, versions: dict[str, str]
) -> str:
    document = {
        "stage": stage.name,
        "commit": sha,
        "command": " ".join(command),
        "seconds": round(seconds, 1),
        "finished": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "versions": versions,
    }
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def status_report(
    stages: Sequence[Stage],
    sha: str,
    stamps: dict[str, dict[str, object]],
    dirty: bool,
    not_here: Iterable[str] = (),
) -> tuple[list[str], bool]:
    """Lines for ``make gate-status`` and whether the gate is complete for ``sha``."""
    lines, left_out = [f"gate for {sha}"], set(not_here)
    for stage in stages:
        stamp = stamps.get(stage.name)
        if stamp is None:
            state = "not run here" if stage.name in left_out else "missing"
            lines.append(f"  {stage.name:<12} {state}")
        else:
            lines.append(f"  {stage.name:<12} passed in {stamp.get('seconds')} s")
    left = missing(stages, set(stamps))
    complete = not left
    if complete:
        lines.append("complete: every stage passed on this commit")
    else:
        lines.append(f"incomplete: {len(left)} of {len(stages)} stages missing ({', '.join(left)})")
    if dirty:
        lines.append("note: the working tree has changes; the stamps describe the commit only")
    return lines, complete


# ---- effects -----------------------------------------------------------------


def _git(*args: str) -> str:
    git = shutil.which("git") or "git"
    return subprocess.run([git, *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout


def head() -> str:
    return _git("rev-parse", "HEAD").strip()


def porcelain() -> str:
    return _git("status", "--porcelain", "--untracked-files=all")


def read_stamps(root: Path, sha: str, stages: Sequence[Stage]) -> dict[str, dict[str, object]]:
    found: dict[str, dict[str, object]] = {}
    for stage in stages:
        path = stamp_path(root, sha, stage.name)
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("commit") == sha:
            found[stage.name] = data
    return found


def _tool_version(*command: str) -> str:
    exe = shutil.which(command[0])
    if exe is None:
        return "not found"
    out = subprocess.run([exe, *command[1:]], capture_output=True, text=True, check=False)
    return (out.stdout or out.stderr).strip().splitlines()[0] if out.returncode == 0 else "error"


def versions() -> dict[str, str]:
    found = {
        "python": platform.python_version(),
        "uv": _tool_version("uv", "--version"),
        "node": _tool_version("node", "--version"),
        "npm": _tool_version("npm", "--version"),
    }
    for package in PACKAGES:
        try:
            found[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            found[package] = "not installed"
    return found


def run(make: str, names: Sequence[str], not_here: Sequence[str] = ()) -> int:
    sha = head()
    left_out = {stage.name for stage in by_name(STAGES, not_here)}
    both = sorted(left_out & set(names))
    if both:
        raise SystemExit(f"gate: {', '.join(both)} is both asked for and left out")
    wanted = by_name(STAGES, names) if names else STAGES
    stages = [stage for stage in wanted if stage.name not in left_out]
    dirty = is_dirty(porcelain())
    done = set(read_stamps(ROOT, sha, stages))
    pending = to_run(stages, done, dirty)
    if dirty:
        print("gate: the working tree has changes; every stage runs and no stamp is written")
    for stage in stages:
        if stage not in pending:
            print(f"gate: {stage.name} already passed on {sha[:12]}, skipped")
    for stage in pending:
        command = command_of(make, stage)
        print(f"gate: {stage.name}: {' '.join(command)}", flush=True)
        started = time.monotonic()
        code = subprocess.run(command, cwd=ROOT, check=False).returncode
        seconds = time.monotonic() - started
        if code != 0:
            print(f"gate: {stage.name} failed after {seconds:.0f} s (exit {code})")
            return code
        _stamp(stage, sha, command, seconds)
    stamps = read_stamps(ROOT, sha, STAGES)
    lines, _ = status_report(STAGES, sha, stamps, dirty, left_out)
    print("\n".join(lines))
    return 0 if names or dirty or set(missing(STAGES, set(stamps))) <= left_out else 1


def _stamp(stage: Stage, sha: str, command: Sequence[str], seconds: float) -> None:
    if is_dry_run(os.environ.get("MAKEFLAGS", "")):
        print(f"gate: {stage.name} ran as a make dry run; no stamp")
        return
    if head() != sha or is_dirty(porcelain()):
        print(f"gate: {stage.name} passed in {seconds:.0f} s; tree or HEAD changed, no stamp")
        return
    path = stamp_path(ROOT, sha, stage.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(stamp_text(stage, sha, command, seconds, versions()), encoding="utf-8")
    print(f"gate: {stage.name} passed in {seconds:.0f} s; stamped {path.relative_to(ROOT)}")


def status() -> int:
    sha = head()
    lines, complete = status_report(
        STAGES, sha, read_stamps(ROOT, sha, STAGES), is_dirty(porcelain())
    )
    print("\n".join(lines))
    return 0 if complete else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    runner = sub.add_parser("run", help="run the stages not yet stamped for HEAD")
    runner.add_argument("--make", default="make", help="make executable")
    runner.add_argument("--only", action="append", default=[], help="run only this stage")
    runner.add_argument(
        "--not-here", action="append", default=[], help="leave this stage out and say so"
    )
    sub.add_parser("status", help="which stages passed for HEAD; exit 1 unless all did")
    sub.add_parser("stages", help="list the stage names in run order")
    args = parser.parse_args(argv)
    if args.command == "run":
        return run(args.make, args.only, args.not_here)
    if args.command == "stages":
        print("\n".join(f"{s.name}: make {' '.join(s.targets)}" for s in STAGES))
        return 0
    return status()


if __name__ == "__main__":
    sys.exit(main())
