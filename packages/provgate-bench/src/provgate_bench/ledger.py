"""Persistent spend ledger per provider project, model and quota day, with atomic JSON writes.

Responsibility: remember how many requests and tokens were sent to each
provider and model on each quota day (the provider's reset rule decides the
day), the requests of the last minute, and which provider and model pairs are
marked exhausted for a day. Spend is counted per provider and project name
(``project`` in ``configs/providers.toml``), never per API key, so rotating a
key does not reset a count. Every change is written to disk atomically before
the call returns, so a killed process loses nothing it has recorded. Processes
may share the file: a change reads it again and writes it under a file lock,
which the kernel releases when a process dies, and every question reads the
file as it is now. A change waits for the lock for a limited time. A request
that was already sent when the lock could not be had is written to a file of
its own next to the ledger ("late"), which every reader counts and the next
change takes in, so its count is not lost. It must not decide whether a
request may be sent (that is ``quota``) and must not read
the clock other than through the injected Clock.
"""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from provgate.ports import Clock
from provgate_agent.ports import Usage
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from provgate_bench.providers import ROOT, Catalog, quota_day

LEDGER_PATH = ROOT / "bench" / "state" / "ledger.json"
LEDGER_SCHEMA = "provgate.ledger/1"
WINDOW_SECONDS = 60.0
LOCK_SECONDS = 30.0
"""How long a change waits for another process. A change takes milliseconds, so a longer
wait means the holder is suspended or stuck."""
LOCK_POLL_SECONDS = 0.05


class LedgerError(RuntimeError):
    """The ledger cannot be read, written or locked. An unreadable file is never replaced.

    Not an OSError: a run must stop on it, not retry the case and send more requests."""


def atomic_write_text(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` through a synced temporary file and a rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        Path(tmp).replace(path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def stable_json(value: object) -> str:
    """Sorted keys, two-space indent, trailing newline: the format of every committed file."""
    return json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


class DaySpend(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def plus(self, usage: Usage) -> DaySpend:
        return DaySpend(
            requests=self.requests + 1,
            input_tokens=self.input_tokens + usage.input_tokens,
            output_tokens=self.output_tokens + usage.output_tokens,
        )

    def merged(self, other: DaySpend) -> DaySpend:
        return DaySpend(
            requests=self.requests + other.requests,
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
        )


class _LedgerFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_: str = Field(default=LEDGER_SCHEMA, alias="schema")
    spend: dict[str, dict[str, dict[str, DaySpend]]] = Field(default_factory=dict)
    """account -> model -> quota day -> spend. See ``Ledger._account``."""
    recent: dict[str, dict[str, list[tuple[float, int]]]] = Field(default_factory=dict)
    """account -> model -> (epoch seconds, tokens) of requests in the last minute."""
    exhausted: dict[str, dict[str, str]] = Field(default_factory=dict)
    """account -> model -> quota day on which it was marked exhausted."""
    taken_in: list[str] = Field(default_factory=list)
    """Late files already counted here that may still be on disk, by name."""


class _Late(BaseModel):
    """One request counted outside the ledger file because the lock could not be had."""

    model_config = ConfigDict(extra="forbid")

    account: str
    model: str
    day: str
    time: float
    input_tokens: int
    output_tokens: int

    def count_in(self, data: _LedgerFile) -> None:
        usage = Usage(self.input_tokens, self.output_tokens)
        days = data.spend.setdefault(self.account, {}).setdefault(self.model, {})
        days[self.day] = days.get(self.day, DaySpend()).plus(usage)
        recent = data.recent.setdefault(self.account, {}).setdefault(self.model, [])
        recent.append((self.time, usage.input_tokens + usage.output_tokens))


@dataclass(frozen=True, slots=True)
class Window:
    """Requests and tokens of the last minute, and when the oldest of them leaves it."""

    requests: int
    tokens: int
    oldest: float | None


class Ledger:
    """The spend ledger. Instances in several processes may use the same file."""

    def __init__(
        self, path: Path, catalog: Catalog, clock: Clock, lock_seconds: float = LOCK_SECONDS
    ) -> None:
        self._path = path
        self._catalog = catalog
        self._clock = clock
        self._lock_seconds = lock_seconds
        self._read()

    def _read(self) -> _LedgerFile:
        """The present content. Needs no lock: the file is replaced whole.

        Late requests are read ahead of the ledger: one that another process takes in
        meanwhile is then seen twice for a moment, never missed."""
        return self._merge(self._late())

    def _merge(self, late: list[tuple[Path, _Late]]) -> _LedgerFile:
        """The ledger with these late requests counted, each once: the ledger names the ones
        it has taken in, so a file that could not be removed is not counted again."""
        data = self._load()
        for path, entry in late:
            if path.name not in data.taken_in:
                entry.count_in(data)
        data.taken_in = [path.name for path, _ in late]
        self._carry_unnamed(data)
        return data

    @contextmanager
    def locked(self) -> Iterator[_LedgerFile]:
        """Read, let the caller change and write the ledger while no other process can.

        The lock is on a file of its own, because the ledger file is replaced. Raises
        LedgerError when the ledger cannot be written, or not within the time limit."""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.with_name(self._path.name + ".lock").open("a") as handle:
                self._lock(handle.fileno())
                late = self._late()
                data = self._merge(late)
                yield data
                self._save(data)
                for path, _ in late:  # already counted; one that stays is only a leftover
                    with suppress(OSError):
                        path.unlink(missing_ok=True)
        except OSError as exc:
            raise LedgerError(
                f"The request ledger {self._path} cannot be written: {exc.strerror or exc}."
            ) from exc

    def _lock(self, fd: int) -> None:
        deadline = time.monotonic() + self._lock_seconds
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise LedgerError(
                        f"Another process has held the request ledger {self._path} for more "
                        f"than {self._lock_seconds:g} seconds; let it finish or stop it, then "
                        "run again."
                    ) from None
                time.sleep(LOCK_POLL_SECONDS)
            else:
                return

    def check_writable(self) -> None:
        """Do what counting a request does, without a request; raises LedgerError."""
        with self.locked():
            pass

    def _late(self) -> list[tuple[Path, _Late]]:
        found = []
        for path in sorted(self._path.parent.glob(f"{self._path.name}.late-*.json")):
            try:
                found.append((path, _Late.model_validate_json(path.read_text(encoding="utf-8"))))
            except FileNotFoundError:  # another process has just taken it in
                continue
            except (OSError, ValidationError) as exc:
                raise LedgerError(f"cannot read ledger {path.name}") from exc
        return found

    def _load(self) -> _LedgerFile:
        try:
            return _LedgerFile.model_validate_json(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return _LedgerFile()
        except (OSError, ValidationError) as exc:
            raise LedgerError(f"cannot read ledger {self._path.name}") from exc

    def _carry_unnamed(self, data: _LedgerFile) -> None:
        """Move today's entries of a provider's unnamed account to its named project.

        They were spent under the same limit, so naming the project must not free them.
        Moved, not copied, so they are counted once; earlier days stay where they are. The
        file changes with the next write."""
        for provider in (p.name for p in self._catalog.providers if p.project):
            account, today = self._account(provider), self.day(provider)
            for model, days in data.spend.get(provider, {}).items():
                if today in days:
                    named = data.spend.setdefault(account, {}).setdefault(model, {})
                    named[today] = days.pop(today).merged(named.get(today, DaySpend()))
            for model, events in data.recent.pop(provider, {}).items():
                recent = data.recent.setdefault(account, {})
                recent[model] = sorted(recent.get(model, []) + events)
            for model, marked in data.exhausted.pop(provider, {}).items():
                if marked == today:
                    data.exhausted.setdefault(account, {})[model] = marked

    def _account(self, provider: str) -> str:
        """``provider/project``, or the provider's name alone when no project is configured."""
        project = self._catalog.project(provider)
        return f"{provider}/{project}" if project else provider

    def day(self, provider: str) -> str:
        return quota_day(self._clock.now(), self._catalog.zone(provider))

    def today(self, provider: str, model: str) -> DaySpend:
        days = self._read().spend.get(self._account(provider), {}).get(model, {})
        return days.get(self.day(provider), DaySpend())

    def window(self, provider: str, model: str) -> Window:
        events = self._recent(self._read(), provider, model)
        if not events:
            return Window(0, 0, None)
        return Window(len(events), sum(t for _, t in events), min(ts for ts, _ in events))

    def _recent(self, data: _LedgerFile, provider: str, model: str) -> list[tuple[float, int]]:
        cutoff = self._clock.now() - WINDOW_SECONDS
        events = data.recent.get(self._account(provider), {}).get(model, [])
        return [(ts, tokens) for ts, tokens in events if ts > cutoff]

    def add(self, provider: str, model: str, usage: Usage) -> None:
        """Count one request that was sent. When it raises LedgerError because the lock could
        not be had, the request is still counted, in a late file."""
        late = _Late(
            account=self._account(provider),
            model=model,
            day=self.day(provider),
            time=self._clock.now(),
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
        )
        try:
            with self.locked() as data:
                late.count_in(data)
                data.recent[late.account][model] = self._recent(data, provider, model)
        except LedgerError:
            self._set_aside(late)
            raise

    def _set_aside(self, late: _Late) -> None:
        path = self._path.with_name(f"{self._path.name}.late-{uuid4().hex}.json")
        try:
            atomic_write_text(path, stable_json(late.model_dump(mode="json")))
        except OSError as exc:
            raise LedgerError(
                f"The request ledger {self._path} cannot be written: {exc.strerror or exc}. One "
                f"request to {late.account} {late.model} on {late.day} is not counted."
            ) from exc

    def mark_exhausted(self, provider: str, model: str) -> None:
        with self.locked() as data:
            marks = data.exhausted.setdefault(self._account(provider), {})
            marks[model] = self.day(provider)

    def is_exhausted(self, provider: str, model: str) -> bool:
        marked = self._read().exhausted.get(self._account(provider), {}).get(model)
        return marked == self.day(provider)

    def spent(self) -> list[tuple[str, str]]:
        """Every account and model pair the ledger has seen, sorted."""
        data = self._read()
        pairs = {(a, m) for a, models in data.spend.items() for m in models}
        pairs |= {(a, m) for a, models in data.exhausted.items() for m in models}
        return sorted(pairs)

    def _save(self, data: _LedgerFile) -> None:
        payload = data.model_dump(mode="json", by_alias=True)
        if not data.taken_in:
            del payload["taken_in"]
        atomic_write_text(self._path, stable_json(payload))
