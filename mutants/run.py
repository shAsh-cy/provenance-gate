"""Mutation runner: apply each injected bug to a clean worktree and run the general suite.

Responsibility: for every ``mutants/patches/NN-name.patch``, create a detached
git worktree of HEAD under ``mutants/work/``, apply the patch (a patch that
does not apply is an error), check that the patched modules are the ones
Python imports, run ``pytest packages -m "not e2e"`` with the ``check``
Hypothesis profile against the worktree's code, record whether the suite
caught the bug and the earliest failing test, then remove the worktree.
Results go to ``mutants/results.json`` and ``mutants/RESULTS.md``. With
``--check`` it only runs ``git apply --check`` on every patch against the
working tree (part of ``make check-fast``), so a patch broken by code drift
fails at commit time. It must not contain tests or knowledge of any
particular mutant.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HERE = ROOT / "mutants"
PATCHES = HERE / "patches"
WORK = HERE / "work"
RESULTS_JSON = HERE / "results.json"
RESULTS_MD = HERE / "RESULTS.md"
PATCH_NAME = re.compile(r"^(\d{2})-([a-z0-9-]+)\.patch$")
CONFIG_DIRS = ("configs/", "policies/")
CONFIG_READER = "provgate_bench.adapter.specs"
SRC_FILE = re.compile(r"^packages/[^/]+/src/(.+)\.py$")
DEFAULT_TIMEOUT = 1800


class MutantError(RuntimeError):
    """A patch failed to apply, or the worktree's code is not what Python imports."""


@dataclass(frozen=True, slots=True)
class Result:
    id: str
    name: str
    status: str
    """caught, survived, timeout or error."""
    caught: bool
    earliest_failure: str | None
    tests_run: int
    seconds: int
    detail: str = ""


def _git() -> str:
    git = shutil.which("git")
    if git is None:
        raise MutantError("git is not on PATH")
    return git


def _run(
    args: list[str], cwd: Path, timeout: int | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed argument vectors, no shell
        args, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False
    )


def discover(only: set[str]) -> list[tuple[str, str, Path]]:
    found = []
    for path in sorted(PATCHES.glob("*.patch")):
        match = PATCH_NAME.match(path.name)
        if match is None:
            raise MutantError(f"bad patch name {path.name}: expected NN-name.patch")
        if not only or match.group(1) in only:
            found.append((match.group(1), match.group(2), path))
    return found


def _src_paths(tree: Path) -> list[str]:
    return sorted(str(p) for p in (tree / "packages").glob("*/src"))


def _env(tree: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(_src_paths(tree))
    env["HYPOTHESIS_PROFILE"] = "check"
    env.pop("PYTHONHOME", None)
    return env


def _add_worktree(tree: Path) -> None:
    _remove_worktree(tree)
    WORK.mkdir(parents=True, exist_ok=True)
    out = _run([_git(), "worktree", "add", "--detach", str(tree), "HEAD"], ROOT)
    if out.returncode != 0:
        raise MutantError(f"git worktree add failed: {out.stderr.strip()}")


def _remove_worktree(tree: Path) -> None:
    if tree.exists():
        _run([_git(), "worktree", "remove", "--force", str(tree)], ROOT)
        shutil.rmtree(tree, ignore_errors=True)
    _run([_git(), "worktree", "prune"], ROOT)


def _apply(tree: Path, patch: Path) -> list[str]:
    """Apply ``patch`` in ``tree``; return the paths it changes."""
    check = _run([_git(), "apply", "--check", str(patch)], tree)
    if check.returncode != 0:
        raise MutantError(f"{patch.name} does not apply: {check.stderr.strip()}")
    _run([_git(), "apply", str(patch)], tree).check_returncode()
    numstat = _run([_git(), "apply", "--numstat", str(patch)], tree).stdout
    return [line.split("\t")[2] for line in numstat.splitlines() if line.count("\t") == 2]


def _check_imports(tree: Path, changed: list[str]) -> None:
    """Every patched source module must import from the worktree, not the main checkout."""
    modules = []
    for rel in changed:
        match = SRC_FILE.match(rel)
        if match is not None:
            modules.append(match.group(1).replace("/", ".").removesuffix(".__init__"))
    if not modules and changed and all(rel.startswith(CONFIG_DIRS) for rel in changed):
        # A mutant of the configuration: check that the code that reads it is the worktree's.
        modules.append(CONFIG_READER)
    if not modules:
        raise MutantError("the patch changes no module under packages/*/src and no configuration")
    probe = (
        "import importlib, sys\nfor m in sys.argv[1:]: print(importlib.import_module(m).__file__)"
    )
    out = subprocess.run(  # noqa: S603 - fixed argument vector, no shell
        [sys.executable, "-c", probe, *modules],
        cwd=tree, env=_env(tree), capture_output=True, text=True, check=False,
    )  # fmt: skip
    files = out.stdout.split()
    if out.returncode != 0 or len(files) != len(modules):
        raise MutantError(f"cannot import patched modules: {out.stderr.strip()}")
    for module, file in zip(modules, files, strict=True):
        if not Path(file).resolve().is_relative_to(tree.resolve()):
            raise MutantError(f"{module} imports from {file}, not from the mutant worktree")


@dataclass(frozen=True, slots=True)
class _Report:
    tests_run: int
    earliest: str | None
    message: str


def _junit(path: Path) -> _Report:
    """Tests run, the earliest failing test id and its message, from a junit XML report."""
    if not path.exists():
        return _Report(0, None, "")
    root = ET.parse(path).getroot()  # noqa: S314 - file written by pytest in this run
    run, earliest, message = 0, None, ""
    for case in root.iter("testcase"):
        run += 1
        failure = next((c for c in case if c.tag in ("failure", "error")), None)
        if earliest is None and failure is not None:
            module = case.get("classname", "").replace(".", "/")
            earliest = f"{module}.py::{case.get('name', '')}"
            message = _clean(failure.get("message", ""))
    return _Report(run, earliest, message)


def _clean(text: str) -> str:
    """One short line without local paths, so results stay portable."""
    flat = " ".join(text.replace(str(ROOT), ".").split())
    return flat[:300]


def _pytest(tree: Path, report: Path, timeout: int) -> tuple[str, _Report]:
    args = [
        sys.executable, "-m", "pytest", "packages", "-m", "not e2e", "-x", "-q",
        "-p", "no:cacheprovider", f"--junitxml={report}",
    ]  # fmt: skip
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argument vector, no shell
            args, cwd=tree, env=_env(tree), capture_output=True, text=True,
            timeout=timeout, check=False,
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        return "timeout", _junit(report)
    parsed = _junit(report)
    if proc.returncode == 0:
        return "survived", parsed
    if proc.returncode == 1 and parsed.earliest is not None:
        return "caught", parsed
    return "error", _Report(parsed.tests_run, None, _clean(proc.stdout[-300:] + proc.stderr[-300:]))


def run_one(number: str, name: str, patch: Path, timeout: int) -> Result:
    tree = WORK / f"{number}-{name}"
    report = WORK / f"{number}-{name}.xml"
    started = time.monotonic()
    try:
        _add_worktree(tree)
        changed = _apply(tree, patch)
        _check_imports(tree, changed)
        status, parsed = _pytest(tree, report, timeout)
    finally:
        _remove_worktree(tree)
        report.unlink(missing_ok=True)
    seconds = round(time.monotonic() - started)
    return Result(
        number, name, status, status == "caught", parsed.earliest, parsed.tests_run, seconds,
        parsed.message,
    )  # fmt: skip


def _load_previous() -> dict[str, Result]:
    if not RESULTS_JSON.exists():
        return {}
    data = json.loads(RESULTS_JSON.read_text(encoding="utf-8"))
    return {r["id"]: Result(**r) for r in data.get("mutants", [])}


def write_results(results: dict[str, Result]) -> None:
    ordered = [results[k] for k in sorted(results)]
    document = {
        "suite": 'pytest packages -m "not e2e" -x, HYPOTHESIS_PROFILE=check',
        "mutants": [asdict(r) for r in ordered],
    }
    RESULTS_JSON.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", "utf-8")
    lines = [
        "# Mutant results",
        "",
        "Written by `mutants/run.py` (`make mutants`). Each patch is applied to a clean",
        'worktree of HEAD and the general suite runs with `pytest packages -m "not e2e" -x`',
        "at the `check` Hypothesis profile (200 examples). Seconds are wall-clock time per",
        "mutant on the build machine, including worktree setup.",
        "",
        "| Id | Mutant | Status | Earliest failing test | Tests run | Seconds |",
        "|---|---|---|---|---|---|",
    ]
    for r in ordered:
        failing = f"`{r.earliest_failure}`" if r.earliest_failure else ""
        lines.append(
            f"| {r.id} | {r.name} | {r.status} | {failing} | {r.tests_run} | {r.seconds} |"
        )
    caught = sum(r.caught for r in ordered)
    lines += ["", f"Caught {caught} of {len(ordered)}.", ""]
    RESULTS_MD.write_text("\n".join(lines), "utf-8")


def check_all(only: set[str]) -> int:
    """``git apply --check`` every patch against the working tree; 1 if any has drifted."""
    patches = discover(only)
    drifted = 0
    for number, name, patch in patches:
        out = _run([_git(), "apply", "--check", str(patch)], ROOT)
        if out.returncode != 0:
            drifted += 1
            sys.stderr.write(f"mutant {number}-{name} does not apply: {out.stderr.strip()}\n")
    applied = len(patches) - drifted
    sys.stdout.write(f"mutants: {applied} of {len(patches)} patches apply to the working tree\n")
    return 1 if drifted else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", action="append", default=[], help="run only mutant NN")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="seconds per mutant")
    parser.add_argument("--check", action="store_true", help="only check that every patch applies")
    args = parser.parse_args(argv)
    if args.check:
        return check_all(set(args.only))
    results = _load_previous()
    failed = False
    for number, name, patch in discover(set(args.only)):
        sys.stdout.write(f"mutant {number}-{name}: ")
        sys.stdout.flush()
        try:
            result = run_one(number, name, patch, args.timeout)
        except MutantError as exc:
            result = Result(number, name, "error", False, None, 0, 0, str(exc))
        results[number] = result
        failed = failed or not result.caught
        sys.stdout.write(f"{result.status} {result.earliest_failure or ''} {result.detail}\n")
        write_results(results)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
