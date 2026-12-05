"""The keyed head anchor of the audit log (ADR 0051).

Responsibility: write and read ``head.json`` in the audit directory, which
names the newest record on disk (``seq`` and ``hash``) and carries an
HMAC-SHA-256 of both under a key derived from the server key. The hash chain
binds every earlier record to that hash, so a rewrite of any anchored record,
or deletion of the newest anchored records, needs the key to go unnoticed.
This module must not read the server key file or decide when to anchor.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from pathlib import Path

from provgate.storage import write_atomic

HEAD_FILE = "head.json"
_DOMAIN = b"provgate audit head anchor v1"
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


def _mac(key: bytes, head: Head) -> str:
    return hmac.new(key, head.text().encode("ascii"), hashlib.sha256).hexdigest()


def write_anchor(directory: Path, key: bytes, head: Head) -> None:
    """Replace ``head.json`` atomically (fsynced, mode 600)."""
    data = {"seq": head.seq, "hash": head.hash, "mac": _mac(key, head)}
    write_atomic(directory / HEAD_FILE, json.dumps(data, sort_keys=True).encode("ascii"))


def read_anchor(directory: Path, key: bytes) -> Head | None:
    """The anchored head, or None when there is no anchor file.

    Raises AnchorError when the file is malformed or its MAC does not verify.
    """
    try:
        raw = json.loads((directory / HEAD_FILE).read_bytes())
    except FileNotFoundError:
        return None
    except ValueError as exc:
        raise AnchorError("head anchor is not JSON") from exc
    if not isinstance(raw, dict):
        raise AnchorError("head anchor is not an object")
    seq, digest, mac = raw.get("seq"), raw.get("hash"), raw.get("mac")
    if not (isinstance(seq, int) and isinstance(digest, str) and isinstance(mac, str)):
        raise AnchorError("head anchor fields are missing")
    head = Head(seq, digest)
    if not hmac.compare_digest(_mac(key, head), mac):
        raise AnchorError("head anchor MAC does not verify")
    return head
