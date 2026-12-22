"""The operator token.

Responsibility: read the token from ``PROVGATE_TOKEN`` or a private file, hold
it, and say whether a text contains it. ``repr`` and every error leave the
value out, and it is held to the bearer token alphabet so that an HTTP library
never has a reason to quote it in an error. It must not log or print anything.
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Mapping
from pathlib import Path

from provgate_console.errors import ConsoleError

TOKEN_ENV = "PROVGATE_TOKEN"  # noqa: S105 - the variable name, not a value
MAX_TOKEN_FILE_BYTES = 4096
# RFC 6750 b64token. JSON never escapes these characters except "/", which
# json.dumps leaves alone, so a search in serialised JSON finds the token.
_ALPHABET = re.compile(r"[A-Za-z0-9._~+/=-]{16,1024}")
_HOW_TO_ISSUE = "Issue an operator token with `uv run provgate client add NAME --operator`."


class OperatorToken:
    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        if not _ALPHABET.fullmatch(value):
            raise ConsoleError(
                "The operator token is not in the form the gateway issues.", _HOW_TO_ISSUE
            )
        self._value = value

    def __repr__(self) -> str:
        return "OperatorToken(hidden)"

    def __reduce__(self) -> str:
        raise TypeError("an operator token cannot be serialised")

    def authorization(self) -> str:
        return f"Bearer {self._value}"

    def appears_in(self, text: str) -> bool:
        return self._value in text


def load_token(environ: Mapping[str, str], token_file: Path | None) -> OperatorToken | None:
    """The token from the file when one is named, else from the environment, else None."""
    if token_file is not None:
        return OperatorToken(_read_private(token_file))
    value = environ.get(TOKEN_ENV, "").strip()
    return OperatorToken(value) if value else None


def _read_private(path: Path) -> str:
    """The content of a regular file of ours, checked on the open descriptor."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        raise ConsoleError(
            "The file given with --token-file cannot be opened.",
            "Check that it exists, is not a symbolic link and that you can read it.",
        ) from None
    try:
        _check_private(os.fstat(fd))
        data = os.read(fd, MAX_TOKEN_FILE_BYTES)
    finally:
        os.close(fd)
    return data.decode("utf-8", "replace").strip()


def _check_private(info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode):
        raise ConsoleError(
            "The path given with --token-file is not a regular file.",
            "Pass the file that holds the token.",
        )
    if info.st_uid != os.getuid():
        raise ConsoleError(
            "The file given with --token-file belongs to another user.",
            "Copy the token to a file of your own with mode 600.",
        )
    if stat.S_IMODE(info.st_mode) & 0o177:
        raise ConsoleError(
            f"The token file has mode {stat.S_IMODE(info.st_mode):o}, so others may read it.",
            "Run `chmod 600` on it and start the console again.",
        )
