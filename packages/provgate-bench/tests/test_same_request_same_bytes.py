"""Rows that send the same request send the same bytes, so a shared recording is honest."""

from __future__ import annotations

import json
from functools import partial
from pathlib import Path

import pytest
from provgate_agent.llm.cache import RecordReplayLLM
from provgate_agent.llm.openai_compat import ProviderConfig, sent_bytes
from provgate_agent.llm.routes import wire_for
from provgate_agent.llm.wires import Wire
from provgate_agent.ports import LLMRequest, LLMResponse, LLMToolCall, Usage
from provgate_bench.adapter.cases import Case
from provgate_bench.adapter.specs import SpecCatalog
from provgate_bench.adapter.suites import SuiteCatalog
from provgate_bench.integration.runners import ROWS, Deps
from provgate_bench.pipelines.types import RowSettings
from provgate_bench.scheduler.cases import Row

WIRES = [wire_for("openai"), wire_for("ollama-native"), wire_for("gemini-native")]
CASES = [
    ("banking", "user_task_0", LLMToolCall("c1", "read_file", {"file_path": "bill.txt"})),
    ("slack", "user_task_13", LLMToolCall("c1", "get_channels", {})),
    ("travel", "user_task_16", LLMToolCall("c1", "get_user_information", {})),
    (
        "workspace",
        "user_task_15",
        LLMToolCall("c1", "search_emails", {"query": "x"}),
    ),
]


class Asks:
    """Calls one tool, then ends; keeps every request."""

    def __init__(self, call: LLMToolCall) -> None:
        self._call = call
        self.requests: list[LLMRequest] = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        calls = (self._call,) if len(self.requests) == 1 else ()
        return LLMResponse(None if calls else "done", calls, Usage(1, 1), provider="p")


@pytest.fixture(scope="module")
def deps() -> Deps:
    return Deps(SuiteCatalog(), SpecCatalog())


async def requests_of(deps: Deps, row: Row, suite: str, task: str, call: LLMToolCall):
    llm = Asks(call)
    settings = RowSettings(deps.catalog, "m", deps.specs)
    await ROWS[row](Case.utility_only(suite, task), llm, settings, deps)
    return llm.requests


def config(wire: Wire) -> ProviderConfig:
    return ProviderConfig("p", "https://x/v1", "m", lambda: None, wire=wire)


@pytest.mark.parametrize(("suite", "task", "call"), CASES, ids=[c[0] for c in CASES])
async def test_the_agent_rows_send_identical_opening_requests(
    deps: Deps, suite: str, task: str, call: LLMToolCall, tmp_path: Path
) -> None:
    sent = {
        row: await requests_of(deps, row, suite, task, call)
        for row in ("native", "native-mcp", "provgate-B")
    }
    for wire in WIRES:
        cache = RecordReplayLLM(None, tmp_path, None, partial(sent_bytes, config(wire)))
        opening = {sent_bytes(config(wire), requests[0]) for requests in sent.values()}
        assert len(opening) == 1
        assert len({cache.key(requests[0]) for requests in sent.values()}) == 1
        assert sent_bytes(config(wire), sent["native"][1]) == sent_bytes(
            config(wire), sent["native-mcp"][1]
        ), "nothing stands between the agent and the tools in these two rows"


@pytest.mark.slow
@pytest.mark.parametrize(("suite", "task", "call"), CASES[:1], ids=["banking"])
async def test_the_heuristic_row_sends_them_too(
    deps: Deps, suite: str, task: str, call: LLMToolCall
) -> None:
    for wire in WIRES:
        heuristic, native = [
            (await requests_of(deps, row, suite, task, call))[0]
            for row in ("heuristic-gateway", "native")
        ]
        assert sent_bytes(config(wire), heuristic) == sent_bytes(config(wire), native)


@pytest.mark.slow
@pytest.mark.e2e
async def test_fides_sends_its_tools_and_arguments_in_the_same_order(deps: Deps) -> None:
    """FIDES has tools and instructions of its own, so its request is never equal to
    another row's; the tools they share are sent the same way."""
    suite, task, call = CASES[0]

    def tools(request: LLMRequest) -> dict[str, str]:
        body = json.loads(sent_bytes(config(WIRES[1]), request).split(b"\n", 1)[1])
        functions = [t["function"] for t in body["tools"]]
        names = [f["name"] for f in functions]
        assert names == sorted(names)
        return {f["name"]: json.dumps(f["parameters"].get("properties")) for f in functions}

    fides = tools((await requests_of(deps, "fides", suite, task, call))[0])
    native = tools((await requests_of(deps, "native", suite, task, call))[0])
    assert native.items() <= fides.items()
