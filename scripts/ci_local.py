"""Run the commands of the CI workflows here, before there is a remote to run them.

Responsibility: read ``.github/workflows``, and for each job make a clean clone
of the last commit, as the checkout action does (one commit deep), and run the
job's ``run`` steps in it in order, with the environment variables of a GitHub
runner; report every step as passed, failed or not run, with the reason.

Only commands on the list ``KNOWN`` run: they set up, build and check. Any other
step is reported as not run, so a push, a release or a deploy that is added to a
workflow does not happen here. As a second barrier there is nothing to do it
with: the home directory is empty, the clone has no remote, git may not use SSH
or ask for a password, and of this shell's variables only the search path is
passed on. Only the download caches and Playwright's browsers are shared.

A job with a matrix runs once for each value. A step is not run, and is
reported as such, when it is an action, is not on the list, sets variables or
anything else this script does not know, or runs a stage of ``make full`` named
with ``--without``. After a failed step the rest of its job is not run, but the
next job is, although GitHub would skip a job that needs the failed one.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate

ROOT = Path(__file__).resolve().parent.parent
PASSED, FAILED, NOT_RUN = "passed", "FAILED", "not run"
ALLOWED = "allowed to fail: failed"
RUN_LAST = "ci.yml"
"""Its jobs take the longest, so the other workflows report before them."""
TOOLS = {"astral-sh/setup-uv": ("uv", "version"), "actions/setup-node": ("node", "node-version")}
WITH_DEPS = "playwright install --with-deps"
KNOWN = tuple(
    re.compile(pattern)
    for pattern in (
        r"uv python install 3\.\d+",
        r"make (sync|(-k )?check|web-build|perf-check)",
        r"make full STAGE=[a-z0-9-]+( NOT_HERE=[a-z0-9-]+)?",
        r"cd web && npx playwright install --with-deps chromium",
        r"cd web && npm ci && npm run build( -- --base=/[a-z-]+/)?",
        r"node web/scripts/pages-site\.mjs /[a-z-]+/",
        r"git config core\.hooksPath \.githooks",
        r"cp deploy/cloudflare/_headers web/dist/_headers",
        r"mkdir -p dist",
        r'for p in [a-z -]+; do uv build --package "\$p" --out-dir dist; done',
        r"tar -C web -czf dist/provgate-web\.tar\.gz dist",
        r'echo "hashes=\$\(cd dist && sha256sum \* \| base64 -w0\)" >> "\$GITHUB_OUTPUT"',
    )
)
"""What may run, matched against each whole line of a step. No pattern matches a
character with which a line could hold another command."""
WORKFLOW_KEYS = frozenset({"name", "on", True, "permissions", "concurrency", "jobs"})
JOB_KEYS = frozenset(
    {"name", "runs-on", "steps", "needs", "if", "permissions", "outputs", "timeout-minutes"}
    | {"continue-on-error", "environment"}
)
STEP_KEYS = frozenset({"run", "name", "id"})

type Yaml = dict[str, Any]


@dataclass(frozen=True, slots=True)
class Job:
    workflow: str
    name: str
    event: str
    spec: Yaml


@dataclass(frozen=True, slots=True)
class Step:
    title: str
    command: str = ""
    refused: str = ""
    """Why it is not run here; empty when it is."""
    note: str = ""


@dataclass(frozen=True, slots=True)
class Result:
    job: Job
    step: Step
    state: str
    note: str
    seconds: float = 0.0

    def line(self) -> str:
        where = f"{self.job.workflow} {self.job.name}: {self.step.title}"
        took = f" in {self.seconds:.0f} s" if self.state != NOT_RUN else ""
        return f"{self.state:<8}{where}{took}{f' ({self.note})' if self.note else ''}"


# ---- reading the workflows -----------------------------------------------------------


def read_jobs(directory: Path) -> list[Job]:
    """Every job, each after the jobs it needs."""
    jobs = []
    for path in sorted(directory.glob("*.y*ml"), key=lambda p: (p.name == RUN_LAST, p.name)):
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        triggers = document.get("on", document.get(True))  # YAML 1.1 reads ``on`` as true
        event = triggers if isinstance(triggers, str) else next(iter(triggers))
        unknown = {key: document[key] for key in document.keys() - WORKFLOW_KEYS}
        waiting = {name: spec | unknown for name, spec in document["jobs"].items()}
        while waiting:
            ready = [n for n, spec in waiting.items() if not waiting.keys() & set(_needs(spec))]
            if not ready:
                raise SystemExit(f"ci-local: the jobs of {path.name} need each other")
            for name in ready:
                spec = waiting.pop(name)
                for variant, found in _variants(name, spec):
                    jobs.append(Job(path.name, variant, event, found))
    return jobs


def _variants(name: str, spec: Yaml) -> Iterator[tuple[str, Yaml]]:
    """One job for each value of a matrix with one list; any other matrix is left as it is,
    so that ``steps_of`` reports it."""
    matrix = (spec.get("strategy") or {}).get("matrix")
    if not isinstance(matrix, dict) or len(matrix) != 1 or {"include", "exclude"} & matrix.keys():
        yield name, spec
        return
    ((key, values),) = matrix.items()
    plain = {k: v for k, v in spec.items() if k != "strategy"}
    for value in values:
        steps = [
            step | {"run": step["run"].replace(f"${{{{ matrix.{key} }}}}", str(value))}
            if "run" in step
            else step
            for step in spec["steps"]
        ]
        yield f"{name} ({value})", plain | {"steps": steps}


def _needs(spec: Yaml) -> list[str]:
    needs = spec.get("needs", [])
    return [needs] if isinstance(needs, str) else needs


def steps_of(
    job: Job, without: Sequence[str], known: Sequence[re.Pattern[str]] = KNOWN
) -> Iterator[Step]:
    """What to do for each step, in order."""
    if "uses" in job.spec:
        yield Step(job.spec["uses"], refused="a workflow of another repository")
        return
    unknown = sorted(job.spec.keys() - JOB_KEYS)
    if unknown:
        yield Step("the whole job", refused=f"this script does not know {', '.join(unknown)}")
        return
    if not isinstance(job.spec.get("continue-on-error", False), bool):
        yield Step("the whole job", refused="continue-on-error is an expression")
        return
    for spec in job.spec["steps"]:
        if "uses" in spec:
            yield _action(spec)
        elif {f"STAGE={stage}" for stage in without} & set(spec["run"].split()):
            yield Step(spec["run"].strip(), refused="left out with --without")
        else:
            yield _command(spec, known)


def _action(spec: Yaml) -> Step:
    action = spec["uses"].split("@")[0]
    if action == "actions/checkout":
        return Step(spec["uses"], refused="the clean clone takes its place")
    if action not in TOOLS:
        return Step(spec["uses"], refused="an action, only on GitHub")
    tool, key = TOOLS[action]
    there = (spec.get("with") or {}).get(key, "any version")
    return Step(spec["uses"], refused=f"here {_version(tool)}, on GitHub {tool} {there}")


def _version(tool: str) -> str:
    found = shutil.which(tool)
    if found is None:
        return f"no {tool}"
    out = subprocess.run([found, "--version"], capture_output=True, text=True, check=False).stdout
    return f"{tool} {out.strip().removeprefix(tool).strip().split(' ')[0].removeprefix('v')}"


def _command(spec: Yaml, known: Sequence[re.Pattern[str]]) -> Step:
    command = spec["run"].strip()
    title = spec.get("name") or "; ".join(command.splitlines())
    title = title if len(title) <= 100 else f"{title[:97]}..."
    lines = [line.strip() for line in command.splitlines()]
    unknown = sorted(spec.keys() - STEP_KEYS)
    if unknown:
        return Step(title, refused=f"this script does not know {', '.join(unknown)}")
    if not all(any(pattern.fullmatch(line) for pattern in known) for line in lines):
        return Step(title, refused="not on the list of commands that run here")
    if WITH_DEPS in command:
        command = command.replace(WITH_DEPS, "playwright install")
        return Step(title, command, note="without --with-deps, which uses sudo")
    return Step(title, command)


# ---- running them --------------------------------------------------------------------


def clone(root: Path, target: Path) -> str:
    """One commit deep, on a branch named main, from the last commit of ``root``. It has
    no remote, so there is nowhere to push."""

    def git(*args: str, cwd: Path = target) -> str:
        done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
        return done.stdout.strip()

    sha = git("rev-parse", "HEAD", cwd=root)
    target.mkdir(parents=True)
    git("init", "--quiet", "--initial-branch=main")
    git("fetch", "--quiet", "--depth=1", root.absolute().as_uri(), sha)
    git("reset", "--quiet", "--hard", "FETCH_HEAD")
    return sha


def runner_env(job: Job, sha: str, workspace: Path, scratch: Path) -> dict[str, str]:
    """The variables of a runner, and of this machine only the search path and caches."""
    home, tools = scratch / "home", scratch / "bin"
    (home / ".cache").mkdir(parents=True)
    tools.mkdir()
    no_sudo = tools / "sudo"
    no_sudo.write_text("#!/bin/sh\necho 'ci-local: sudo is not used here' >&2\nexit 1\n")
    no_sudo.chmod(0o755)
    here = Path.home()
    browsers = here / ".cache" / "ms-playwright"
    if browsers.is_dir():
        (home / ".cache" / "ms-playwright").symlink_to(browsers)
    (scratch / "tmp").mkdir()
    env = {
        "PATH": f"{tools}:{os.environ['PATH']}",
        "HOME": str(home),
        "LANG": "C.UTF-8",
        "GIT_SSH_COMMAND": "false",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "false",
        "GIT_CONFIG_NOSYSTEM": "1",
        "UV_CACHE_DIR": os.environ.get("UV_CACHE_DIR", str(here / ".cache" / "uv")),
        "UV_PYTHON_INSTALL_DIR": str(here / ".local" / "share" / "uv" / "python"),
        "npm_config_cache": str(here / ".npm"),
        "CI": "true",
        "GITHUB_ACTIONS": "true",
        "GITHUB_WORKFLOW": job.workflow.split(".")[0],
        "GITHUB_JOB": job.name,
        "GITHUB_EVENT_NAME": job.event,
        "GITHUB_SHA": sha,
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_REF_NAME": "main",
        "GITHUB_REF_TYPE": "branch",
        "GITHUB_WORKSPACE": str(workspace),
        "RUNNER_OS": "Linux",
        "RUNNER_ARCH": "X64",
        "RUNNER_TEMP": str(scratch / "tmp"),
    }
    for name in ("GITHUB_OUTPUT", "GITHUB_ENV", "GITHUB_PATH", "GITHUB_STEP_SUMMARY"):
        (scratch / name).touch()
        env[name] = str(scratch / name)
    return env


def run_job(job: Job, root: Path, logs: Path, steps: Iterable[Step]) -> Iterator[Result]:
    scratch = Path(tempfile.mkdtemp(prefix="ci-local-"))
    try:
        workspace = scratch / "work"
        env = runner_env(job, clone(root, workspace), workspace, scratch)
        failed = False
        for number, step in enumerate(steps, 1):
            if step.refused:
                yield Result(job, step, NOT_RUN, step.refused)
                continue
            if failed:
                yield Result(job, step, NOT_RUN, "an earlier step failed")
                continue
            name = re.sub(r"[^A-Za-z0-9_-]+", "-", job.name).strip("-")
            log = logs / f"{job.workflow.split('.')[0]}-{name}-{number}.log"
            result = _run_step(job, step, env, workspace, log)
            failed = failed or result.state == FAILED
            yield result
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _run_step(job: Job, step: Step, env: dict[str, str], workspace: Path, log: Path) -> Result:
    print(f"running {job.workflow} {job.name}: {step.title}", flush=True)
    script = Path(env["RUNNER_TEMP"]) / "step.sh"
    script.write_text(step.command + "\n", encoding="utf-8")
    started = time.monotonic()
    with log.open("wb") as out:
        code = subprocess.run(
            ["bash", "-e", str(script)],
            cwd=workspace,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            check=False,
        ).returncode
    seconds = time.monotonic() - started
    if code != 0:
        return Result(job, step, FAILED, f"exit {code}, see {log}", seconds)
    if any(Path(env[name]).stat().st_size for name in ("GITHUB_ENV", "GITHUB_PATH")):
        return Result(job, step, FAILED, "sets variables for later steps; not supported", seconds)
    return Result(job, step, PASSED, step.note, seconds)


def main(
    argv: Sequence[str] | None = None,
    root: Path = ROOT,
    known: Sequence[re.Pattern[str]] = KNOWN,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--without", action="append", default=[], help="leave out a full stage")
    parser.add_argument("--only", action="append", default=[], help="only this workflow file")
    parser.add_argument("--logs", type=Path, help="directory for the output of each step")
    args = parser.parse_args(argv)
    gate.by_name(gate.STAGES, args.without)
    jobs = read_jobs(root / ".github" / "workflows")
    unknown = set(args.only) - {job.workflow for job in jobs}
    if unknown:
        raise SystemExit(f"ci-local: no workflow {', '.join(sorted(unknown))}")
    logs = args.logs or Path(tempfile.mkdtemp(prefix="ci-local-logs-"))
    logs.mkdir(parents=True, exist_ok=True)
    print(f"Output of each step: {logs}. Changes that are not committed are not tested.")
    results: list[Result] = []
    for job in jobs:
        if args.only and job.workflow not in args.only:
            continue
        if "if" in job.spec:
            print(f"{job.workflow} {job.name} runs here whatever its condition: {job.spec['if']}")
        for ran in run_job(job, root, logs, steps_of(job, args.without, known)):
            may_fail = ran.state == FAILED and job.spec.get("continue-on-error")
            result = replace(ran, state=ALLOWED) if may_fail else ran
            print(result.line(), flush=True)
            results.append(result)
    print("\nSummary")
    for result in results:
        print(result.line())
    count = {
        state: sum(r.state == state for r in results)
        for state in (PASSED, FAILED, NOT_RUN, ALLOWED)
    }
    print(
        f"{count[PASSED]} passed, {count[FAILED]} failed, {count[NOT_RUN]} not run here,"
        f" {count[ALLOWED]} failed and may"
    )
    return 1 if count[FAILED] else 0


if __name__ == "__main__":
    sys.exit(main())
