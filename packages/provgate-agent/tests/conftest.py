"""Shared fixtures for runtime tests: the mail world, its catalog, a loader and a checker."""

from collections.abc import Callable

import pytest
from provgate.canonical import JsonObject
from provgate_agent.catalog import ToolCatalog
from provgate_agent.dsl.ast import Plan
from provgate_agent.dsl.checker import CheckLimits, CheckReport, PlanChecker
from provgate_agent.dsl.schema import PlanLoader
from provgate_agent.fakes import mail_world


@pytest.fixture
def catalog() -> ToolCatalog:
    signatures, specs = mail_world()
    return ToolCatalog(signatures, specs)


@pytest.fixture
def loader() -> PlanLoader:
    return PlanLoader()


@pytest.fixture
def check(catalog: ToolCatalog, loader: PlanLoader) -> Callable[[list[JsonObject]], CheckReport]:
    """Load and check a plan given its body, to which an answer is added."""
    checker = PlanChecker(catalog, CheckLimits())

    def run(body: list[JsonObject]) -> CheckReport:
        answer: JsonObject = {"op": "answer", "template": "done"}
        return checker.check(loader.load({"version": 1, "body": [*body, answer]}))

    return run


@pytest.fixture
def plan_of(loader: PlanLoader) -> Callable[[list[JsonObject]], Plan]:
    def build(body: list[JsonObject]) -> Plan:
        return loader.load({"version": 1, "body": body})

    return build
