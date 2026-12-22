"""Doctor's look at the files the gateway keeps in ``state_dir``.

Responsibility: say, without writing anything, whether ``serve`` could open
the key, the client records, the pins and the audit log it would find there.
Missing files are fine: the gateway creates them. Findings name files and
exception classes, never what a file holds. It must not create, repair or
verify a file; the hash chain is ``provgate audit verify``'s work.
"""

from __future__ import annotations

import os
from pathlib import Path

from provgate.audit.anchor import anchor_key
from provgate.audit.writer import AuditCorruptError, check_recovery
from provgate.cli.doctor import DAMAGE, Finding, resolve
from provgate.clock import SystemClock
from provgate.config import GatewayConfig
from provgate.gateway.tokens import TokenError, TokenStore, load_or_create_key
from provgate.secrets.store import SecretError
from provgate.storage import FileStore

_USE = os.R_OK | os.W_OK | os.X_OK
_UNUSABLE = (OSError, TokenError, SecretError, AuditCorruptError, *DAMAGE)


def check_state(config: GatewayConfig, root: Path, verify: str) -> list[Finding]:
    """``verify`` is the command line that finds where an audit log is damaged."""
    state = resolve(config.state_dir, root)
    if not os.path.lexists(state):
        return _creatable(state)
    if not _usable(state):
        return [_no_directory(state)]
    findings = [
        _no_directory(state / name)
        for name in ("pins", "clients", "audit")
        if os.path.lexists(state / name) and not _usable(state / name)
    ]
    findings = findings or [*_clients(state), *_audit(state, verify)]
    return findings or [Finding("ok", "state files", "clients and audit log can be read")]


def _usable(path: Path) -> bool:
    return path.is_dir() and os.access(path, _USE)


def _no_directory(path: Path) -> Finding:
    return Finding("fail", "state files", f"{path} is not a directory this user can write to")


def _creatable(state: Path) -> list[Finding]:
    """Whether ``serve`` could make ``state`` below the nearest directory that exists."""
    above = next(p for p in state.absolute().parents if os.path.lexists(p))
    return [] if _usable(above) else [_no_directory(above)]


def _key(state: Path) -> bytes | None:
    """The server key if there is one: the loader creates a key only where none is."""
    path = state / "server.key"
    return load_or_create_key(path) if path.exists() else None


def _clients(state: Path) -> list[Finding]:
    try:
        key = _key(state)
        if (state / "clients").exists():
            TokenStore(FileStore(state / "clients"), key or b"", SystemClock())
    except _UNUSABLE as exc:
        text = f"server.key or a client record is unusable ({type(exc).__name__})"
        return [Finding("fail", "clients", text)]
    return []


def _audit(state: Path, verify: str) -> list[Finding]:
    try:
        key = _key(state)
    except _UNUSABLE:
        return []  # reported with the clients
    try:
        check_recovery(state / "audit", None if key is None else anchor_key(key))
    except _UNUSABLE as exc:
        text = f"unusable ({type(exc).__name__}); see `{verify}`"
        return [Finding("fail", "audit log", text)]
    return []
