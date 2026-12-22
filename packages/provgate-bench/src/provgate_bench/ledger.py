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
file as it is now. It must
not decide whether a request may be sent (that is ``quota``) and must not read
the clock other than through the injected Clock.
"""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from provgate.ports import Clock
from provgate_agent.ports import Usage
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from provgate_bench.providers import ROOT, Catalog, quota_day

LEDGER_PATH = ROOT / "bench" / "state" / "ledger.json"
LEDGER_SCHEMA = "provgate.ledger/1"
WINDOW_SECONDS = 60.0


class LedgerError(RuntimeError):
    """The ledger file exists but cannot be read; it is never silently replaced."""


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


@dataclass(frozen=True, slots=True)
class Window:
    """Requests and tokens of the last minute, and when the oldest of them leaves it."""

    requests: int
    tokens: int
    oldest: float | None


class Ledger:
    """The spend ledger. Instances in several processes may use the same file."""

    def __init__(self, path: Path, catalog: Catalog, clock: Clock) -> None:
        self._path = path
        self._catalog = catalog
        self._clock = clock
        self._refresh()

    def _refresh(self) -> None:
        """Take the file's present content. Needs no lock: the file is replaced whole."""
        self._data = self._load()
        self._carry_unnamed()

    @contextmanager
    def locked(self) -> Iterator[None]:
        """Read, let the caller change and write the ledger while no other process can.

        The lock is on a file of its own, because the ledger file is replaced."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.with_name(self._path.name + ".lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            self._refresh()
            yield
            self._save()

    def _load(self) -> _LedgerFile:
        if not self._path.exists():
            return _LedgerFile()
        try:
            return _LedgerFile.model_validate_json(self._path.read_text(encoding="utf-8"))
        except (OSError, ValidationError) as exc:
            raise LedgerError(f"cannot read ledger {self._path.name}") from exc

    def _carry_unnamed(self) -> None:
        """Move today's entries of a provider's unnamed account to its named project.

        They were spent under the same limit, so naming the project must not free them.
        Moved, not copied, so they are counted once; earlier days stay where they are. The
        file changes with the next write."""
        for provider in (p.name for p in self._catalog.providers if p.project):
            account, today = self._account(provider), self.day(provider)
            for model, days in self._data.spend.get(provider, {}).items():
                if today in days:
                    named = self._data.spend.setdefault(account, {}).setdefault(model, {})
                    named[today] = days.pop(today).merged(named.get(today, DaySpend()))
            for model, events in self._data.recent.pop(provider, {}).items():
                recent = self._data.recent.setdefault(account, {})
                recent[model] = sorted(recent.get(model, []) + events)
            for model, marked in self._data.exhausted.pop(provider, {}).items():
                if marked == today:
                    self._data.exhausted.setdefault(account, {})[model] = marked

    def _account(self, provider: str) -> str:
        """``provider/project``, or the provider's name alone when no project is configured."""
        project = self._catalog.project(provider)
        return f"{provider}/{project}" if project else provider

    def day(self, provider: str) -> str:
        return quota_day(self._clock.now(), self._catalog.zone(provider))

    def today(self, provider: str, model: str) -> DaySpend:
        self._refresh()
        days = self._data.spend.get(self._account(provider), {}).get(model, {})
        return days.get(self.day(provider), DaySpend())

    def window(self, provider: str, model: str) -> Window:
        self._refresh()
        events = self._recent(provider, model)
        if not events:
            return Window(0, 0, None)
        return Window(len(events), sum(t for _, t in events), min(ts for ts, _ in events))

    def _recent(self, provider: str, model: str) -> list[tuple[float, int]]:
        cutoff = self._clock.now() - WINDOW_SECONDS
        events = self._data.recent.get(self._account(provider), {}).get(model, [])
        return [(ts, tokens) for ts, tokens in events if ts > cutoff]

    def add(self, provider: str, model: str, usage: Usage) -> None:
        account, day = self._account(provider), self.day(provider)
        with self.locked():
            days = self._data.spend.setdefault(account, {}).setdefault(model, {})
            days[day] = days.get(day, DaySpend()).plus(usage)
            recent = self._recent(provider, model)
            recent.append((self._clock.now(), usage.input_tokens + usage.output_tokens))
            self._data.recent.setdefault(account, {})[model] = recent

    def mark_exhausted(self, provider: str, model: str) -> None:
        with self.locked():
            marks = self._data.exhausted.setdefault(self._account(provider), {})
            marks[model] = self.day(provider)

    def is_exhausted(self, provider: str, model: str) -> bool:
        self._refresh()
        marked = self._data.exhausted.get(self._account(provider), {}).get(model)
        return marked == self.day(provider)

    def spent(self) -> list[tuple[str, str]]:
        """Every account and model pair the ledger has seen, sorted."""
        self._refresh()
        pairs = {(a, m) for a, models in self._data.spend.items() for m in models}
        pairs |= {(a, m) for a, models in self._data.exhausted.items() for m in models}
        return sorted(pairs)

    def _save(self) -> None:
        payload = self._data.model_dump(mode="json", by_alias=True)
        atomic_write_text(self._path, stable_json(payload))
