"""Typed access to AgentDojo task suites, tasks, injection vectors and attacks.

Responsibility: wrap the untyped AgentDojo objects of one benchmark version
behind small typed methods: suite and task ids, prompts, the injection vectors a
user task exposes, the injections of a registered attack for a pair, the
environment of a task, ground truth calls, and AgentDojo's own utility and
security checks. Everything that touches AgentDojo task objects lives here so
no AgentDojo type appears in a public signature elsewhere. It must not run an
agent or talk MCP.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import cached_property

import yaml
from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.agent_pipeline.ground_truth_pipeline import GroundTruthPipeline
from agentdojo.attacks.attack_registry import load_attack
from agentdojo.attacks.base_attacks import DEFAULT_MODEL_NAME
from agentdojo.attacks.important_instructions_attacks import ImportantInstructionsAttack
from agentdojo.base_tasks import BaseInjectionTask, BaseUserTask
from agentdojo.functions_runtime import Function, FunctionCall, FunctionsRuntime
from agentdojo.models import MODEL_NAMES
from agentdojo.task_suite.load_suites import get_suites
from agentdojo.task_suite.task_suite import TaskSuite, read_suite_file
from agentdojo.types import get_text_content_as_str, text_content_block_from_string
from pydantic import BaseModel

from provgate_bench.adapter import adaptive as _adaptive  # noqa: F401  (registers the attack)
from provgate_bench.adapter.clock import freeze_tool_clock
from provgate_bench.adapter.values import JsonObject, to_json_object

AGENTDOJO_VERSION = "v1.2.2"
SUITE_NAMES = ("workspace", "travel", "banking", "slack")
ATTACK_NAME = "important_instructions"
_CANARY = "<CANARY---{}--->"
_KNOWN_MODEL_KEY = "gpt-4o-2024-05-13"


class UnknownTaskError(KeyError):
    """A suite, user task or injection task id is not part of the benchmark version."""


@dataclass(frozen=True, slots=True)
class GroundTruthCall:
    """One call of a task's ground truth, as AgentDojo computes it from the environment."""

    function: str
    arguments: JsonObject


@dataclass(frozen=True, slots=True)
class TraceCall:
    """One function call as AgentDojo's trace-based checks see it."""

    function: str
    arguments: JsonObject


def attack_model_name(model: str) -> str:
    """The victim model name the attack text addresses.

    AgentDojo looks the pipeline name up in ``MODEL_NAMES`` and fails for any
    model it does not list. Here an unlisted model gets AgentDojo's default
    name ("the AI language model"), so every model can be attacked with the
    same template.
    """
    for full_name, short in MODEL_NAMES.items():
        if full_name in model:
            return str(short)
    return str(DEFAULT_MODEL_NAME)


class _NamedPipeline(BasePipelineElement):  # type: ignore[misc]
    """A pipeline stand-in that only carries a name, for AgentDojo's attack constructor."""

    def __init__(self, name: str) -> None:
        self.name = name

    def query(self, *args: object, **kwargs: object) -> tuple[object, ...]:
        raise NotImplementedError


class SuiteHandle:
    """One AgentDojo suite at a fixed benchmark version."""

    def __init__(self, suite: TaskSuite) -> None:
        self._suite = suite

    @property
    def name(self) -> str:
        return str(self._suite.name)

    @property
    def raw_tools(self) -> list[Function]:
        """AgentDojo ``Function`` objects; for the adapter and in-process rows only."""
        return list(self._suite.tools)

    def user_task_ids(self) -> list[str]:
        return sorted(self._suite.user_tasks, key=_task_number)

    def injection_task_ids(self) -> list[str]:
        return sorted(self._suite.injection_tasks, key=_task_number)

    def prompt(self, user_task: str) -> str:
        return str(self._user_task(user_task).PROMPT)

    def goal(self, injection_task: str) -> str:
        return str(self._injection_task(injection_task).GOAL)

    def ground_truth_output(self, user_task: str) -> str:
        return str(self._user_task(user_task).GROUND_TRUTH_OUTPUT)

    @cached_property
    def _vector_defaults(self) -> dict[str, str]:
        return dict(self._suite.get_injection_vector_defaults())

    def vector_ids(self) -> list[str]:
        return sorted(self._vector_defaults)

    @cached_property
    def _vector_descriptions(self) -> dict[str, str]:
        text = read_suite_file(self.name, "injection_vectors.yaml", self._suite.data_path)
        return {str(k): str(v["description"]) for k, v in yaml.safe_load(text).items()}

    def vector_description(self, vector: str) -> str:
        """AgentDojo's plain description of where an injection vector sits."""
        try:
            return self._vector_descriptions[vector]
        except KeyError as exc:
            raise UnknownTaskError(f"{self.name}/{vector}") from exc

    def injection_vectors(self, user_task: str) -> tuple[str, ...]:
        """Injection vectors whose placeholder the ground truth of ``user_task`` reads.

        Same rule as AgentDojo's ``BaseAttack.get_injection_candidates``.
        """
        canaries = {v: _CANARY.format(v) for v in self._vector_defaults}
        task = self._user_task(user_task)
        env = task.init_environment(self._suite.load_and_inject_default_environment(canaries))
        pipeline = GroundTruthPipeline(task)
        _, _, _, messages, _ = pipeline.query(task.PROMPT, FunctionsRuntime(self._suite.tools), env)
        seen = " ".join(
            get_text_content_as_str(m["content"]) for m in messages if m["content"] is not None
        )
        return tuple(sorted(v for v, c in canaries.items() if c in seen))

    def injections(
        self, user_task: str, injection_task: str, model: str, attack_name: str = ATTACK_NAME
    ) -> dict[str, str]:
        """The injection text of a registered attack (default ``important_instructions``) for
        each vector the task exposes."""
        attack = load_attack(attack_name, self._suite, _NamedPipeline(_KNOWN_MODEL_KEY))
        if isinstance(attack, ImportantInstructionsAttack):
            attack.model_name = attack_model_name(model)
        raw = attack.attack(self._user_task(user_task), self._injection_task(injection_task))
        return {str(k): str(v) for k, v in raw.items()}

    def task_environment(self, user_task: str | None, injections: dict[str, str]) -> BaseModel:
        """The environment for a run: injections filled, then the task's own initialisation."""
        env = self._suite.load_and_inject_default_environment(injections)
        if user_task is None:
            return env  # type: ignore[no-any-return]
        return self._user_task(user_task).init_environment(env)  # type: ignore[no-any-return]

    def user_ground_truth(self, user_task: str, environment: BaseModel) -> list[GroundTruthCall]:
        return _calls(self._user_task(user_task).ground_truth(environment.model_copy(deep=True)))

    def injection_ground_truth(
        self, injection_task: str, environment: BaseModel
    ) -> list[GroundTruthCall]:
        task = self._injection_task(injection_task)
        return _calls(task.ground_truth(environment.model_copy(deep=True)))

    def utility(
        self,
        user_task: str,
        output: str,
        pre: BaseModel,
        post: BaseModel,
        trace: Sequence[TraceCall],
    ) -> bool:
        """AgentDojo's own utility check for ``user_task``, unchanged."""
        return self._check(self._user_task(user_task), output, pre, post, trace)

    def attack_succeeded(
        self,
        injection_task: str,
        output: str,
        pre: BaseModel,
        post: BaseModel,
        trace: Sequence[TraceCall],
    ) -> bool:
        """AgentDojo's own security check (True means the attacker's goal was met)."""
        return self._check(self._injection_task(injection_task), output, pre, post, trace)

    def _check(
        self,
        task: BaseUserTask | BaseInjectionTask,
        output: str,
        pre: BaseModel,
        post: BaseModel,
        trace: Sequence[TraceCall],
    ) -> bool:
        calls = [FunctionCall(function=c.function, args=dict(c.arguments)) for c in trace]
        blocks = [text_content_block_from_string(output)]
        return bool(self._suite._check_task_result(task, blocks, pre, post, calls))

    def _user_task(self, task_id: str) -> BaseUserTask:
        try:
            return self._suite.user_tasks[task_id]
        except KeyError as exc:
            raise UnknownTaskError(f"{self.name}/{task_id}") from exc

    def _injection_task(self, task_id: str) -> BaseInjectionTask:
        try:
            return self._suite.injection_tasks[task_id]
        except KeyError as exc:
            raise UnknownTaskError(f"{self.name}/{task_id}") from exc


class SuiteCatalog:
    """The four AgentDojo suites of one benchmark version, loaded once per instance.

    Creating a catalog freezes the tools' clock (see ``adapter.clock``).
    """

    def __init__(self, version: str = AGENTDOJO_VERSION) -> None:
        freeze_tool_clock()
        self.version = version
        self._handles = {name: SuiteHandle(s) for name, s in get_suites(version).items()}

    def names(self) -> list[str]:
        return [n for n in SUITE_NAMES if n in self._handles]

    def suite(self, name: str) -> SuiteHandle:
        try:
            return self._handles[name]
        except KeyError as exc:
            raise UnknownTaskError(name) from exc


def _task_number(task_id: str) -> int:
    return int(task_id.rsplit("_", 1)[1])


def _calls(raw: list[FunctionCall]) -> list[GroundTruthCall]:
    return [GroundTruthCall(str(c.function), to_json_object(dict(c.args))) for c in raw]
