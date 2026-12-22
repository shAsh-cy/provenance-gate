"""Keeping what a provider sent when it was no usable answer.

Responsibility: write the body of each error or unreadable answer to a file
under ``bench/state/`` (never committed), so that the formats a provider really
uses can be read later. The client has already removed the key it sent;
anything else with the shape of a key goes here, before the body is cut.
``make secret-scan`` reads the files as well. Headers and requests are not
given to this module and must not be. It must never stop a run: a body that
cannot be written is dropped.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

from provgate.ports import Clock
from provgate_agent.llm.openai_compat import MAX_ERROR_BYTES
from provgate_agent.llm.redaction import redacted

from provgate_bench.ledger import atomic_write_text, stable_json
from provgate_bench.providers import ROOT
from provgate_bench.scheduler.cases import ModelRef

ANSWERS_DIR = ROOT / "bench" / "state" / "provider-answers"
MAX_KEPT = 200
"""Files for one model in one run; a provider that is down says the same each time."""


def _key_shapes() -> list[re.Pattern[bytes]]:
    """The shapes ``make secret-scan`` looks for. That script is no package, because the git
    hooks run it alone, so it is loaded from its file: one list for both."""
    spec = importlib.util.spec_from_file_location("secret_scan", ROOT / "scripts/secret_scan.py")
    if spec is None or spec.loader is None:
        raise ImportError("scripts/secret_scan.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("secret_scan", module)  # dataclasses look their module up
    spec.loader.exec_module(module)
    return [pattern for _, pattern in module.SHAPES]


KEY_SHAPES = _key_shapes()


class ProviderAnswers:
    """Called by the LLM client with the status and the body of an unusable answer."""

    def __init__(self, directory: Path, model: ModelRef, clock: Clock) -> None:
        self._directory = directory / model.slug
        self._model = model
        self._clock = clock
        self._kept = 0

    def __call__(self, status: int, raw: bytes) -> None:
        if self._kept >= MAX_KEPT:
            return
        self._kept += 1
        body = redacted(raw, KEY_SHAPES, MAX_ERROR_BYTES)
        at = datetime.fromtimestamp(self._clock.now(), tz=UTC)
        record = stable_json(
            {
                "provider": self._model.provider,
                "model": self._model.model,
                "status": status,
                "time": at.isoformat(timespec="seconds"),
                "body": body.decode("utf-8", errors="replace"),
            }
        )
        name = f"{at:%Y%m%dT%H%M%S%f}-{self._kept:03}-{status}.json"
        with suppress(OSError):
            atomic_write_text(self._directory / name, record)
