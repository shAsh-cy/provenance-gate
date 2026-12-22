"""Secret scan: key-shaped text in staged content, the whole tree or the full git history.

Responsibility: look for API key shapes (Google, Groq, OpenRouter) and private
key headers, and report where one is. A finding is the path, the line and the
shape's name. It must never print the matched text, so a report can be pasted
or logged. It uses the standard library only, because the git hooks run it with
the system Python. Exit status: 0 clean, 1 findings, 2 the scan failed.

What it does not find:
- Amending a commit that already holds a key: only changes against HEAD are staged content.
- A key split over two lines by a line continuation.
- A key inside base64 or any other encoding than UTF-8, UTF-16 and UTF-32.
- PuTTY private key files, which have a header of their own.
"""

import argparse
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import IO

KEY = rb"[A-Za-z0-9_-]"
SHAPES = (
    ("google-key", re.compile(rb"(?:AQ\.|AIza)" + KEY + rb"{30,}")),
    ("groq-key", re.compile(rb"gsk_" + KEY + rb"{20,}")),
    # After a lowercase letter only the present form of the key counts, so that a
    # slug such as task-or-... is not a finding but a key after %3d or \u003d is.
    (
        "openrouter-key",
        re.compile(rb"(?:(?<![a-z])sk-or-|sk-or-v[0-9]+-)" + KEY + rb"{20,}"),
    ),
    ("private-key-header", re.compile(rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")),
)
# Text in UTF-16 or UTF-32, either byte order: single bytes with one or three NULs
# between them, at least as long as the shortest key.
WIDE = tuple(re.compile(rb"[^\0](?:\0{%d}[^\0]){23,}" % nuls) for nuls in (1, 3))
KEPT_ANSWERS = b"bench/state/provider-answers"
"""Ignored by git and still scanned: bodies a provider sent (provgate_bench.provider_answers)."""
SUBMODULE = "160000"
BATCH_FORMAT = "%(objectname) %(objecttype) %(objectsize) %(rest)"


class ScanError(RuntimeError):
    """git failed or a file could not be read, so the result is not known."""


@dataclass(frozen=True, slots=True)
class Finding:
    """``line`` is None when the name of the file holds the key, not its content."""

    where: str
    line: int | None
    shape: str

    def __str__(self) -> str:
        place = ": name" if self.line is None else f":{self.line}"
        return f"{self.where}{place}: {self.shape}"


def shown(name: bytes) -> str:
    """A path as printable text, with any key-shaped part of it removed."""
    for _, pattern in SHAPES:
        name = pattern.sub(b"[removed]", name)
    return name.decode("utf-8", "backslashreplace")


def matches(data: bytes) -> Iterator[tuple[int, str]]:
    """(offset, shape) of every match in ``data`` as it is, so a NUL separates words."""
    for shape, pattern in SHAPES:
        for match in pattern.finditer(data):
            yield match.start(), shape


def wide_matches(data: bytes) -> Iterator[tuple[int, str]]:
    """The matches in the UTF-16 and UTF-32 parts of ``data``."""
    for width, pattern in ((2, WIDE[0]), (4, WIDE[1])):
        for run in pattern.finditer(data):
            for offset, shape in matches(run.group()[::width]):
                yield run.start() + offset * width, shape


def scan_bytes(where: str, data: bytes) -> list[Finding]:
    """Every finding in ``data``, at most one per line and shape."""
    found = set(matches(data))
    if b"\0" in data:
        found.update(wide_matches(data))
    places = {(data.count(b"\n", 0, offset) + 1, shape) for offset, shape in found}
    return [Finding(where, line, shape) for line, shape in sorted(places)]


def scan_name(path: bytes) -> list[Finding]:
    """Findings in a path itself."""
    return [Finding(shown(path), None, s) for s in sorted({s for _, s in matches(path)})]


def git(*args: str, cwd: bytes | None = None) -> bytes:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, check=False)
    if done.returncode != 0:
        raise ScanError(f"git {args[0]} failed with status {done.returncode}")
    return done.stdout


@contextmanager
def cat_file(stdin: IO[bytes] | int) -> Iterator[subprocess.Popen[bytes]]:
    """One ``git cat-file --batch`` process, checked for success when it ends."""
    command = ["git", "cat-file", f"--batch={BATCH_FORMAT}"]
    with subprocess.Popen(command, stdin=stdin, stdout=subprocess.PIPE) as process:
        yield process
    if process.returncode != 0:
        raise ScanError(f"git cat-file failed with status {process.returncode}")


def read_object(stream: IO[bytes]) -> tuple[bytes, bytes, bytes, bytes] | None:
    """The next object as (id, type, path, content); None at the end of the stream."""
    header = stream.readline()
    if not header:
        return None
    fields = header.rstrip(b"\n").split(b" ", 3)
    if len(fields) != 4:
        raise ScanError("git cat-file could not read an object")
    oid, kind, size, path = fields
    data = stream.read(int(size) + 1)
    if len(data) != int(size) + 1:
        raise ScanError("git cat-file ended inside an object")
    return oid, kind, path, data[:-1]


# ---- modes ---------------------------------------------------------------------


def staged_entries() -> list[tuple[bytes | None, bytes]]:
    """(blob id, path) of every entry added or changed in the index against HEAD.

    The id is None when there is no blob to read, as for a submodule."""
    raw = git(
        "diff", "--cached", "--raw", "-z", "--no-abbrev", "--no-renames", "--no-relative",
        "--diff-filter=d",
    )  # fmt: skip
    fields = raw.split(b"\0")[:-1]
    entries: list[tuple[bytes | None, bytes]] = []
    for meta, path in zip(fields[::2], fields[1::2], strict=True):
        _, mode, _, oid, _ = meta.decode("ascii").split(" ")
        readable = mode != SUBMODULE and bool(oid.strip("0"))
        entries.append((oid.encode() if readable else None, path))
    return entries


def scan_staged() -> tuple[list[Finding], int]:
    """The index blobs a commit would record, not the files in the working tree."""
    entries = staged_entries()
    findings: list[Finding] = []
    with cat_file(subprocess.PIPE) as process:
        assert process.stdin is not None
        assert process.stdout is not None
        for oid, path in entries:
            findings += scan_name(path)
            if oid is None:
                continue
            process.stdin.write(oid + b"\n")
            process.stdin.flush()
            item = read_object(process.stdout)
            if item is None:
                raise ScanError("git cat-file ended early")
            findings += scan_bytes(shown(path), item[3])
        process.stdin.close()
    return findings, len(entries)


def scan_tree() -> tuple[list[Finding], int]:
    """Tracked files plus untracked files that are not ignored, as they are on disk, and the
    provider answers that the benchmark keeps, which git ignores."""
    root = git("rev-parse", "--show-toplevel").removesuffix(b"\n")
    listed = git("ls-files", "-z", "--cached", "--others", "--exclude-standard", cwd=root)
    findings: list[Finding] = []
    count = 0
    names = {*listed.split(b"\0"), *kept_answers(root)} - {b""}
    for name in sorted(names):
        findings += scan_name(name)
        path = os.path.join(root, name)
        if os.path.islink(path):
            data = os.readlink(path)
        elif os.path.isfile(path):
            data = read_file(path, name)
        else:  # deleted in the working tree, or a nested repository
            continue
        count += 1
        findings += scan_bytes(shown(name), data)
    return findings, count


def kept_answers(root: bytes) -> Iterator[bytes]:
    """The files under ``KEPT_ANSWERS``, as paths from ``root``. Nothing when it is missing."""
    top = os.path.join(root, KEPT_ANSWERS)
    for folder, _, names in os.walk(top):
        for name in names:
            yield os.path.relpath(os.path.join(folder, name), root)


def read_file(path: bytes, name: bytes) -> bytes:
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError as exc:
        raise ScanError(f"cannot read {shown(name)}") from exc


def stashes() -> list[str]:
    """Every stash. ``refs/stash`` names the newest; its reflog holds the others."""
    if not git("for-each-ref", "refs/stash"):
        return []
    return git("log", "--walk-reflogs", "--format=%H", "refs/stash").decode("ascii").split()


def tree_names(data: bytes, id_length: int) -> Iterator[bytes]:
    """The names in a tree object, which is ``<mode> <name>NUL<binary id>`` repeated."""
    at = 0
    while at < len(data):
        end = data.index(b"\0", at)
        yield data[data.index(b" ", at) + 1 : end]
        at = end + 1 + id_length


def scan_history() -> tuple[list[Finding], int]:
    """Every blob and file name reachable from any ref or stash, and every commit and
    tag message."""
    if git("rev-parse", "--is-shallow-repository").strip() == b"true":
        raise ScanError("this clone is shallow, so its history is incomplete")
    findings: list[Finding] = []
    named: dict[Finding, None] = {}
    count = 0
    command = ["git", "rev-list", "--objects", "--all", *stashes()]
    listing = subprocess.Popen(command, stdout=subprocess.PIPE)
    with listing:
        assert listing.stdout is not None
        with cat_file(listing.stdout) as process:
            assert process.stdout is not None
            while (item := read_object(process.stdout)) is not None:
                oid, kind, path, data = item
                if kind == b"tree":
                    # A file that keeps its content under a second name is listed once,
                    # so names come from the trees; many trees repeat the same name.
                    for name in tree_names(data, len(oid) // 2):
                        for found in scan_name(name):
                            where = f"tree {shown(path)}/{found.where}".replace(" /", " ")
                            named[Finding(where, None, found.shape)] = None
                    continue
                count += 1
                where = f"{kind.decode()} {oid[:12].decode()} {shown(path)}".rstrip()
                findings += scan_bytes(where, data)
    if listing.returncode != 0:
        raise ScanError(f"git rev-list failed with status {listing.returncode}")
    return findings + list(named), count


MODES = {"staged": scan_staged, "tree": scan_tree, "history": scan_history}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="secret_scan.py", description="Scan for key shapes.")
    parser.add_argument("mode", choices=sorted(MODES), help="what to scan")
    mode = parser.parse_args(argv).mode
    try:
        findings, count = MODES[mode]()
    except ScanError as exc:
        print(f"secret-scan: {exc}", file=sys.stderr)
        return 2
    for finding in findings:
        print(finding, file=sys.stderr)
    unit = "objects" if mode == "history" else "files"
    print(f"secret-scan: {mode}: {count} {unit} scanned, {len(findings)} findings")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
