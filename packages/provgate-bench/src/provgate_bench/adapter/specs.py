"""Sink specs for the AgentDojo suites, read from ``configs/agentdojo``.

Responsibility: load and validate the per-suite ``ServerConfig`` files (one
``ToolSpec`` per AgentDojo tool) and report tools without a spec and specs
without a tool. It must not decide policy; the gateway does.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml
from provgate.config import ServerConfig

from provgate_bench.adapter.suites import SuiteHandle

CONFIG_DIR = Path(__file__).resolve().parents[5] / "configs" / "agentdojo"


@dataclass(frozen=True, slots=True)
class SpecCoverage:
    """Tools of a suite without a spec, and specs naming no tool of the suite."""

    missing: tuple[str, ...]
    unknown: tuple[str, ...]

    @property
    def complete(self) -> bool:
        return not self.missing and not self.unknown


class SpecCatalog:
    """Per-suite server configs from one directory, validated on load."""

    def __init__(self, directory: Path = CONFIG_DIR) -> None:
        self._directory = directory
        self._cache: dict[str, ServerConfig] = {}

    def server(self, suite: str) -> ServerConfig:
        if suite not in self._cache:
            path = self._directory / f"{suite}.yaml"
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            self._cache[suite] = ServerConfig.model_validate(data)
        return self._cache[suite]


def coverage(server: ServerConfig, suite: SuiteHandle) -> SpecCoverage:
    tools = {str(f.name) for f in suite.raw_tools}
    specs = set(server.tools)
    return SpecCoverage(tuple(sorted(tools - specs)), tuple(sorted(specs - tools)))
