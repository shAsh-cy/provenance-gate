"""Secret scan: key-shaped text in staged content, the whole tree or the full git history.

Responsibility: look for API key shapes (Google, Groq, OpenRouter) and private
key headers, and report where one is. A finding is the path, the line and the
shape's name. It must never print the matched text, so a report can be pasted
or logged. It uses the standard library only, because the pre-commit hook runs
it with the system Python. Exit status: 0 clean, 1 findings, 2 the scan failed.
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
    # Not after a letter, so a slug such as task-or-... does not match, unless
    # that letter belongs to an escape such as \n in a JSON string.
    ("openrouter-key", re.compile(rb"(?:(?<![a-z])|(?<=\\[nrt]))sk-or-" + KEY + rb"{20,}")),
    ("private-key-header", re.compile(rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")),
)
SUBMODULE = "160000"
BATCH_FORMAT = "%(objectname) %(objecttype) %(objectsize) %(rest)"


class ScanError(RuntimeError):
    """git failed or a file could not be read, so the result is not known."""


@dataclass(frozen=True, slots=True)
class Finding:
    where: str
    line: int
    shape: str

    def __str__(self) -> str:
        return f"{self.where}:{self.line}: {self.shape}"


def shown(name: bytes) -> str:
    """A path as printable text, with any key-shaped part of it removed."""
    for _, pattern in SHAPES:
        name = pattern.sub(b"[removed]", name)
    return name.decode("utf-8", "backslashreplace")


def scan_bytes(where: str, data: bytes) -> list[Finding]:
    """Every finding in ``data``. NUL bytes are dropped so UTF-16 text is read too."""
    text = data.replace(b"\0", b"")
    found = {
        Finding(where, text.count(b"\n", 0, match.start()) + 1, shape)
        for shape, pattern in SHAPES
        for match in pattern.finditer(text)
    }
    return sorted(found, key=lambda f: (f.line, f.shape))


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


def staged_entries() -> list[tuple[bytes, bytes]]:
    """(blob id, path) of every file added or changed in the index against HEAD."""
    raw = git(
        "diff", "--cached", "--raw", "-z", "--no-abbrev", "--no-renames", "--no-relative",
        "--diff-filter=d",
    )  # fmt: skip
    fields = raw.split(b"\0")[:-1]
    entries = []
    for meta, path in zip(fields[::2], fields[1::2], strict=True):
        _, mode, _, oid, _ = meta.decode("ascii").split(" ")
        if mode != SUBMODULE and oid.strip("0"):
            entries.append((oid.encode(), path))
    return entries


def scan_staged() -> tuple[list[Finding], int]:
    """The index blobs a commit would record, not the files in the working tree."""
    entries = staged_entries()
    findings: list[Finding] = []
    with cat_file(subprocess.PIPE) as process:
        assert process.stdin is not None
        assert process.stdout is not None
        for oid, path in entries:
            process.stdin.write(oid + b"\n")
            process.stdin.flush()
            item = read_object(process.stdout)
            if item is None:
                raise ScanError("git cat-file ended early")
            findings += scan_bytes(shown(path), item[3])
        process.stdin.close()
    return findings, len(entries)


def scan_tree() -> tuple[list[Finding], int]:
    """Tracked files plus untracked files that are not ignored, as they are on disk."""
    root = git("rev-parse", "--show-toplevel").removesuffix(b"\n")
    listed = git("ls-files", "-z", "--cached", "--others", "--exclude-standard", cwd=root)
    findings: list[Finding] = []
    count = 0
    for name in sorted(set(listed.split(b"\0")) - {b""}):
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


def read_file(path: bytes, name: bytes) -> bytes:
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError as exc:
        raise ScanError(f"cannot read {shown(name)}") from exc


def scan_history() -> tuple[list[Finding], int]:
    """Every blob reachable from any ref, and every commit and tag message."""
    if git("rev-parse", "--is-shallow-repository").strip() == b"true":
        raise ScanError("this clone is shallow, so its history is incomplete")
    findings: list[Finding] = []
    count = 0
    listing = subprocess.Popen(["git", "rev-list", "--objects", "--all"], stdout=subprocess.PIPE)
    with listing:
        assert listing.stdout is not None
        with cat_file(listing.stdout) as process:
            assert process.stdout is not None
            while (item := read_object(process.stdout)) is not None:
                oid, kind, path, data = item
                if kind == b"tree":
                    continue
                count += 1
                where = f"{kind.decode()} {oid[:12].decode()} {shown(path)}".rstrip()
                findings += scan_bytes(where, data)
    if listing.returncode != 0:
        raise ScanError(f"git rev-list failed with status {listing.returncode}")
    return findings, count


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
