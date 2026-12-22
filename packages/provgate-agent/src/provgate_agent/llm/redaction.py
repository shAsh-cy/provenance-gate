"""Taking a key out of a provider's answer before any of it is kept.

Responsibility: find the key that was sent in the forms in which an answer can
repeat it (as it is, in base64, also as a part of a longer text, with
``\\uXXXX`` escapes, percent-encoded, or shortened by the provider), and cut a
body to a size without leaving the start of a key at the cut. It must not log or
raise anything that holds the key.
"""

from __future__ import annotations

import re
from base64 import b64encode
from collections.abc import Iterable

REMOVED = b"[key]"
KEY_ROOM = 4096
"""Bytes read past a cut, more than any form of a key takes, so none is seen only in part."""
MIN_BASE64 = 8
"""A shorter piece of base64 is found in ordinary text."""
MIN_PART = 8
"""So many characters of a key in a row are a part of it; fewer are found in ordinary text."""
_BASE64 = r"[A-Za-z0-9+/_-]?"


def sent_key(key: str) -> re.Pattern[bytes]:
    """Every form of ``key``, which must not be empty."""
    forms = [_escaped(key)]
    raw = key.encode()
    for before, unsure in ((0, 0), (1, 2), (2, 3)):  # bytes ahead of it in a group of three
        text = b64encode(bytes(before) + raw).decode().rstrip("=")
        cut = (before + len(raw)) % 3 != 0
        sure = text[unsure : len(text) - cut]
        if len(sure) < MIN_BASE64:
            continue
        ends = _BASE64 if unsure else "", _BASE64 + "=*" if cut else ""
        for form in {sure, sure.replace("+", "-").replace("/", "_")}:
            forms.append(ends[0] + _escaped(form) + ends[1])
    for start in range(len(key) - MIN_PART + 1):
        forms.append(_escaped(key[start : start + MIN_PART]) + "[A-Za-z0-9_-]*")
    return re.compile("|".join(forms).encode())


def _escaped(text: str) -> str:
    """A pattern for ``text`` in which any character may be a JSON escape or percent-encoded."""
    return "".join(_character(c) for c in text)


def _character(char: str) -> str:
    digits = "".join(f"[{d}{d.upper()}]" if d.isalpha() else d for d in f"{ord(char):04x}")
    plain = r"\\*/" if char == "/" else re.escape(char)
    percent = "".join(f"%{b >> 4:x}{b & 15:x}" for b in char.encode())
    return rf"(?:{plain}|\\+u{digits}|(?i:{percent}))"


def redacted(raw: bytes, patterns: Iterable[re.Pattern[bytes]], limit: int) -> bytes:
    """The opening ``limit`` bytes of ``raw`` with every match replaced. A match that goes over
    the cut is replaced as a whole."""
    seen = raw[: limit + KEY_ROOM]
    spans = sorted(m.span() for pattern in patterns for m in pattern.finditer(seen))
    parts, at = [], 0
    for start, end in spans:
        if start >= limit:
            break
        if start >= at:
            parts += [seen[at:start], REMOVED]
        at = max(at, end)
    return b"".join([*parts, seen[at:limit]])
