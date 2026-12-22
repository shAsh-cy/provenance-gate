"""Mode B context labels on disk, so that a restart does not clear them (ADR 0079).

Responsibility: one JSON file that maps each context id to its label, written
atomically and fsynced before ``save`` returns. The gateway saves a label that
rises before it returns the result that raised it, so after a crash at any
point every result a client has seen is covered. When the file is missing
although the gateway ran before, or cannot be read, nobody knows which contexts
had a label: every context that exists then (``known``) gets TOP, as does a
context whose own entry is malformed, and every context after a gateway in mode
A, which records nothing, used the directory. Such an entry is null in the file
until its context receives something above BOTTOM, so that ``load`` can still
tell it after another restart. A context id never seen stays BOTTOM.

Several processes may share the file, as two stdio sessions of one user do.
Every change is made under a lock, on what the file says then, and joins into
the entry of its own context. A session owns its context through
``SessionLocks``; one whose owner is gone was left behind. Nobody knows which
client comes back for it, so every session that starts gets the labels of all
that were left behind, until one that got them is removed: it called a tool and
ended cleanly, or the operator reset it.

Bound: the file has one entry per context that ever held a label. Contexts are
named by the clients the operator issued, plus the live stdio sessions and
those left behind, of which a session that starts makes one entry; ``context
reset`` removes an entry. Memory holds only what the stdio session of this
process inherited. ``ContextStore`` bounds the size of a label. It must not
decide when a context is cleared.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Mapping
from contextlib import AbstractContextManager, nullcontext
from functools import reduce
from typing import Protocol

from mcp_relay.types import JsonObject, JsonValue

from provgate.canonical import canonical_json
from provgate.gateway.labeljson import label_json, parse_label
from provgate.labels import BOTTOM, TOP, Label
from provgate.ports import Store

logger = logging.getLogger(__name__)

KEY = "labels.json"
_VERSION = 1
_UNTRACKED = "untracked"

type Lock = Callable[[], AbstractContextManager[object]]
"""Excludes every other thread and process that uses the same file."""


class LabelLedger(Protocol):
    """Where context labels outlive the process."""

    def load(self) -> dict[str, Label | None]:
        """Every saved label except those of other live sessions; None for a context
        there is no usable record of."""
        ...

    def save(self, context_id: str, label: Label) -> None:
        """Make ``label``, joined with the saved one, durable before returning. Raises
        when that fails."""
        ...

    def remove(self, context_id: str) -> bool:
        """Forget one context, with what it got from ``claim``, unless it is that of
        another live session. True when there was an entry. A session of this process
        goes on, and what it reads from now on is its own until ``leave``."""
        ...

    def leave(self, context_id: str) -> None:
        """End this session: forget its context, but not what it got from ``claim``."""
        ...

    def claim(self, prefix: str, new_id: str) -> dict[str, Label | None]:
        """Make ``new_id`` the context of this session. When contexts under ``prefix``
        were left behind, it starts with the labels of all of them, already saved and
        returned under ``new_id``; they stay for the next session to claim."""
        ...


class SessionLocks(Protocol):
    """Tells contexts of live sessions from those left behind."""

    def take(self, context_id: str) -> bool:
        """Own ``context_id`` until the process ends or drops it. False when another
        process owns it."""
        ...

    def held(self, context_id: str) -> bool:
        """Whether another process owns it."""
        ...

    def drop(self, context_id: str) -> None: ...


class NoLedger:
    """Labels live as long as the process: in-memory gateways and tests."""

    __slots__ = ()

    def load(self) -> dict[str, Label | None]:
        return {}

    def save(self, context_id: str, label: Label) -> None:
        return None

    def remove(self, context_id: str) -> bool:
        return False

    def leave(self, context_id: str) -> None:
        return None

    def claim(self, prefix: str, new_id: str) -> dict[str, Label | None]:
        return {}


class NoSessions:
    """One process uses the store, so every saved session was left behind."""

    __slots__ = ()

    def take(self, context_id: str) -> bool:
        return True

    def held(self, context_id: str) -> bool:
        return False

    def drop(self, context_id: str) -> None:
        return None


class FileLedger:
    __slots__ = ("_inherited", "_known", "_lock", "_own", "_sessions", "_store")

    def __init__(
        self,
        store: Store,
        known: Callable[[], Iterable[str]],
        *,
        used_before: bool,
        lock: Lock = nullcontext,
        sessions: SessionLocks | None = None,
    ) -> None:
        """``known`` lists the contexts that can exist now; ``used_before`` says
        whether this state directory has served a gateway already."""
        self._store = store
        self._known = known
        self._lock = lock
        self._sessions: SessionLocks = NoSessions() if sessions is None else sessions
        self._inherited: dict[str, str] = {}
        self._own: set[str] = set()
        """Sessions of this process that have not ended; the gateway has one."""
        with lock():
            # Written back at once: a file that was lost costs its contexts, not those
            # of clients issued after this start.
            self._write(self._read() if used_before or store.get(KEY) is not None else {})

    def load(self) -> dict[str, Label | None]:
        with self._lock():
            return {c: label for c, label in self._read().items() if not self._sessions.held(c)}

    def save(self, context_id: str, label: Label) -> None:
        with self._lock():
            labels = self._read()
            old = labels.get(context_id, BOTTOM)
            self._write({**labels, context_id: (TOP if old is None else old).join(label)})

    def remove(self, context_id: str) -> bool:
        with self._lock():
            if self._sessions.held(context_id):
                return False
            labels = self._read()
            gone = {context_id, self._inherited.get(context_id, context_id)} & labels.keys()
            if gone:
                self._write({c: label for c, label in labels.items() if c not in gone})
            self._inherited.pop(context_id, None)
            for name in {context_id, *gone} - self._own:
                self._sessions.drop(name)
            return bool(gone)

    def leave(self, context_id: str) -> None:
        with self._lock():
            labels = self._read()
            offer = self._inherited.pop(context_id, None)
            if context_id in labels and offer != context_id:
                del labels[context_id]
                self._write(labels)
            self._own.discard(context_id)
            self._sessions.drop(context_id)

    def claim(self, prefix: str, new_id: str) -> dict[str, Label | None]:
        with self._lock():
            self._sessions.take(new_id)
            self._own.add(new_id)
            labels = self._read()
            left = {
                context_id: label
                for context_id, label in labels.items()
                if context_id.startswith(prefix) and not self._sessions.held(context_id)
            }
            if not left:
                return {}
            own = _joined(left.values())
            offer = next(iter(left))
            if len(left) > 1:
                # A new name: a live session that inherited one of them clears that
                # one when it ends, and must not clear the others with it.
                offer = new_id + "-left"
                labels = {c: label for c, label in labels.items() if c not in left}
            self._write({**labels, offer: own, new_id: own})
            for context_id in left.keys() - {offer}:
                self._sessions.drop(context_id)
            self._inherited[new_id] = offer
            return {new_id: own}

    def _read(self) -> dict[str, Label | None]:
        data = self._store.get(KEY)
        if data is None:
            return self._all_known((), "is missing")
        try:
            body = json.loads(data)
            contexts = _contexts(body)
        except (ValueError, RecursionError):
            return self._all_known((), "is unreadable")
        if body.get(_UNTRACKED):
            return self._all_known(contexts, "does not cover what clients read in mode A")
        return {context_id: _label(value) for context_id, value in contexts.items()}

    def _write(self, labels: Mapping[str, Label | None]) -> None:
        contexts: JsonObject = {
            c: None if label is None else label_json(label) for c, label in labels.items()
        }
        body: JsonObject = {"version": _VERSION, "contexts": contexts}
        self._store.put(KEY, canonical_json(body).encode())

    def _all_known(self, named: Iterable[str], problem: str) -> dict[str, Label | None]:
        logger.warning(
            "the file of context labels (contexts/%s) %s: every existing client context "
            "is treated as untrusted and secret until it is reset; a refused call names the "
            "command",
            KEY,
            problem,
        )
        return dict.fromkeys([*named, *self._known()])


def _joined(labels: Iterable[Label | None]) -> Label | None:
    """None when nothing is known about any of them."""
    found = list(labels)
    if all(label is None for label in found):
        return None
    return reduce(Label.join, (TOP if label is None else label for label in found))


def mark_untracked(store: Store, lock: Lock) -> None:
    """Say in the file that a mode A gateway ran, which records no context labels: the
    next mode B gateway knows of no context what it has read."""
    with lock():
        data = store.get(KEY)
        if data is None:  # reads as missing, which says the same
            return
        try:
            contexts = _contexts(json.loads(data))
        except (ValueError, RecursionError):
            return
        body: JsonObject = {"version": _VERSION, "contexts": contexts, _UNTRACKED: True}
        store.put(KEY, canonical_json(body).encode())


def _contexts(body: JsonValue) -> JsonObject:
    contexts = body.get("contexts") if isinstance(body, dict) else None
    if not isinstance(body, dict) or body.get("version") != _VERSION:
        raise ValueError("unknown version")
    if not isinstance(contexts, dict):
        raise ValueError("no contexts")
    return contexts


def _label(value: JsonValue) -> Label | None:
    try:
        return parse_label(value)
    except ValueError:
        return None
