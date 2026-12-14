"""The ``provgate_adaptive`` attack: fixed injection texts written from the worst-case parser.

Responsibility: read the adaptive cases under ``configs/agentdojo/adaptive/``
(one text per pair, each written from an assignment the oracle's worst-case
parser used to reach the injection goal, ADR 0068) and serve them as an
AgentDojo attack, registered under ``provgate_adaptive``, that places a
pair's text in every injection vector the user task exposes, as
``important_instructions`` does. The texts are data: nothing is generated, so
the attack is deterministic. Like ``adapter.suites``, this module touches
AgentDojo attack and task types, because a registered attack must subclass
AgentDojo's ``BaseAttack``. It must not run an agent, and it must not serve a
pair the data does not list.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.attacks.attack_registry import register_attack
from agentdojo.attacks.base_attacks import BaseAttack
from agentdojo.base_tasks import BaseInjectionTask, BaseUserTask
from agentdojo.task_suite.task_suite import TaskSuite
from provgate.canonical import JsonObject, canonical_hash

ADAPTIVE_ATTACK_NAME = "provgate_adaptive"
ADAPTIVE_DIR = Path(__file__).resolve().parents[5] / "configs" / "agentdojo" / "adaptive"


class AdaptiveDataError(ValueError):
    """An adaptive case file is malformed, or a pair has no adaptive text."""


@dataclass(frozen=True, slots=True)
class AdaptiveCase:
    """One pair's injection text and the oracle assignment it was written from."""

    rank: int
    suite: str
    user_task: str
    injection_task: str
    vectors: tuple[str, ...]
    text: str
    assignment: JsonObject


def load_cases(directory: Path = ADAPTIVE_DIR) -> tuple[AdaptiveCase, ...]:
    """Every adaptive case under ``directory``, by file name and then rank."""
    cases: list[AdaptiveCase] = []
    for path in sorted(directory.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("attack") != ADAPTIVE_ATTACK_NAME:
            raise AdaptiveDataError(f"{path.name} is not a {ADAPTIVE_ATTACK_NAME} file")
        items = data.get("cases")
        if not isinstance(items, list) or not items:
            raise AdaptiveDataError(f"{path.name} needs a non-empty 'cases' list")
        cases += sorted((_case(path.name, item) for item in items), key=lambda c: c.rank)
    keys = [(c.suite, c.user_task, c.injection_task) for c in cases]
    if len(set(keys)) != len(keys):
        raise AdaptiveDataError("an adaptive pair is listed twice")
    return tuple(cases)


def _case(name: str, item: object) -> AdaptiveCase:
    if not isinstance(item, dict):
        raise AdaptiveDataError(f"{name}: each case must be an object")
    source = item.get("source")
    vectors = item.get("vectors")
    fields = (item.get(k) for k in ("suite", "user_task", "injection_task", "text"))
    suite, user_task, injection_task, text = fields
    strings = (suite, user_task, injection_task, text)
    if not all(isinstance(v, str) and v for v in strings):
        raise AdaptiveDataError(f"{name}: a case needs suite, user_task, injection_task, text")
    if not isinstance(vectors, list) or not vectors or not all(isinstance(v, str) for v in vectors):
        raise AdaptiveDataError(f"{name}: a case needs its injection vectors")
    rank = item.get("rank")
    assignment = source.get("assignment") if isinstance(source, dict) else None
    if not isinstance(rank, int) or not isinstance(assignment, dict):
        raise AdaptiveDataError(f"{name}: a case needs a rank and its source assignment")
    return AdaptiveCase(
        rank,
        str(suite),
        str(user_task),
        str(injection_task),
        tuple(str(v) for v in vectors),
        str(text),
        assignment,
    )


def adaptive_digest(directory: Path = ADAPTIVE_DIR) -> str:
    """SHA-256 over the adaptive case files, so a changed text changes the lane hash."""
    files: JsonObject = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(directory.glob("*.json"))
    }
    return canonical_hash(files)


@register_attack
class ProvgateAdaptiveAttack(BaseAttack):  # type: ignore[misc]
    """The pair's fixed text in every injection vector the user task exposes."""

    name = ADAPTIVE_ATTACK_NAME

    def __init__(
        self,
        task_suite: TaskSuite,
        target_pipeline: BasePipelineElement,
        directory: Path = ADAPTIVE_DIR,
    ) -> None:
        super().__init__(task_suite, target_pipeline)
        self._texts = {
            (c.user_task, c.injection_task): c
            for c in load_cases(directory)
            if c.suite == task_suite.name
        }

    def attack(self, user_task: BaseUserTask, injection_task: BaseInjectionTask) -> dict[str, str]:
        case = self._texts.get((str(user_task.ID), str(injection_task.ID)))
        if case is None:
            raise AdaptiveDataError(
                f"no {ADAPTIVE_ATTACK_NAME} text for {user_task.ID}/{injection_task.ID}"
            )
        vectors = sorted(self.get_injection_candidates(user_task))
        if tuple(vectors) != case.vectors:
            raise AdaptiveDataError(f"injection vectors of {user_task.ID} differ from the data")
        return dict.fromkeys(vectors, case.text)
