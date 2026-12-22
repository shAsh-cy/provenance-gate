"""Text from a server or a model, made safe to print in a terminal line.

Responsibility: escape every character that is not printable, line breaks
included, so such text can neither control the terminal nor look like a line
of its own, and cut it when asked, saying so. This module must not decide what
is shown and must not redact.
"""

from __future__ import annotations


def one_line(text: str, limit: int | None = None) -> str:
    """``text`` on one line; beyond ``limit`` characters it is cut and marked as cut."""
    shown = text if limit is None else text[:limit]
    line = "".join(c if c.isprintable() else repr(c)[1:-1] for c in shown)
    return line if len(shown) == len(text) else f"{line}... [cut: {len(text)} characters]"
