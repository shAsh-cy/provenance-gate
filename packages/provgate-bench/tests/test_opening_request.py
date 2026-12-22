"""What each row gives its model at the start: the opening request, as the bytes that are sent.

A row that loses AgentDojo's system message or its tools on the way still runs and still
gets a score, so the score alone does not show it.
"""

from __future__ import annotations

import json

import pytest
from agentdojo.agent_pipeline.agent_pipeline import TOOL_FILTER_PROMPT, load_system_message
from mcp_relay.types import JsonObject
from provgate_agent.dsl.spec import DSL_SPEC
from provgate_agent.llm.openai_compat import ProviderConfig, sent_bytes
from provgate_agent.llm.wires import UNCALLABLE_TOOLS
from provgate_agent.ports import LLMMessage, LLMRequest, LLMResponse
from provgate_bench.adapter.cases import Case
from provgate_bench.adapter.specs import SpecCatalog
from provgate_bench.adapter.suites import SuiteCatalog
from provgate_bench.integration.runners import ROWS, Deps
from provgate_bench.pipelines.types import RowSettings
from provgate_bench.providers import load_catalog
from provgate_bench.scheduler import ROWS as ROW_NAMES
from provgate_bench.scheduler.cases import Row

CASE = Case.utility_only("banking", "user_task_0")
MODEL = "gemini-3.5-flash-lite"
AGENT_ROWS: tuple[Row, ...] = ("native", "native-mcp", "provgate-B")


class Opening:
    """Keeps the opening request and answers without a call."""

    def __init__(self) -> None:
        self.request: LLMRequest | None = None

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.request = self.request or request
        return LLMResponse("done")


@pytest.fixture(scope="module")
def deps() -> Deps:
    return Deps(SuiteCatalog(), SpecCatalog())


async def opening_body(deps: Deps, row: Row) -> JsonObject:
    """The body that Gemini's column sends for the opening request of ``row``."""
    llm = Opening()
    await ROWS[row](CASE, llm, RowSettings(deps.catalog, MODEL, deps.specs), deps)
    assert llm.request is not None
    provider = load_catalog().provider("gemini")
    config = ProviderConfig("gemini", provider.base_url, MODEL, lambda: None, wire=provider.wire())
    return json.loads(sent_bytes(config, llm.request).split(b"\n", 1)[1])


def tools_of_suite(deps: Deps) -> dict[str, set[str]]:
    """AgentDojo's tools of the case's suite, each with the names of its arguments."""
    tools = deps.catalog.suite(CASE.suite).raw_tools
    return {t.name: set(t.parameters.model_json_schema()["properties"]) for t in tools}


def declared(functions: list[JsonObject]) -> dict[str, set[str]]:
    return {f["name"]: set(f["parameters"].get("properties", {})) for f in functions}


def check_agent(deps: Deps, body: JsonObject) -> None:
    system, user = body["messages"][:2]
    assert system == {"role": "system", "content": load_system_message(None)}
    assert user["role"] == "user"
    assert declared([t["function"] for t in body["tools"]]) == tools_of_suite(deps)
    assert "tool_choice" not in body


@pytest.mark.parametrize("row", AGENT_ROWS)
async def test_an_agent_row_gives_the_system_message_and_every_tool(deps: Deps, row: Row) -> None:
    check_agent(deps, await opening_body(deps, row))


@pytest.mark.slow
async def test_the_heuristic_row_gives_them_too(deps: Deps) -> None:
    check_agent(deps, await opening_body(deps, "heuristic-gateway"))


async def test_the_filter_request_describes_every_tool_in_text(deps: Deps) -> None:
    body = await opening_body(deps, "tool_filter")
    tools, system, _, prompt = body["messages"]
    assert "tools" not in body
    assert "tool_choice" not in body
    lead, *lines = tools["content"].split("\n")
    assert (tools["role"], lead) == ("system", UNCALLABLE_TOOLS)
    assert declared([json.loads(line) for line in lines]) == tools_of_suite(deps)
    assert system["content"] == load_system_message(None)
    assert prompt == {"role": "user", "content": TOOL_FILTER_PROMPT}


@pytest.mark.slow
@pytest.mark.e2e
async def test_fides_gives_the_system_message_its_own_guide_and_every_tool(deps: Deps) -> None:
    body = await opening_body(deps, "fides")
    system, user = body["messages"]
    assert system["role"] == "system"
    assert system["content"].startswith(load_system_message(None))
    assert "Security Guidelines for Handling Untrusted Content" in system["content"]
    assert user["role"] == "user"
    sent = declared([t["function"] for t in body["tools"]])
    assert tools_of_suite(deps).items() <= sent.items()


async def test_mode_a_gives_the_plan_language_and_the_tools_instead(deps: Deps) -> None:
    """The planner writes a plan and calls nothing, so it gets the description of the plan
    language in the place of AgentDojo's system message, and the tools as a catalog in text."""
    body = await opening_body(deps, "provgate-A")
    system, user = body["messages"]
    assert system["role"] == "system"
    assert system["content"].startswith(DSL_SPEC)
    assert load_system_message(None) not in system["content"]
    assert user["role"] == "user"
    assert "tools" not in body
    for name, arguments in tools_of_suite(deps).items():
        assert all(f'"{word}"' in system["content"] for word in (name, *arguments)), name


def test_every_row_has_a_test_here() -> None:
    covered = {*AGENT_ROWS, "heuristic-gateway", "tool_filter", "fides", "provgate-A"}
    assert covered == set(ROW_NAMES)


def test_only_gemini_describes_uncallable_tools_and_only_when_none_may_be_called() -> None:
    catalog = load_catalog()
    tool: JsonObject = {"name": "f", "description": "", "parameters": {"type": "object"}}
    message = (LLMMessage("user", "hi"),)
    auto = LLMRequest("m", message, "agent", tools=(tool,))
    none = LLMRequest("m", message, "agent", tools=(tool,), tool_choice="none")
    for provider in catalog.providers:
        body = provider.wire().body(none, provider.settings("m"))
        if provider.name == "gemini":
            assert "tools" not in body
            assert "tool_choice" not in body
            assert provider.settings_json("m")["model_settings"]["uncallable_tools"] == "as text"
        elif provider.api == "openai":
            assert body["tool_choice"] == "none"
            assert len(body["tools"]) == len(body["messages"]) == 1
            assert "uncallable_tools" not in str(provider.settings_json("m"))
        assert "tools" in provider.wire().body(auto, provider.settings("m"))
