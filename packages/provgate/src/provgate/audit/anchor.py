"""The keyed head anchor of the audit log (ADR 0051).

Responsibility: write and read ``head.json`` in the audit directory, which
names the newest record on disk (``seq`` and ``hash``) and carries an
HMAC-SHA-256 of both under a key derived from the server key. The hash chain
binds every earlier record to that hash, so a rewrite of any anchored record,
or deletion of the newest anchored records, needs the key to go unnoticed.
It can also name the newest record of the segments pruned so far. Before a
gateway writes records it notes in the lock file, signed as well, which record
they follow and which is the last, and afterwards that they are written. Others
can then tell its records from forged ones if it is killed before it anchors
them (ADR 0082).
This module must not read the server key file or decide when to anchor.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from provgate.storage import write_atomic

HEAD_FILE = "head.json"
_DOMAIN = b"provgate audit head anchor v1"
INTENT_AT = 64
"""Where the lock file holds the intent, behind the mark of its holder."""
_INTENT_BYTES = 512
_HEAD = re.compile(r"^(\d+):([0-9a-f]{64})$")


class AnchorError(ValueError):
    """A head anchor file or an expected head is malformed."""


@dataclass(frozen=True, slots=True)
class Head:
    """A record position: its sequence number and chain hash."""

    seq: int
    hash: str

    def text(self) -> str:
        return f"{self.seq}:{self.hash}"

    @staticmethod
    def parse(text: str) -> Head:
        """Parse ``SEQ:HASH`` as printed by ``provgate audit verify``."""
        match = _HEAD.match(text.strip())
        if match is None:
            raise AnchorError("expected head must be SEQ:HASH with a 64-digit hex hash")
        return Head(int(match.group(1)), match.group(2))


def anchor_key(server_key: bytes) -> bytes:
    """A key used only for audit anchors, derived from the server key."""
    return hmac.new(server_key, _DOMAIN, hashlib.sha256).digest()


@dataclass(frozen=True, slots=True)
class Anchor:
    """What ``head.json`` signs: the newest record, and the newest one ever pruned."""

    head: Head
    pruned: Head | None = None


@dataclass(frozen=True, slots=True)
class Intent:
    """Records about to be written: the one they follow and the last of them. Once they
    are written, both name the last."""

    base: Head
    last: Head


def _mac(key: bytes, *heads: Head) -> str:
    text = "|".join(head.text() for head in heads)
    return hmac.new(key, text.encode("ascii"), hashlib.sha256).hexdigest()


def write_anchor(directory: Path, key: bytes, head: Head, pruned: Head | None = None) -> None:
    """Replace ``head.json`` atomically (fsynced, mode 600)."""
    data: dict[str, object] = {"seq": head.seq, "hash": head.hash, "mac": _mac(key, head)}
    if pruned is not None:
        mac = _mac(key, head, pruned, pruned)
        data["pruned"] = {"seq": pruned.seq, "hash": pruned.hash, "mac": mac}
    write_atomic(directory / HEAD_FILE, json.dumps(data, sort_keys=True).encode("ascii"))


def read_anchor(directory: Path, key: bytes) -> Head | None:
    """The anchored head, or None when there is no anchor file.

    Raises AnchorError when the file is malformed or its MAC does not verify.
    """
    anchor = read_signed(directory, key)
    return None if anchor is None else anchor.head


def read_signed(directory: Path, key: bytes) -> Anchor | None:
    """As :func:`read_anchor`, with what was pruned."""
    try:
        raw = json.loads((directory / HEAD_FILE).read_bytes())
    except FileNotFoundError:
        return None
    except (ValueError, RecursionError) as exc:
        raise AnchorError("head anchor is not JSON") from exc
    if not isinstance(raw, dict):
        raise AnchorError("head anchor is not an object")
    head, mac = _fields(raw)
    if not _same(_mac(key, head), mac):
        raise AnchorError("head anchor MAC does not verify")
    if "pruned" not in raw:
        return Anchor(head)
    if not isinstance(raw["pruned"], dict):
        raise AnchorError("head anchor is not an object")
    pruned, mac = _fields(raw["pruned"])
    if not _same(_mac(key, head, pruned, pruned), mac):
        raise AnchorError("head anchor MAC does not verify")
    return Anchor(head, pruned)


def _fields(raw: dict[str, object]) -> tuple[Head, str]:
    seq, digest, mac = raw.get("seq"), raw.get("hash"), raw.get("mac")
    if not (type(seq) is int and isinstance(digest, str) and isinstance(mac, str)):
        raise AnchorError("head anchor fields are missing")
    return Head(seq, digest), mac


def _same(expected: str, given: str) -> bool:
    return hmac.compare_digest(expected.encode(), given.encode("utf-8", "replace"))


def write_intent(lock: Path, key: bytes, intent: Intent) -> None:
    """Only for the holder of ``lock``. Not fsynced: it is for gateways that go on when
    this process is killed, and after a power cut none does."""
    line = f"{intent.base.text()} {intent.last.text()} {_mac(key, intent.base, intent.last)}"
    fd = os.open(lock, os.O_WRONLY | os.O_CLOEXEC)
    try:
        os.pwrite(fd, line.ljust(_INTENT_BYTES).encode("ascii"), INTENT_AT)
    finally:
        os.close(fd)


def read_intent(lock: Path, key: bytes) -> Intent | None:
    """The newest intent, or None when there is none or somebody else changed it."""
    with lock.open("rb") as handle:
        handle.seek(INTENT_AT)
        words = handle.read(_INTENT_BYTES).decode("ascii", "replace").split()
    if len(words) != 3:
        return None
    try:
        base, last = _position(words[0]), _position(words[1])
    except ValueError:
        return None
    return Intent(base, last) if _same(_mac(key, base, last), words[2]) else None


def _position(text: str) -> Head:
    seq, _, digest = text.partition(":")
    return Head(int(seq), digest)
