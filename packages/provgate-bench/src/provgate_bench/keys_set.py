"""``make keys-set PROVIDER=name``: store one provider's API key from a hidden prompt.

Responsibility: ask for the key without echoing it and write it to the env
file named by PROVGATE_ENV_FILE (``~/.config/provgate/env`` when unset),
replacing that provider's line, leaving every other line as it is, atomically
and with mode 600. It prints only ``saved``, or one sentence saying why nothing
was written. It must never print, log or return a key, take one as an argument,
or repeat what was typed in a message.
"""

from __future__ import annotations

import getpass
import sys
import warnings
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from provgate_bench.ledger import atomic_write_text
from provgate_bench.providers import (
    ASSIGNMENT,
    ENV_FILE_VAR,
    Catalog,
    command_line_env,
    load_catalog,
)

PROMPT = "Key (not shown): "


class KeysSetError(ValueError):
    """Nothing was written. The message is one sentence and never holds the input."""


def key_variable(catalog: Catalog, provider: str) -> str:
    """The env variable that holds the provider's key."""
    with_key = {p.name: p.key_env for p in catalog.providers if p.needs_key()}
    if provider not in with_key:
        raise KeysSetError(f"PROVIDER must be one of: {', '.join(sorted(with_key))}.")
    return with_key[provider]


def ask(read_secret: Callable[[str], str]) -> str:
    """The key from a hidden prompt; refused when the terminal cannot hide it."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            typed = read_secret(PROMPT)
    except (getpass.GetPassWarning, EOFError, KeyboardInterrupt):
        raise KeysSetError("No key was read; run this in a terminal and type the key.") from None
    return checked_key(typed)


def checked_key(typed: str) -> str:
    if not typed.strip():
        raise KeysSetError("The key is empty.")
    if "\n" in typed or "\r" in typed:
        raise KeysSetError("The key must be a single line.")
    key = typed.strip()
    if not (key.isascii() and key.isprintable()) or any(c in " \"'" for c in key):
        raise KeysSetError("The key must be plain characters without spaces or quotes.")
    return key


def replaced(text: str, name: str, key: str) -> str:
    """``text`` with ``name`` assigned once: in place of its earliest line, else at the end."""
    lines: list[str] = []
    done = False
    for line in text.splitlines(keepends=True):
        found = ASSIGNMENT.match(line)
        if found is None or found["name"] != name:
            lines.append(line)
        elif not done:
            ending = "\r\n" if line.endswith("\r\n") else "\n"
            lines.append(f"{found['prefix']}{name}={key}{ending}")
            done = True
    if not done:
        if lines and not lines[-1].endswith(("\n", "\r")):
            lines[-1] += "\n"
        lines.append(f"{name}={key}\n")
    return "".join(lines)


def store(path: Path, name: str, key: str) -> None:
    """Rewrite the env file. The temporary file is created with mode 600 and renamed."""
    try:
        target = path.expanduser().resolve()
        if target.is_symlink():  # resolve() stops at a link only when it never ends
            raise KeysSetError("The env file is a link that leads back to itself.")
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Bytes, not read_text: other lines keep their own line endings.
        text = target.read_bytes().decode("utf-8") if target.exists() else ""
        atomic_write_text(target, replaced(text, name, key))
    except (OSError, UnicodeError):
        raise KeysSetError("The env file could not be read or written.") from None


def main(
    argv: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
    read_secret: Callable[[str], str] = getpass.getpass,
) -> int:
    arguments = sys.argv[1:] if argv is None else list(argv)
    environ = command_line_env() if env is None else env
    try:
        name = key_variable(load_catalog(), arguments[0] if len(arguments) == 1 else "")
        location = environ.get(ENV_FILE_VAR)
        if not location:
            raise KeysSetError(f"{ENV_FILE_VAR} is not set.")
        store(Path(location), name, ask(read_secret))
    except KeysSetError as exc:
        print(exc, file=sys.stderr)
        return 1
    print("saved")
    return 0


if __name__ == "__main__":
    sys.exit(main())
