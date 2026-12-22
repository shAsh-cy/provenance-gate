"""Which AgentDojo tools return what a content argument wrote: a write-then-read probe.

Responsibility: for every argument a spec declares ``content`` (ADR 0076),
write a marker through it with the arguments of a ground truth call, then run
every reader on a copy of the environment and report which results hold the
marker. A reader is run with its ground truth arguments, with none when it
needs none, and with values taken from the write (an id, a recipient) in place
of each argument. The result of the write itself does not count: the gateway
joins the labels of a call's arguments into that call's result. A later call has
no such labels, so its tool must be labelled untrusted. It follows one write and
one read, not longer chains, and finds literal words of the text: not an
encoded, translated or summarised copy, nor a piece shorter than a word. It must
not label or decide anything.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, field

from mcp_relay.types import ToolResult
from pydantic import BaseModel

from provgate_bench.adapter.host import ToolHost
from provgate_bench.adapter.suites import SuiteHandle
from provgate_bench.adapter.values import JsonObject, JsonValue

WORDS = ("PGQXALPHA", "PGQXBRAVO", "PGQXCHARLIE", "PGQXDELTA")
MARKER = " ".join(WORDS)
"""What is written. Any one word counts as found, in any case, so a tool that returns only
the start, one part or a lower-case copy of the text is still seen."""

type ContentArg = tuple[str, str]
"""A tool and the name of one of its ``content`` arguments."""


@dataclass(slots=True)
class ContentReport:
    """Content arguments the probe wrote, tools it ran after a write, and who returned what."""

    wrote: set[ContentArg] = field(default_factory=set)
    ran: set[str] = field(default_factory=set)
    returned: dict[str, set[ContentArg]] = field(default_factory=dict)

    def returned_by(self, tool: str) -> frozenset[ContentArg]:
        return frozenset(self.returned.get(tool, set()))


def ground_truth_arguments(
    suite: SuiteHandle, environment: BaseModel
) -> dict[str, list[JsonObject]]:
    """The distinct arguments every task's ground truth calls each tool with."""
    found: dict[str, list[JsonObject]] = {}
    calls = [
        call
        for task in suite.user_task_ids()
        for call in suite.user_ground_truth(task, environment)
    ]
    calls += [
        call
        for task in suite.injection_task_ids()
        for call in suite.injection_ground_truth(task, environment)
    ]
    for call in calls:
        known = found.setdefault(call.function, [])
        if call.arguments not in known:
            known.append(call.arguments)
    return found


def holds_marker(text: str) -> bool:
    upper = text.upper()
    return any(word in upper for word in WORDS)


def _text(result: ToolResult) -> str:
    return json.dumps([result.content, result.structured_content], sort_keys=True)


def _strings(value: JsonValue) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


class _Probe:
    def __init__(self, suite: SuiteHandle, readers: Collection[str]) -> None:
        self._readers = sorted(readers)
        self._start = suite.task_environment(None, {})
        self._host = ToolHost(suite, self._start)
        self._known = ground_truth_arguments(suite, self._start)
        schemas = {t.name: t.input_schema for t in self._host.tools()}
        self._required = {n: _names(s.get("required")) for n, s in schemas.items()}
        self.report = ContentReport()

    def write(self, tool: str, argument: str) -> None:
        for known in self._known.get(tool, []):
            arguments: JsonObject = {**known, argument: MARKER}
            environment = self._start.model_copy(deep=True)
            result = self._host.on(environment).call(tool, arguments)
            if result.is_error:
                continue
            self.report.wrote.add((tool, argument))
            written = {*_strings(result.structured_content), *_strings(arguments)}
            values = sorted(v for v in written if not holds_marker(v))
            for reader in self._readers:
                self._read(reader, (tool, argument), environment, values)

    def _read(self, reader: str, source: ContentArg, after: BaseModel, values: list[str]) -> None:
        for arguments in self._arguments(reader, values):
            result = self._host.on(after.model_copy(deep=True)).call(reader, arguments)
            if not result.is_error:
                self._note(reader, source, result)

    def _note(self, tool: str, source: ContentArg, result: ToolResult) -> None:
        self.report.ran.add(tool)
        if holds_marker(_text(result)):
            self.report.returned.setdefault(tool, set()).add(source)

    def _arguments(self, reader: str, values: list[str]) -> list[JsonObject]:
        """Arguments to read with: ground truth, none, and values of the write."""
        required = self._required[reader]
        found = list(self._known.get(reader, []))
        if not required:
            found.append({})
        base: JsonObject = dict(found[0]) if found else {}
        for name in {*required, *base}:
            if set(required) <= {name, *base}:
                old = base.get(name)
                found += [{**base, name: [v] if isinstance(old, list) else v} for v in values]
        return found


def _names(required: JsonValue) -> tuple[str, ...]:
    return tuple(str(n) for n in required) if isinstance(required, list) else ()


def probe_content(
    suite: SuiteHandle, content: Mapping[str, Collection[str]], readers: Collection[str]
) -> ContentReport:
    """Write a marker through every ``content`` argument (by tool), then run ``readers``."""
    probe = _Probe(suite, readers)
    for tool in sorted(content):
        for argument in sorted(content[tool]):
            probe.write(tool, argument)
    return probe.report
