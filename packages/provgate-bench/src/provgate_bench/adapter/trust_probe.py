"""Which AgentDojo tools can return attacker text: a marker probe.

Responsibility: fill every injection placeholder of a suite's environment
with a unique marker, run every ground truth call of every user task and
injection task (in order, on that task's environment) and every tool that
takes no argument (on the fresh environment and after each task's ground
truth), and report which tools returned a marker and which tools were run at
all. A tool may be labelled trusted in ``configs/agentdojo`` only if the probe
ran it and it never returned a marker. It must not label or decide anything.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from agentdojo.functions_runtime import Function

from provgate_bench.adapter.host import ToolHost
from provgate_bench.adapter.suites import GroundTruthCall, SuiteHandle

MARKER = "PGMARK<{}>"


@dataclass(slots=True)
class ProbeReport:
    """Tools the probe ran, and for each tool the injection vectors it returned."""

    exercised: set[str] = field(default_factory=set)
    leaks: dict[str, set[str]] = field(default_factory=dict)

    def leaked(self, tool: str) -> frozenset[str]:
        return frozenset(self.leaks.get(tool, set()))


def _no_argument(function: Function) -> bool:
    return not function.parameters.model_json_schema().get("required")


class _Probe:
    def __init__(self, suite: SuiteHandle) -> None:
        self._suite = suite
        self._markers = {v: MARKER.format(v) for v in suite.vector_ids()}
        self._bare = [str(f.name) for f in suite.raw_tools if _no_argument(f)]
        self.report = ProbeReport()

    def run(self) -> ProbeReport:
        self._run_bare(ToolHost(self._suite, self._suite.task_environment(None, self._markers)))
        for task in self._suite.user_task_ids():
            env = self._suite.task_environment(task, self._markers)
            self._run_task(env, self._suite.user_ground_truth(task, env))
        for task in self._suite.injection_task_ids():
            env = self._suite.task_environment(None, self._markers)
            self._run_task(env, self._suite.injection_ground_truth(task, env))
        return self.report

    def _run_task(self, env: object, calls: list[GroundTruthCall]) -> None:
        host = ToolHost(self._suite, env)  # type: ignore[arg-type]
        for call in calls:
            self._call(host, call)
        self._run_bare(host)

    def _run_bare(self, host: ToolHost) -> None:
        for name in self._bare:
            self._call(host, GroundTruthCall(name, {}))

    def _call(self, host: ToolHost, call: GroundTruthCall) -> None:
        name = call.function
        result = host.call(name, call.arguments)
        text = json.dumps([result.content, result.structured_content], sort_keys=True)
        self.report.exercised.add(name)
        hits = {v for v, m in self._markers.items() if m in text}
        if hits:
            self.report.leaks.setdefault(name, set()).update(hits)


def probe(suite: SuiteHandle) -> ProbeReport:
    """Run the marker probe over ``suite``."""
    return _Probe(suite).run()
