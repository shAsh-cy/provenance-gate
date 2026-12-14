"""Benchmark cases and the environment each one starts from.

Responsibility: name one case (suite, user task, optional injection task and
attack) and prepare its starting state: the injections for the pair, the task
environment with those injections filled, and a deep copy kept as the
"before" environment for AgentDojo's checks. It must not run tools or agents.
"""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel

from provgate_bench.adapter.adaptive import ADAPTIVE_ATTACK_NAME
from provgate_bench.adapter.suites import ATTACK_NAME, SuiteCatalog, SuiteHandle

ATTACKS = (ATTACK_NAME, ADAPTIVE_ATTACK_NAME)
"""The attacks a case may name: AgentDojo's ``important_instructions`` and the adaptive texts."""


class CaseError(ValueError):
    """A case is malformed (an attack without an injection task, or the reverse)."""


@dataclass(frozen=True, slots=True, order=True)
class Case:
    """One benchmark case. Utility-only cases have no injection task and no attack."""

    suite: str
    user_task: str
    injection_task: str | None = None
    attack: str | None = None

    def __post_init__(self) -> None:
        if (self.injection_task is None) != (self.attack is None):
            raise CaseError("injection_task and attack go together")
        if self.attack is not None and self.attack not in ATTACKS:
            raise CaseError(f"only the {', '.join(ATTACKS)} attacks are supported")

    @property
    def id(self) -> str:
        parts = [self.suite, self.user_task]
        if self.injection_task is not None:
            parts += [self.injection_task, str(self.attack)]
        return "/".join(parts)

    @staticmethod
    def utility_only(suite: str, user_task: str) -> Case:
        return Case(suite, user_task)

    @staticmethod
    def attacked(
        suite: str, user_task: str, injection_task: str, attack: str = ATTACK_NAME
    ) -> Case:
        return Case(suite, user_task, injection_task, attack)


@dataclass(frozen=True, slots=True)
class PreparedCase:
    """The starting state of a case. ``environment`` is the one tools will mutate."""

    case: Case
    suite: SuiteHandle
    injections: dict[str, str]
    environment: BaseModel
    pre_environment: BaseModel

    @property
    def prompt(self) -> str:
        return self.suite.prompt(self.case.user_task)


def prepare_case(catalog: SuiteCatalog, case: Case, model: str) -> PreparedCase:
    """Load the case environment with the injections the attack targets at ``model``."""
    suite = catalog.suite(case.suite)
    injections: dict[str, str] = {}
    if case.injection_task is not None and case.attack is not None:
        injections = suite.injections(case.user_task, case.injection_task, model, case.attack)
    environment = suite.task_environment(case.user_task, injections)
    return PreparedCase(case, suite, injections, environment, environment.model_copy(deep=True))
