"""Bearer tokens for the HTTP endpoint (ADR 0007).

Responsibility: issue 256-bit random tokens (``secrets.token_bytes``) shown
once, store only HMAC-SHA-256 of each under a server key (a file of mode
600 in the state directory), and verify a presented token by comparing its
MAC with every stored MAC using ``hmac.compare_digest``. Each token has a
scope: ``mcp`` for MCP clients, ``operator`` for the event stream, approvals
and context resets, so an agent's token cannot approve its own calls.

Bound: one record per issued client, held in memory and reloaded from the
store on a miss at most once per ``reload_interval`` seconds (tokens issued
by ``provgate client add`` in another process become valid without a
restart). A match is confirmed against the stored record of that one client
(one small read per request), so ``provgate client remove`` in another
process revokes the token on the next request. It must never log, print or
return a token after ``add`` returns it, and never expose a stored MAC.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from provgate.ports import Clock, Store
from provgate.secrets.store import check_private_file
from provgate.storage import write_new

type TokenScope = Literal["mcp", "operator"]
TOKEN_PREFIX = "pgt_"  # noqa: S105 - a public prefix, not a secret
KEY_BYTES = 32
TOKEN_BYTES = 32
_PREFIX = "tokens/"
_CLIENT_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")


class TokenError(Exception):
    """A client id is invalid or already exists, or a key file is unsafe."""


@dataclass(frozen=True, slots=True)
class Client:
    """A verified caller. Holds no secret material."""

    client_id: str
    scope: TokenScope

    @property
    def context_id(self) -> str:
        """Mode B context of this client (ADR 0008)."""
        return f"client:{self.client_id}"


@dataclass(frozen=True, slots=True)
class _Record:
    client: Client
    mac: str
    created_at: float


def load_or_create_key(path: Path) -> bytes:
    """The server key; created with mode 600 when absent. Refuses an unsafe file.

    Processes that start together all get the key of the one that created it."""
    if not os.path.lexists(path):
        with contextlib.suppress(FileExistsError):  # another process was faster
            write_new(path, secrets.token_bytes(KEY_BYTES))
    check_private_file(path)
    key = path.read_bytes()
    if len(key) < KEY_BYTES:
        raise TokenError(
            f"{path} is too short to be a server key; put back a copy of it, or, if you have"
            " none, remove it and then give every client a new token"
        )
    return key


class TokenStore:
    __slots__ = ("_clock", "_key", "_last_reload", "_records", "_reload_interval", "_store")

    def __init__(
        self, store: Store, key: bytes, clock: Clock, reload_interval: float = 1.0
    ) -> None:
        self._store = store
        self._key = key
        self._clock = clock
        self._reload_interval = reload_interval
        self._records: list[_Record] = []
        self._last_reload = clock.monotonic()
        self._reload()

    def __repr__(self) -> str:
        return f"TokenStore({len(self._records)} clients)"

    def add(self, client_id: str, scope: TokenScope) -> str:
        """Issue a token for a new client and return it. It is never shown again."""
        if not _CLIENT_ID.match(client_id):
            raise TokenError("client id must match [a-z0-9][a-z0-9_-]{0,63}")
        raw = secrets.token_bytes(TOKEN_BYTES)
        token = TOKEN_PREFIX + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
        record = {
            "client_id": client_id,
            "scope": scope,
            "mac": self._mac(token),
            "created_at": self._clock.now(),
        }
        if not self._store.create(_PREFIX + client_id, json.dumps(record, sort_keys=True).encode()):
            raise TokenError(f"client {client_id} already exists")
        self._reload()
        return token

    def remove(self, client_id: str) -> bool:
        existed = self._store.get(_PREFIX + client_id) is not None
        self._store.delete(_PREFIX + client_id)
        self._reload()
        return existed

    def clients(self) -> list[Client]:
        return sorted((r.client for r in self._records), key=lambda c: c.client_id)

    def verify(self, token: str) -> Client | None:
        """The client holding ``token``, or None. Constant time per stored record."""
        mac = self._mac(token)
        found = self._match(mac)
        if found is None and self._clock.monotonic() - self._last_reload >= self._reload_interval:
            self._reload()
            found = self._match(mac)
        return None if found is None else self._confirm(found)

    def _match(self, mac: str) -> _Record | None:
        found: _Record | None = None
        for record in self._records:
            if hmac.compare_digest(record.mac, mac):
                found = record
        return found

    def _confirm(self, record: _Record) -> Client | None:
        """Re-read the matched record so a token removed or reissued by another
        process stops verifying on the next request, not after a restart. Both
        MACs compared here are stored values; the presented token was already
        compared in constant time."""
        data = self._store.get(_PREFIX + record.client.client_id)
        if data is None or _parse(data).mac != record.mac:
            self._reload()
            return None
        return record.client

    def _mac(self, token: str) -> str:
        return hmac.new(self._key, token.encode("utf-8"), hashlib.sha256).hexdigest()

    def _reload(self) -> None:
        self._last_reload = self._clock.monotonic()
        records = []
        for key in self._store.keys(_PREFIX):
            data = self._store.get(key)
            if data is not None:
                records.append(_parse(data))
        self._records = records


def _parse(data: bytes) -> _Record:
    raw = json.loads(data)
    scope = raw["scope"]
    if scope not in ("mcp", "operator"):
        raise TokenError("bad token record scope")
    return _Record(Client(str(raw["client_id"]), scope), str(raw["mac"]), float(raw["created_at"]))
