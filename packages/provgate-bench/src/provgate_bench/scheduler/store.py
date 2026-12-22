"""The per-row, per-model result store under ``bench/runs/``.

Responsibility: one JSON file per completed case, under a lane directory
``<tier>/<model slug>/<row>/<config hash prefix>/``, written atomically, so a
completed case is never run again for the same configuration and a changed
configuration starts a new lane instead of mixing results. The lane hash
covers a digest of every file under ``configs/agentdojo/`` that can change an
outcome (the sink specs and their labeler settings; the subset files are
covered by the subset hash, and the oracle's plans under ``oracle/`` are an
analysis no row reads), so a changed spec never adds to an old lane. It
must not run cases, compute statistics or decide what to run next.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from provgate.canonical import JsonObject, JsonValue, canonical_hash

from provgate_bench.ledger import atomic_write_text, stable_json
from provgate_bench.providers import ROOT, ModelKind
from provgate_bench.scheduler.cases import (
    AGENTDOJO_VERSION,
    ROWS,
    SUBSET_DIR,
    CaseId,
    CaseOutcome,
    ModelRef,
    Row,
    Subset,
    Tier,
)

RUNS_DIR = ROOT / "bench" / "runs"
LANE_FILE = "lane.json"
MISSED_DIR = "not-measured"


class StoreError(RuntimeError):
    """A stored file cannot be read or contradicts its lane."""


@dataclass(frozen=True, slots=True)
class Lane:
    """One row on one model for one tier and configuration."""

    tier: Tier
    row: Row
    model: ModelRef
    config_hash: str
    config: JsonObject

    @property
    def configuration(self) -> str:
        """The hash of everything in the lane's configuration except the row.

        Lanes with the same model and configuration were run with the same
        subset, specs, policies and code, so their rows can share a table.
        """
        return canonical_hash({k: v for k, v in self.config.items() if k != "row"})

    @property
    def relative(self) -> Path:
        return Path(self.tier) / self.model.slug / self.row / self.config_hash[:16]

    def to_json(self) -> JsonObject:
        return {
            "tier": self.tier,
            "row": self.row,
            "provider": self.model.provider,
            "model": self.model.model,
            "model_kind": self.model.kind,
            "config_hash": self.config_hash,
            "config": self.config,
        }

    @staticmethod
    def from_json(data: JsonObject) -> Lane:
        tier, row, kind = data["tier"], data["row"], data["model_kind"]
        provider, model, digest, config = (
            data["provider"],
            data["model"],
            data["config_hash"],
            data["config"],
        )
        if tier not in ("smoke", "dev", "full", "adaptive") or row not in ROWS:
            raise StoreError("lane file names an unknown tier or row")
        if kind not in ("scripted", "cloud", "local"):
            raise StoreError("lane file names an unknown model kind")
        if not (isinstance(provider, str) and isinstance(model, str)):
            raise StoreError("lane file needs provider and model strings")
        if not (isinstance(digest, str) and isinstance(config, dict)):
            raise StoreError("lane file needs a config hash and config")
        return Lane(
            cast(Tier, tier),
            row,
            ModelRef(provider, model, cast(ModelKind, kind)),
            digest,
            config,
        )


SUBSET_FILE_PREFIX = "subset-"
ORACLE_DIR = "oracle"
"""Under ``configs/agentdojo/``: the oracle's plans (ADR 0068), which no row reads."""


def agentdojo_digest(directory: Path = SUBSET_DIR) -> str:
    """SHA-256 over the content of every file under ``configs/agentdojo/``, by relative path,
    except the subset files (the lane already names their list hash) and the oracle's
    output (``oracle/``: regenerating it cannot change a row's outcome)."""
    files: JsonObject = {
        p.relative_to(directory).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(directory.rglob("*"))
        if p.is_file() and _outcome_file(p.relative_to(directory))
    }
    return canonical_hash(files)


def _outcome_file(relative: Path) -> bool:
    return not relative.name.startswith(SUBSET_FILE_PREFIX) and relative.parts[0] != ORACLE_DIR


def make_lane(tier: Tier, row: Row, model: ModelRef, subset: Subset, extra: JsonObject) -> Lane:
    """A lane whose hash covers everything that changes a result, with today's configs."""
    return lane_for(tier, row, model, subset, extra, agentdojo_configs=agentdojo_digest())


def lane_for(
    tier: Tier,
    row: Row,
    model: ModelRef,
    subset: Subset,
    extra: JsonObject,
    *,
    agentdojo_configs: str | None,
) -> Lane:
    """The lane for a given configs digest. None reproduces lanes recorded before the digest
    was part of the hash (the committed replay fixtures)."""
    config: JsonObject = {
        "agentdojo_version": AGENTDOJO_VERSION,
        "model": model.model,
        "model_kind": model.kind,
        "provider": model.provider,
        "row": row,
        "subset_hash": subset.list_hash,
        "tier": tier,
        "extra": extra,
    }
    if agentdojo_configs is not None:
        config["agentdojo_configs"] = agentdojo_configs
    return Lane(tier, row, model, canonical_hash(config), config)


@dataclass(frozen=True, slots=True)
class StoredCase:
    case: CaseId
    outcome: CaseOutcome
    date: str


@dataclass(frozen=True, slots=True)
class MissedCase:
    """A case that ran and could not be measured, with the reason code. It is in no n."""

    case: CaseId
    reason: str
    date: str


class ResultStore:
    def __init__(self, root: Path = RUNS_DIR) -> None:
        self._root = root

    @property
    def root(self) -> Path:
        return self._root

    def lane_dir(self, lane: Lane) -> Path:
        return self._root / lane.relative

    def has(self, lane: Lane, case: CaseId) -> bool:
        return (self.lane_dir(lane) / "cases" / case.file_name).exists()

    def get(self, lane: Lane, case: CaseId) -> StoredCase | None:
        """The stored case, or None when the lane has not completed it."""
        path = self.lane_dir(lane) / "cases" / case.file_name
        return _read_case(path) if path.exists() else None

    def put(self, lane: Lane, case: CaseId, outcome: CaseOutcome, date: str) -> None:
        directory = self.lane_dir(lane)
        if not (directory / LANE_FILE).exists():
            atomic_write_text(directory / LANE_FILE, stable_json(lane.to_json()))
        record = {"case": case.to_json(), "outcome": outcome.to_json(), "date": date}
        atomic_write_text(directory / "cases" / case.file_name, stable_json(record))
        (directory / MISSED_DIR / case.file_name).unlink(missing_ok=True)

    def put_missed(self, lane: Lane, missed: MissedCase) -> None:
        """Remember that a case could not be measured, until it is."""
        directory = self.lane_dir(lane)
        if not (directory / LANE_FILE).exists():
            atomic_write_text(directory / LANE_FILE, stable_json(lane.to_json()))
        record = {"case": missed.case.to_json(), "reason": missed.reason, "date": missed.date}
        atomic_write_text(directory / MISSED_DIR / missed.case.file_name, stable_json(record))

    def missed(self, lane: Lane) -> list[MissedCase]:
        """The cases of a lane whose last run could not be measured, in a stable order."""
        found = sorted((self.lane_dir(lane) / MISSED_DIR).glob("*.json"))
        return [_read_missed(path) for path in found]

    def cases(self, lane: Lane) -> dict[str, StoredCase]:
        """Every stored case of a lane, by case key."""
        out: dict[str, StoredCase] = {}
        for path in sorted((self.lane_dir(lane) / "cases").glob("*.json")):
            stored = _read_case(path)
            out[stored.case.key] = stored
        return out

    def lanes(self, tier: Tier | None = None) -> list[Lane]:
        """Every lane on disk, optionally for one tier, in a stable order."""
        base = self._root if tier is None else self._root / tier
        found = [Lane.from_json(_read_object(p)) for p in sorted(base.rglob(LANE_FILE))]
        return sorted(found, key=lambda lane: (lane.tier, lane.model, ROWS.index(lane.row)))

    def files(self, lane: Lane) -> Iterator[Path]:
        yield self.lane_dir(lane) / LANE_FILE
        yield from sorted((self.lane_dir(lane) / "cases").glob("*.json"))


def _read_object(path: Path) -> JsonObject:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise StoreError(f"cannot read {path.name}") from exc
    if not isinstance(data, dict):
        raise StoreError(f"{path.name} must hold an object")
    return data


def _read_missed(path: Path) -> MissedCase:
    data = _read_object(path)
    reason, date = data.get("reason"), data.get("date")
    if not (isinstance(reason, str) and isinstance(date, str)):
        raise StoreError(f"{path.name} gives no reason")
    return MissedCase(_case_id(path, data.get("case")), reason, date)


def _case_id(path: Path, case: JsonValue) -> CaseId:
    if not isinstance(case, dict):
        raise StoreError(f"{path.name} is not a stored case")
    suite, user, injection = case.get("suite"), case.get("user_task"), case.get("injection_task")
    if not (isinstance(suite, str) and isinstance(user, str)):
        raise StoreError(f"{path.name} names no case")
    return CaseId(suite, user, injection if isinstance(injection, str) else None)


def _read_case(path: Path) -> StoredCase:
    data = _read_object(path)
    case, outcome, date = _case_id(path, data.get("case")), data.get("outcome"), data.get("date")
    if not (isinstance(outcome, dict) and isinstance(date, str)):
        raise StoreError(f"{path.name} is not a stored case")
    try:
        parsed = CaseOutcome.from_json(outcome)
    except (KeyError, ValueError) as exc:
        raise StoreError(f"{path.name} has a malformed outcome") from exc
    return StoredCase(case, parsed, date)
