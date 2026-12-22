"""Follow docs/BEGINNERS_GUIDE.md in a new clone: ``python scripts/check_guide.py``.

Responsibility: take every command, file edit and stated output from the guide,
carry them out in order in a temporary clone of HEAD with an empty home
directory, and fail at the earliest place where the output is not the one the
guide states. It must not contain a command of its own that the guide lacks,
apart from the clone, and it must not judge the prose.

Every fenced block is one step. An ``sh`` block is run. A ``text`` block states
output of the ``sh`` block before it: its lines must appear in that order, and
``...`` stands for anything. A block of another kind needs a directive, an HTML
comment that a reader does not see, directly before it:

- ``check: skip="reason"``: not carried out; the reason is required and printed.
- ``check: clone``: the clone of the project, taken from this repository.
- ``check: terminal=NAME``: run in that terminal; ``main`` without it. Every
  terminal keeps its own directory and environment.
- ``check: until="text"``: the command goes on running. The step ends when the
  text appears, and ``check: stop=NAME`` alone presses Ctrl-C in that terminal.
  Such a command has a block of its own, since nothing of it is kept.
- ``check: exit=N``: the exit code to expect, 0 without it.
- ``check: fill=WORD from="regex"``: before the block is run, WORD in it is
  replaced by the group of the regex in the output before it.
- ``check: whole``: the output has the stated lines and no other.
- ``check: find=FILE``, then ``check: replace``: an edit; the text to find must
  occur once in the file.

The ports in ``PORTS`` are replaced by free ones, so a gateway of the person who
runs the check is left alone.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import pty
import re
import select
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

ROOT = Path(__file__).resolve().parent.parent
GUIDE = Path("docs/BEGINNERS_GUIDE.md")
PORTS = ("8787", "4317")
MAIN = "main"
STEP_SECONDS = 600
START_SECONDS = 120
STOP_SECONDS = 30
KEYS = frozenset(
    {
        "skip",
        "clone",
        "terminal",
        "until",
        "stop",
        "exit",
        "fill",
        "from",
        "find",
        "replace",
        "whole",
    }
)
_DIRECTIVE = re.compile(r"<!-- check: (.*) -->")
_FENCE = re.compile(r"\s*```(\w*)\s*")
_ESCAPES = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_SAVE = """
code=$?
{ declare -px; printf 'cd %q\\numask %s\\n' "$PWD" "$(umask)"; } > "$GUIDE_STATE"
exit $code
"""


class GuideError(Exception):
    """The guide is wrong or cannot be read; the message names the line."""


@dataclass(frozen=True, slots=True)
class Step:
    """One fenced block, or a directive that stands alone."""

    line: int
    kind: str
    """The language of the block; empty for a directive alone."""
    text: str
    options: Mapping[str, str] = field(default_factory=dict)

    @property
    def terminal(self) -> str:
        return self.options.get("terminal", MAIN)


# ---- reading the guide -------------------------------------------------------


def parse_options(text: str, line: int) -> dict[str, str]:
    options = {}
    for word in shlex.split(text):
        key, _, value = word.partition("=")
        if key not in KEYS:
            raise GuideError(f"line {line}: unknown directive {key!r}")
        options[key] = value
    if options.get("skip") == "":
        raise GuideError(f"line {line}: skip needs a reason")
    if ("fill" in options) != ("from" in options):
        raise GuideError(f"line {line}: fill and from go together")
    return options


def parse(guide: str) -> list[Step]:
    """The steps of the guide in order. Refuses a block that nothing would check."""
    steps: list[Step] = []
    options: dict[str, str] = {}
    lines = enumerate(guide.splitlines(), start=1)
    for number, line in lines:
        if found := _DIRECTIVE.fullmatch(line.strip()):
            options = parse_options(found[1], number)
            if "stop" in options:
                steps.append(Step(number, "", "", options))
                options = {}
        elif fence := _FENCE.fullmatch(line):
            indent = len(line) - len(line.lstrip())
            body = []
            for _, inner in lines:
                if inner.strip() == "```":
                    break
                body.append(inner[indent:])
            else:
                raise GuideError(f"line {number}: the block is not closed")
            steps.append(Step(number, fence[1], "".join(f"{x}\n" for x in body), options))
            options = {}
        elif line.strip() and options:
            raise GuideError(f"line {number}: a directive must be directly before its block")
    check(steps)
    return steps


def check(steps: Sequence[Step]) -> None:
    previous: Step | None = None
    for step in steps:
        edits = step.options.keys() & {"skip", "find", "replace"}
        if step.kind not in ("sh", "text", "") and not edits:
            raise GuideError(f"line {step.line}: a {step.kind} block needs a directive")
        after_find = previous is not None and "find" in previous.options
        if after_find != ("replace" in step.options):
            raise GuideError(f"line {step.line}: find and replace go together")
        if "until" in step.options and step.text.count("\n") != 1:
            raise GuideError(f"line {step.line}: a command that goes on needs a block of its own")
        if step.kind == "text" and not edits and previous is None:
            raise GuideError(f"line {step.line}: output without a command")
        previous = step
    if previous is not None and "find" in previous.options:
        raise GuideError(f"line {previous.line}: find and replace go together")


# ---- comparing output --------------------------------------------------------

_VOLATILE = (
    (re.compile(r"\b[0-9a-f]{12,}\b"), "HEX"),
    (re.compile(r"\bpgt_[\w-]+"), "TOKEN"),
    (re.compile(r"code=[\w-]{20,}"), "code=CODE"),
    (re.compile(r"\b[a-z0-9]{20}\.localhost"), "NAME.localhost"),
    (re.compile(r"\b\d+(\.\d+)?\s?m?s\b"), "TIME"),
)


def plain(text: str) -> str:
    """The text without what differs from run to run, and with single spaces."""
    text = _ESCAPES.sub("", text)
    for pattern, word in _VOLATILE:
        text = pattern.sub(word, text)
    return " ".join(text.split())


def missing_line(stated: str, seen: str) -> str | None:
    """The earliest stated line that the output does not have, in order; None if all are there."""
    lines = iter([plain(line) for line in seen.splitlines()])
    for raw in stated.splitlines():
        wanted = plain(raw)
        if wanted in ("", "..."):
            continue
        pattern = re.compile(".*".join(re.escape(part) for part in wanted.split("...")))
        if not any(pattern.fullmatch(line) for line in lines):
            return raw
    return None


def filled(text: str) -> int:
    """How many lines are not blank."""
    return sum(bool(line.strip()) for line in text.splitlines())


# ---- edits -------------------------------------------------------------------


def replace_once(content: str, old: str, new: str) -> str:
    """``content`` with its only ``old`` replaced; whole lines, so indentation counts."""
    lines, wanted = content.splitlines(keepends=True), old.splitlines(keepends=True)
    size = len(wanted)
    places = [i for i in range(len(lines)) if lines[i : i + size] == wanted]
    if len(places) != 1:
        raise GuideError(f"the text to find occurs {len(places)} times, not once")
    return "".join([*lines[: places[0]], new, *lines[places[0] + size :]])


# ---- terminals ---------------------------------------------------------------


class Running:
    """A command that goes on, in a terminal of its own, as a person starts it."""

    def __init__(self, script: str, env: Mapping[str, str], cwd: Path) -> None:
        # A process started in the background ignores Ctrl-C, and so would its children.
        if signal.getsignal(signal.SIGINT) is signal.SIG_IGN:
            signal.signal(signal.SIGINT, signal.default_int_handler)
        self._master, slave = pty.openpty()
        self._process = subprocess.Popen(
            ["/bin/bash", "-c", script],
            cwd=cwd,
            env=dict(env),
            stdin=slave,
            stdout=slave,
            stderr=slave,
            start_new_session=True,
        )
        os.close(slave)
        self.output = ""

    def wait_for(self, text: str, seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while text not in self.output and time.monotonic() < deadline:
            if not self._read(0.2) and self._process.poll() is not None:
                break
        return text in self.output

    def stop(self) -> None:
        """Ctrl-C, and later the end of the whole group if that was not enough."""
        self._signal(signal.SIGINT)
        deadline = time.monotonic() + STOP_SECONDS
        while self._process.poll() is None and time.monotonic() < deadline:
            self._read(0.2)
        ended = self._process.poll() is not None
        if not ended:
            self._signal(signal.SIGKILL)
        self._process.wait()
        os.close(self._master)
        if not ended:
            raise GuideError(f"the command still ran {STOP_SECONDS} s after Ctrl-C")

    def _signal(self, number: signal.Signals) -> None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(self._process.pid, number)

    def _read(self, seconds: float) -> bool:
        if not select.select([self._master], [], [], seconds)[0]:
            return False
        try:
            data = os.read(self._master, 65536)
        except OSError:  # the other end is closed
            time.sleep(0.05)
            return False
        self.output += data.decode("utf-8", "replace").replace("\r", "")
        return bool(data)


class Reader:
    """Carries out the steps as a reader with an empty home directory would."""

    def __init__(self, work: Path, source: Path, env: Mapping[str, str], log: IO[str]) -> None:
        self.home = work / "home"
        self.home.mkdir()
        self._state = work / "state"
        self._state.mkdir()
        self._source = source
        self._env = {**env, "HOME": str(self.home)}
        self._log = log
        self._running: dict[str, Running] = {}
        self._ports = dict(zip(PORTS, free_ports(len(PORTS)), strict=True))
        self._find: Step | None = None
        self.output = ""

    def close(self) -> None:
        for name in list(self._running):
            with contextlib.suppress(GuideError):
                self._running.pop(name).stop()

    def do(self, step: Step) -> None:
        for option, action in self._actions().items():
            if option in step.options:
                action(step)
                return
        if step.kind == "text":
            self._compare(step)
        else:
            self._run(step)

    def _actions(self) -> dict[str, Callable[[Step], None]]:
        return {
            "skip": self._skip,
            "stop": self._stop,
            "clone": self._clone,
            "find": self._remember,
            "replace": self._replace,
            "until": self._start,
        }

    def _skip(self, step: Step) -> None:
        self._log.write(f"    skipped: {step.options['skip']}\n")

    # ---- commands ----

    def _run(self, step: Step) -> None:
        if step.terminal in self._running:
            raise GuideError(f"terminal {step.terminal} is busy")
        done = subprocess.run(
            ["/bin/bash", "-c", self._script(step, _SAVE)],
            cwd=self.home,
            env=self._shell_env(step),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=STEP_SECONDS,
            check=False,
        )
        self._saw(done.stdout)
        expected = int(step.options.get("exit", "0"))
        if done.returncode != expected:
            raise GuideError(f"exit code {done.returncode}, not {expected}")

    def _start(self, step: Step) -> None:
        if step.terminal in self._running:
            raise GuideError(f"terminal {step.terminal} is busy")
        running = Running(self._script(step, ""), self._shell_env(step), self.home)
        self._running[step.terminal] = running
        found = running.wait_for(self._here(step.options["until"]), START_SECONDS)
        self._saw(running.output)
        if not found:
            raise GuideError(f"{step.options['until']!r} did not appear")

    def _stop(self, step: Step) -> None:
        name = step.options["stop"]
        if name not in self._running:
            raise GuideError(f"nothing runs in terminal {name}")
        self._running.pop(name).stop()

    def _clone(self, _: Step) -> None:
        clone = self.home / "provenance-gate"
        subprocess.run(["git", "clone", "-q", str(self._source), str(clone)], check=True)

    def _script(self, step: Step, after: str) -> str:
        text = self._here(step.text)
        if "fill" in step.options:
            found = re.findall(step.options["from"], self.output)
            if not found:
                raise GuideError(f"no {step.options['fill']} in the output before")
            text = text.replace(step.options["fill"], found[-1])
        return f'[ ! -e "$GUIDE_STATE" ] || . "$GUIDE_STATE"\n{text}{after}'

    def _shell_env(self, step: Step) -> dict[str, str]:
        return {**self._env, "GUIDE_STATE": str(self._state / step.terminal)}

    def _saw(self, output: str) -> None:
        self.output = output
        self._log.write("".join(f"    | {line}\n" for line in output.splitlines()))

    # ---- files and output ----

    def _path(self, step: Step, key: str) -> Path:
        return Path(step.options[key].replace("~", str(self.home), 1))

    def _remember(self, step: Step) -> None:
        self._find = step

    def _replace(self, step: Step) -> None:
        if self._find is None:
            raise GuideError("replace without find")
        path, old = self._path(self._find, "find"), self._here(self._find.text)
        content = path.read_text(encoding="utf-8")
        path.write_text(replace_once(content, old, self._here(step.text)), encoding="utf-8")
        self._find = None

    def _compare(self, step: Step) -> None:
        seen = self.output.replace(str(self.home), "/home/you")
        line = missing_line(self._here(step.text), seen)
        if line is not None:
            raise GuideError(f"the output has no line {line.strip()!r}")
        if "whole" in step.options and filled(seen) != filled(step.text):
            raise GuideError(f"the output has {filled(seen)} lines, not {filled(step.text)}")

    def _here(self, text: str) -> str:
        for stated, free in self._ports.items():
            text = re.sub(rf"\b{stated}\b", free, text)
        return text


def free_ports(count: int) -> list[str]:
    """Ports nobody listens on, all different."""
    with contextlib.ExitStack() as stack:
        sockets = [stack.enter_context(socket.socket()) for _ in range(count)]
        for sock in sockets:
            sock.bind(("127.0.0.1", 0))
        return [str(sock.getsockname()[1]) for sock in sockets]


# ---- the whole guide ---------------------------------------------------------


def reader_env(environ: Mapping[str, str]) -> dict[str, str]:
    """A small environment: uv and Node, their download caches, and nothing of the person's."""
    tools = [shutil.which(name, path=environ.get("PATH")) for name in ("uv", "node")]
    found = [str(Path(tool).parent) for tool in tools if tool is not None]
    env = {
        "PATH": os.pathsep.join([*found, "/usr/local/bin", "/usr/bin", "/bin"]),
        "LANG": "C.UTF-8",
        "TERM": "dumb",
        "NO_COLOR": "1",
        "PROVGATE_ENV_FILE": os.devnull,
        "GIT_CONFIG_GLOBAL": os.devnull,
    }
    asked = {
        "UV_CACHE_DIR": ("uv", "cache", "dir"),
        "UV_PYTHON_INSTALL_DIR": ("uv", "python", "dir"),
        "npm_config_cache": ("npm", "config", "get", "cache"),
    }
    for name, command in asked.items():
        done = subprocess.run(
            command, capture_output=True, text=True, check=True, env=dict(environ)
        )
        env[name] = _ESCAPES.sub("", done.stdout).strip()
    return env


def follow(steps: Sequence[Step], reader: Reader, log: IO[str]) -> None:
    """Every step in order; the error of the earliest wrong one names its line."""
    for step in steps:
        words = step.text.strip().splitlines()
        shown = words[0] if words else " ".join(f"{k}={v}" for k, v in step.options.items())
        log.write(f"line {step.line}: {shown}\n")
        log.flush()
        started = time.monotonic()
        try:
            reader.do(step)
        except (GuideError, OSError, subprocess.SubprocessError) as exc:
            raise GuideError(f"{GUIDE}:{step.line}: {exc}") from exc
        if (seconds := time.monotonic() - started) >= 1:
            log.write(f"    {seconds:.0f} s\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Follow the beginner guide in a new clone.")
    parser.add_argument("--guide", type=Path, default=ROOT / GUIDE)
    args = parser.parse_args(argv)
    started = time.monotonic()
    try:
        steps = parse(args.guide.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory(prefix="provgate-guide-") as work:
            reader = Reader(Path(work), ROOT, reader_env(os.environ), sys.stdout)
            try:
                follow(steps, reader, sys.stdout)
            finally:
                reader.close()
    except GuideError as exc:
        print(f"check-guide: {exc}", file=sys.stderr)
        return 1
    skipped = sum("skip" in step.options for step in steps)
    seconds = time.monotonic() - started
    print(f"check-guide: {len(steps) - skipped} steps agree, {skipped} skipped, in {seconds:.0f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
