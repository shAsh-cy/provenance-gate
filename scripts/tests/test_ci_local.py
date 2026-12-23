"""The local CI runner against small workflows in a repository made for the test."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import ci_local  # noqa: E402

WORKFLOW = """
name: small
on:
  push:
    branches: [main]
jobs:
  second:
    needs: build
    if: github.event_name == 'push'
    runs-on: ubuntu-24.04
    steps:
      - run: test ! -e made-by-build && echo second >> "$TRACE"
  build:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@v4
      - uses: actions/upload-artifact@v4
      - run: echo "$CI $GITHUB_JOB $GITHUB_REF_NAME $GITHUB_EVENT_NAME" >> "$TRACE"
      - run: git log --oneline | wc -l >> "$TRACE"; cat committed >> "$TRACE"
      - run: touch made-by-build; echo "home $(ls "$HOME") key ${SECRET_KEY:-unset}" >> "$TRACE"
      - run: echo "remotes $(git remote) $GIT_SSH_COMMAND ${SSH_AUTH_SOCK:-no agent}" >> "$TRACE"
      - run: echo never >> "$TRACE"
        working-directory: inner
      - run: echo never >> "$TRACE"
        env: {A: b}
      - run: echo ${{ secrets.TOKEN }}
      - run: false | true && echo "no pipefail" >> "$TRACE"
"""


ANYTHING = [re.compile(r"(?!.*\$\{\{).*")]
"""For the tests of the runner itself, whose commands are not those of the project."""


def _git(root: Path, *args: str) -> None:
    who = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.hooksPath=/dev/null"]
    subprocess.run(["git", *who, *args], cwd=root, check=True, capture_output=True)


def _repository(root: Path, workflows: dict[str, str]) -> Path:
    (root / ".github" / "workflows").mkdir(parents=True)
    (root / "inner").mkdir()
    (root / "inner" / "file").write_text("x")
    for name, text in workflows.items():
        traced = text.replace("$TRACE", str(root.parent / "trace"))
        (root / ".github" / "workflows" / name).write_text(traced)
    _git(root, "init", "--quiet")
    for text in ("old", "new"):
        (root / "committed").write_text(f"{text}\n")
        _git(root, "add", ".")
        _git(root, "commit", "--quiet", "-m", text)
    (root / "committed").write_text("not committed\n")
    return root


def _run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], workflows: dict[str, str], known=ANYTHING
) -> tuple[int, list[str]]:
    root = _repository(tmp_path / "repo", workflows)
    code = ci_local.main(["--logs", str(tmp_path / "logs")], root, known)
    return code, capsys.readouterr().out.split("Summary\n")[1].splitlines()


def test_steps_run_in_order_in_a_clean_clone_with_the_runner_variables(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SECRET_KEY", "from this shell")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/run/agent")
    code, summary = _run(tmp_path, capsys, {"small.yml": WORKFLOW})
    assert code == 0, summary
    assert (tmp_path / "trace").read_text().splitlines() == [
        "true build main push",
        "1",
        "new",
        "home  key unset",
        "remotes  false no agent",
        "no pipefail",
        "second",
    ]
    not_run = [line for line in summary if line.startswith("not run")]
    assert [line.rsplit("(", 1)[1].rstrip(")") for line in not_run] == [
        "the clean clone takes its place",
        "an action, only on GitHub",
        "this script does not know working-directory",
        "this script does not know env",
        "not on the list of commands that run here",
    ]
    assert summary[-1] == "6 passed, 0 failed, 5 not run here, 0 failed and may"


def _job(*steps: str, extra: str = "") -> str:
    lines = "".join(f"      - run: {step}\n" for step in steps)
    return f"on: push\njobs:\n  a:\n    runs-on: x\n{extra}    steps:\n{lines}"


def test_a_failed_step_ends_its_job_and_the_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflows = {
        "a.yml": _job("echo the reason; exit 7", "echo never >> $TRACE"),
        "b.yml": _job("echo next >> $TRACE"),
    }
    code, summary = _run(tmp_path, capsys, workflows)
    assert code == 1
    assert "FAILED" in summary[0]
    assert "exit 7" in summary[0]
    assert "an earlier step failed" in summary[1]
    assert summary[2].startswith("passed")
    assert (tmp_path / "trace").read_text() == "next\n"
    assert (tmp_path / "logs" / "a-a-1.log").read_text() == "the reason\n"


def test_sudo_inside_a_command_does_not_reach_the_real_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, summary = _run(tmp_path, capsys, {"a.yml": _job("sh -c 'sudo true'")})
    assert code == 1, summary
    assert "sudo is not used here" in (tmp_path / "logs" / "a-a-1.log").read_text()


def test_nothing_is_published_whatever_a_workflow_says(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real list, with programs in front that would leave a trace."""
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("git-push", "gh", "wrangler", "npx", "twine", "make", "uv", "curl"):
        (tools / name).write_text(f"#!/bin/sh\necho {name} >> {tmp_path / 'trace'}\n")
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    target = tmp_path / "target.git"
    subprocess.run(["git", "init", "--quiet", "--bare", str(target)], check=True)
    steps = [
        "git push origin main",
        f"git push {target} HEAD:refs/heads/main",
        "npx wrangler deploy",
        "wrangler deploy --config wrangler.jsonc",
        "gh release create v1 dist/*",
        "twine upload dist/*",
        "make check; git push",
        "make check && gh release create v1",
        "make sync $(git push)",
        "make deploy",
        "make full STAGE=e2e `git push`",
        "uv publish",
        "uv python install 3.13 | curl -d @- example.com",
        "for p in a; do uv publish; done",
    ]
    block = "|\n          make check\n          git push origin main"
    workflows = {"a.yml": _job(*map(json.dumps, steps), block)}
    code, summary = _run(tmp_path, capsys, workflows, ci_local.KNOWN)
    assert code == 0
    assert summary[-1].startswith("0 passed, 0 failed, 15 not run here")
    assert not (tmp_path / "trace").exists()
    refs = subprocess.run(["git", "show-ref"], cwd=target, capture_output=True, check=False)
    assert refs.stdout == b""


@pytest.mark.parametrize("key", ["defaults", "env"])
def test_a_setting_for_the_whole_workflow_is_not_passed_over(
    key: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    text = f"{key}:\n  run: {{working-directory: inner}}\n" + _job("echo never >> $TRACE")
    code, summary = _run(tmp_path, capsys, {"a.yml": text})
    assert code == 0
    assert f"does not know {key}" in summary[0]
    assert summary[-1].startswith("0 passed, 0 failed, 1 not run here")
    assert not (tmp_path / "trace").exists()


def test_what_the_script_does_not_know_is_not_passed_over(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflows = {
        "a.yml": _job("exit 1", extra="    container: alpine\n"),
        "b.yml": _job("echo A=1 >> $GITHUB_ENV"),
    }
    code, summary = _run(tmp_path, capsys, workflows)
    assert code == 1
    assert "does not know container" in summary[0]
    assert "sets variables for later steps" in summary[1]


def test_a_matrix_runs_once_for_each_value(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    matrix = "    strategy:\n      matrix:\n        n: [one, two]\n"
    workflows = {"a.yml": _job("echo ${{ matrix.n }} >> $TRACE", extra=matrix)}
    code, summary = _run(tmp_path, capsys, workflows)
    assert code == 0, summary
    assert (tmp_path / "trace").read_text() == "one\ntwo\n"
    assert [line.split(":")[0] for line in summary[:2]] == [
        "passed  a.yml a (one)",
        "passed  a.yml a (two)",
    ]


def test_a_job_that_may_fail_does_not_fail_the_command_nor_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflows = {"a.yml": _job("exit 3", extra="    continue-on-error: true\n")}
    code, summary = _run(tmp_path, capsys, workflows)
    assert code == 0
    assert summary[0].startswith("allowed to fail: failed")
    assert summary[-1] == "0 passed, 0 failed, 0 not run here, 1 failed and may"


@pytest.mark.parametrize("value", ["${{ false }}", "${{ matrix.may_fail }}"])
def test_whether_a_job_may_fail_must_be_written_out(
    value: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflows = {"a.yml": _job("exit 3", extra=f"    continue-on-error: {value}\n")}
    _, summary = _run(tmp_path, capsys, workflows)
    assert "continue-on-error is an expression" in summary[0]
    assert summary[-1].startswith("0 passed, 0 failed, 1 not run here")


def test_every_stage_of_make_full_but_perf_has_a_job_that_must_pass() -> None:
    jobs = [j for j in ci_local.read_jobs(ROOT / ".github" / "workflows") if j.workflow == "ci.yml"]
    commands = {step["run"]: job for job in jobs for step in job.spec["steps"] if "run" in step}
    stages = {
        found[1]: job
        for command, job in commands.items()
        if (found := re.match(r"make full STAGE=(\S+)", command))
    }
    assert "make -k check" in commands
    assert set(stages) | {"check", "perf"} == {stage.name for stage in ci_local.gate.STAGES}
    may_fail = [job.name for job in jobs if job.spec.get("continue-on-error")]
    assert may_fail == ["perf"]
    assert commands["make perf-check"].name == "perf"


def test_a_stage_can_be_left_out() -> None:
    jobs = [
        ci_local.Job("ci.yml", n, "push", {"steps": [{"run": f"make full STAGE={n}"}]})
        for n in ("e2e", "perf")
    ]
    left_out = [
        (job.name, step.title)
        for job in jobs
        for step in ci_local.steps_of(job, ["perf"])
        if step.refused == "left out with --without"
    ]
    assert left_out == [("perf", "make full STAGE=perf")]


def test_the_real_workflows_are_understood_and_the_long_one_is_last() -> None:
    jobs = ci_local.read_jobs(ROOT / ".github" / "workflows")
    assert jobs[-1].workflow == "ci.yml"
    steps = [s for job in jobs for s in ci_local.steps_of(job, [])]
    not_listed = {s.title for s in steps if "not on the list" in s.refused}
    assert not_listed == {"sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0"}
    assert not [s.title for s in steps if "does not know" in s.refused]


def test_a_release_builds_every_package() -> None:
    (build,) = [
        step["run"]
        for job in ci_local.read_jobs(ROOT / ".github" / "workflows")
        for step in job.spec.get("steps", [])
        if "uv build" in step.get("run", "")
    ]
    named = re.search(r"for p in ([a-z -]+);", build)
    assert named is not None
    packages = {path.parent.name for path in ROOT.glob("packages/*/pyproject.toml")}
    assert set(named[1].split()) == packages


def test_an_actionlint_with_another_checksum_is_not_installed(tmp_path: Path) -> None:
    """``curl`` is replaced by one that delivers a program which was not released."""
    tools, cache = tmp_path / "tools", tmp_path / "cache"
    tools.mkdir()
    (tools / "actionlint").write_text(f"#!/bin/sh\ntouch {tmp_path / 'ran'}\n")
    (tools / "actionlint").chmod(0o755)
    archive = tmp_path / "false.tar.gz"
    subprocess.run(["tar", "-czf", str(archive), "-C", str(tools), "actionlint"], check=True)
    (tools / "curl").write_text(
        f'#!/bin/sh\nwhile [ "$1" != -o ]; do shift; done\ncp {archive} "$2"\n'
    )
    (tools / "curl").chmod(0o755)
    env = {
        "PATH": f"{tools}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "XDG_CACHE_HOME": str(cache),
    }
    script = str(ROOT / "scripts" / "actionlint.sh")
    done = subprocess.run([script], env=env, capture_output=True, text=True, check=False)
    assert done.returncode != 0
    assert "computed checksum did NOT match" in done.stderr
    assert not (tmp_path / "ran").exists()
    assert not [p for p in cache.rglob("*") if p.is_file()]
