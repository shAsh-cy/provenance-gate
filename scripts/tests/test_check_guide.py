"""The guide checker, against small guides written for the test and the real one's steps."""

import io
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import check_guide  # noqa: E402
from check_guide import GuideError, Reader, follow, missing_line, parse, replace_once  # noqa: E402

ENV = {"PATH": os.environ["PATH"], "LANG": "C.UTF-8"}


def _follow(tmp_path: Path, guide: str) -> str:
    log = io.StringIO()
    reader = Reader(tmp_path, tmp_path / "source", ENV, log)
    try:
        follow(parse(guide), reader, log)
    finally:
        reader.close()
    return log.getvalue()


def test_the_guide_has_only_blocks_that_are_checked_or_skipped_for_a_reason():
    steps = parse((ROOT / check_guide.GUIDE).read_text(encoding="utf-8"))
    skipped = [s for s in steps if "skip" in s.options]
    assert len([s for s in steps if s.kind == "sh"]) > 40
    assert len(skipped) == 3, [s.line for s in skipped]


@pytest.mark.parametrize(
    ("guide", "problem"),
    [
        ("```yaml\na: 1\n```\n", "needs a directive"),
        ("```sh\ntrue\n", "not closed"),
        ("```text\nx\n```\n", "output without a command"),
        ('<!-- check: skip="" -->\n```sh\nx\n```\n', "needs a reason"),
        ("<!-- check: skpi=x -->\n```sh\nx\n```\n", "unknown directive"),
        ("<!-- check: exit=1 -->\nSome text.\n", "directly before"),
        ("<!-- check: find=~/a -->\n```css\nx\n```\n", "find and replace"),
        ("<!-- check: replace -->\n```css\nx\n```\n", "find and replace"),
        ('<!-- check: until="x" -->\n```sh\nx=1\ny\n```\n', "a block of its own"),
        ("<!-- check: fill=ID -->\n```sh\nx\n```\n", "fill and from"),
    ],
)
def test_a_guide_that_cannot_be_checked_is_refused(guide, problem):
    with pytest.raises(GuideError, match=problem):
        parse(guide)


def test_the_earliest_line_that_is_missing_is_named():
    seen = "one 0123456789abcdef\ntwo   words\nthree in 1.52s\n"
    assert missing_line("one fedcba9876543210\n...\nthree in 9.1s\n", seen) is None
    assert missing_line("two ...\n", seen) is None
    assert missing_line("two words\none ...\n", seen) == "one ..."
    assert missing_line("two\n", seen) == "two"


def test_an_edit_needs_exactly_one_place():
    assert replace_once("a\n  b\nc\n", "  b\n", "  d\n") == "a\n  d\nc\n"
    for content in ("a\n", "b\nb\n", "  b\n"):
        with pytest.raises(GuideError, match="times, not once"):
            replace_once(content, "b\n", "d\n")


def test_commands_edits_and_filled_words_are_carried_out_in_order(tmp_path):
    guide = """
```sh
printf 'x: 1\\n' > ~/f; mkdir ~/d; cd ~/d; export WORD=kept; echo id: 42
```
<!-- check: fill=ID from="id: (\\d+)" -->
```sh
echo "$WORD ID"; pwd
```
```text
kept 42
/home/you/d
```
<!-- check: find=~/f -->
```yaml
x: 1
```
<!-- check: replace -->
```yaml
x: 2
```
```sh
echo 'y: 3' >> ~/f
```
<!-- check: exit=3 -->
```sh
cat ~/f; (exit 3)
```
```text
x: 2
y: 3
```
"""
    _follow(tmp_path, guide)


def test_a_skipped_step_is_not_run_and_the_log_says_why(tmp_path):
    log = _follow(tmp_path, '<!-- check: skip="needs a person" -->\n```sh\ntouch ~/ran\n```\n')
    assert "    skipped: needs a person\n" in log
    assert not (tmp_path / "home" / "ran").exists()


def test_a_whole_output_may_be_stated(tmp_path):
    _follow(tmp_path, "```sh\necho a\n```\n<!-- check: whole -->\n```text\na\n```\n")


@pytest.mark.parametrize(
    ("guide", "problem"),
    [
        ("```sh\nfalse\n```\n", ":1: exit code 1, not 0"),
        ("```sh\necho a\n```\n```text\nb\n```\n", ":4: the output has no line 'b'"),
        (
            "```sh\nprintf 'a\\nb\\n'\n```\n<!-- check: whole -->\n```text\na\n```\n",
            "the output has 2 lines, not 1",
        ),
        ('<!-- check: until="never" -->\n```sh\necho a\n```\n', "did not appear"),
        ("<!-- check: stop=other -->\n", "nothing runs in terminal other"),
    ],
)
def test_the_error_names_the_line_of_the_guide(tmp_path, guide, problem):
    with pytest.raises(GuideError) as error:
        _follow(tmp_path, guide)
    assert problem in str(error.value)


@pytest.mark.parametrize("inherited", [signal.default_int_handler, signal.SIG_IGN])
def test_a_command_goes_on_until_ctrl_c_and_uses_a_free_port(tmp_path, inherited):
    before = signal.signal(signal.SIGINT, inherited)
    guide = """
<!-- check: terminal=server until="up on" -->
```sh
trap 'echo ended > ~/ended; exit 0' INT; echo "up on 8787"; while true; do sleep 0.1; done
```
```text
up on 8787
```
<!-- check: stop=server -->
```sh
cat ~/ended
```
```text
ended
```
"""
    try:
        log = _follow(tmp_path, guide)
    finally:
        signal.signal(signal.SIGINT, before)
    assert "| up on " in log
    assert "| up on 8787" not in log


def test_a_command_in_a_busy_terminal_is_refused(tmp_path):
    guide = """
<!-- check: until="up" -->
```sh
echo up; sleep 60
```
```sh
true
```
"""
    with pytest.raises(GuideError, match="terminal main is busy"):
        _follow(tmp_path, guide)


def test_the_reader_gets_nothing_of_the_person_who_runs_the_check():
    environ = {**os.environ, "PROVGATE_TOKEN": "x", "VIRTUAL_ENV": "/x", "PROVGATE_CONFIG": "/x"}
    env = check_guide.reader_env(environ)
    assert not {"PROVGATE_TOKEN", "PROVGATE_CONFIG", "VIRTUAL_ENV", "HOME"} & set(env)
    assert env["PROVGATE_ENV_FILE"] == os.devnull


def test_the_command_fails_and_says_where(tmp_path):
    guide = tmp_path / "guide.md"
    guide.write_text("```yaml\na: 1\n```\n")
    command = [sys.executable, str(ROOT / "scripts" / "check_guide.py"), "--guide", str(guide)]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    assert done.returncode == 1
    assert "check-guide: line 1: a yaml block needs a directive" in done.stderr
