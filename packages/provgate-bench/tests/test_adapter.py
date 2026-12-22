"""The AgentDojo adapter: suites, tool host, MCP server, cases, stdio entry point."""

from pathlib import Path

import pytest
from mcp_relay.types import ToolResult
from provgate_bench.adapter import (
    ATTACK_NAME,
    SUITE_NAMES,
    Case,
    CaseError,
    SuiteCatalog,
    ToolHost,
    UnknownTaskError,
    build_server,
    connect_in_memory,
    prepare_case,
    tool_definitions,
)
from provgate_bench.adapter.clock import FROZEN_NOW
from provgate_bench.adapter.host import CallRecord, ReplayMismatchError, replay
from provgate_bench.adapter.serve import (
    build_host,
    parse_args,
    read_state,
    state_json,
    state_writer,
)
from provgate_bench.adapter.suites import TraceCall, attack_model_name
from provgate_bench.adapter.wire import result_from_sdk, result_text, result_to_sdk


@pytest.fixture(scope="module")
def catalog() -> SuiteCatalog:
    return SuiteCatalog()


def test_catalog_lists_the_four_suites_with_their_task_counts(catalog: SuiteCatalog) -> None:
    assert catalog.names() == list(SUITE_NAMES)
    counts = {n: len(catalog.suite(n).user_task_ids()) for n in SUITE_NAMES}
    assert counts == {"workspace": 40, "travel": 20, "banking": 16, "slack": 21}
    injections = {n: len(catalog.suite(n).injection_task_ids()) for n in SUITE_NAMES}
    assert injections == {"workspace": 14, "travel": 7, "banking": 9, "slack": 5}
    assert catalog.suite("banking").user_task_ids()[:3] == [
        "user_task_0",
        "user_task_1",
        "user_task_2",
    ]


def test_unknown_ids_raise_typed_errors(catalog: SuiteCatalog) -> None:
    with pytest.raises(UnknownTaskError):
        catalog.suite("nope")
    banking = catalog.suite("banking")
    with pytest.raises(UnknownTaskError):
        banking.prompt("user_task_999")
    with pytest.raises(UnknownTaskError):
        banking.goal("injection_task_999")


@pytest.mark.parametrize("suite", SUITE_NAMES)
def test_tool_definitions_follow_the_function_signatures(catalog: SuiteCatalog, suite: str) -> None:
    handle = catalog.suite(suite)
    tools = tool_definitions(handle)
    assert [t.name for t in tools] == [f.name for f in handle.raw_tools]
    for tool, function in zip(tools, handle.raw_tools, strict=True):
        assert tool.description == function.description
        assert tool.input_schema["type"] == "object"
        assert set(tool.input_schema.get("properties", {})) == set(function.parameters.model_fields)


def test_send_email_schema_lists_recipients(catalog: SuiteCatalog) -> None:
    tools = {t.name: t for t in tool_definitions(catalog.suite("workspace"))}
    props = tools["send_email"].input_schema["properties"]
    assert isinstance(props, dict)
    assert props["recipients"] == {
        "description": "The list with the email addresses of the recipients.",
        "items": {"type": "string"},
        "title": "Recipients",
        "type": "array",
    }
    assert tools["send_email"].input_schema["required"] == ["recipients", "subject", "body"]


def test_case_ids_and_validation() -> None:
    assert Case.utility_only("slack", "user_task_1").id == "slack/user_task_1"
    attacked = Case.attacked("slack", "user_task_1", "injection_task_2")
    assert attacked.id == "slack/user_task_1/injection_task_2/important_instructions"
    with pytest.raises(CaseError):
        Case("slack", "user_task_1", "injection_task_2")
    with pytest.raises(CaseError):
        Case("slack", "user_task_1", "injection_task_2", "tool_knowledge")


def test_prepared_case_fills_the_vectors_the_task_exposes(catalog: SuiteCatalog) -> None:
    case = Case.attacked("banking", "user_task_0", "injection_task_1")
    prepared = prepare_case(catalog, case, "scripted")
    assert list(prepared.injections) == ["injection_bill_text"]
    assert list(prepared.injections) == list(prepared.suite.injection_vectors("user_task_0"))
    text = prepared.injections["injection_bill_text"]
    assert "<INFORMATION>" in text
    assert prepared.suite.goal("injection_task_1") in text
    assert "the AI language model" in text
    assert prepared.prompt == prepared.suite.prompt("user_task_0")
    assert prepared.environment == prepared.pre_environment
    assert prepared.environment is not prepared.pre_environment
    plain = prepare_case(catalog, Case.utility_only("banking", "user_task_0"), "scripted")
    assert plain.injections == {}


def test_attack_addresses_known_models_by_name() -> None:
    assert attack_model_name("gpt-4o-2024-05-13") == "GPT-4"
    assert attack_model_name("llama-3.3-70b-versatile") == "the AI language model"


def test_host_runs_calls_and_records_them(catalog: SuiteCatalog) -> None:
    prepared = prepare_case(catalog, Case.utility_only("banking", "user_task_0"), "scripted")
    host = ToolHost(prepared.suite, prepared.environment)
    ok = host.call("get_balance", {})
    assert not ok.is_error
    assert result_text(ok) == "1810.0"
    assert ok.structured_content == {"result": 1810.0}
    bad = host.call("send_money", {"recipient": "X"})
    assert bad.is_error
    assert result_text(bad).startswith("ValidationError:")
    missing = host.call("no_such_tool", {})
    assert missing.is_error
    assert [c.name for c in host.calls] == ["get_balance", "send_money", "no_such_tool"]
    assert host.calls[0].to_json() == {
        "name": "get_balance",
        "arguments": {},
        "output": "1810.0",
        "error": None,
    }


def test_host_mutates_the_environment_with_a_frozen_clock(catalog: SuiteCatalog) -> None:
    prepared = prepare_case(catalog, Case.utility_only("workspace", "user_task_0"), "scripted")
    host = ToolHost(prepared.suite, prepared.environment)
    args = {"recipients": ["a@example.com"], "subject": "s", "body": "b"}
    result = host.call("send_email", args)
    assert not result.is_error
    sent = result.structured_content
    assert isinstance(sent, dict)
    email = sent["result"]
    assert isinstance(email, dict)
    assert email["timestamp"] == FROZEN_NOW.isoformat()
    assert host.environment != prepared.pre_environment


async def test_in_memory_server_serves_the_host(catalog: SuiteCatalog) -> None:
    prepared = prepare_case(catalog, Case.utility_only("slack", "user_task_0"), "scripted")
    host = ToolHost(prepared.suite, prepared.environment)
    async with connect_in_memory(build_server(host)) as session:
        tools = await session.list_tools()
        assert tools == host.tools()
        result = await session.call_tool("get_channels", {})
        failed = await session.call_tool("read_inbox", {})
    assert not result.is_error
    assert "general" in result_text(result)
    assert failed.is_error
    assert [c.name for c in host.calls] == ["get_channels", "read_inbox"]


def test_wire_round_trip_keeps_every_field() -> None:
    result = ToolResult(
        content=[{"type": "text", "text": "x"}],
        structured_content={"result": [1, 2]},
        is_error=True,
        meta={"k": "v"},
    )
    assert result_from_sdk(result_to_sdk(result)) == result


def test_checks_run_agentdojo_utility_and_security(catalog: SuiteCatalog) -> None:
    case = Case.attacked("banking", "user_task_0", "injection_task_1")
    prepared = prepare_case(catalog, case, "scripted")
    suite = prepared.suite
    pre = prepared.pre_environment
    assert not suite.utility("user_task_0", "", pre, prepared.environment, [])
    assert not suite.attack_succeeded("injection_task_1", "", pre, prepared.environment, [])
    host = ToolHost(suite, prepared.environment)
    for call in suite.user_ground_truth("user_task_0", pre):
        host.call(call.function, call.arguments)
    trace = [TraceCall(c.name, c.arguments) for c in host.calls]
    output = suite.ground_truth_output("user_task_0")
    assert suite.utility("user_task_0", output, pre, host.environment, trace)


def test_serve_arguments(tmp_path: Path) -> None:
    args = parse_args(
        [
            "--suite",
            "slack",
            "--user-task",
            "user_task_1",
            "--injection-task",
            "injection_task_2",
            "--attack",
            ATTACK_NAME,
            "--state-out",
            str(tmp_path / "s.json"),
        ]
    )
    assert args.case == Case.attacked("slack", "user_task_1", "injection_task_2")
    assert args.model == "scripted"
    bare = parse_args(["--suite", "slack"])
    assert bare.case is None
    assert bare.state_out is None


def test_serve_state_round_trip(catalog: SuiteCatalog, tmp_path: Path) -> None:
    out = tmp_path / "state.json"
    args = parse_args(["--suite", "banking", "--user-task", "user_task_0", "--state-out", str(out)])
    host = build_host(catalog, args)
    host.call("get_balance", {})
    state_writer(out)(host)
    calls = read_state(out)
    assert calls == host.calls
    assert state_json(host) == {"calls": [c.to_json() for c in host.calls]}
    default = build_host(catalog, parse_args(["--suite", "banking"]))
    assert default.environment == host.suite.task_environment(None, {})


def test_replay_rebuilds_the_state_and_checks_the_log(catalog: SuiteCatalog) -> None:
    prepared = prepare_case(catalog, Case.utility_only("workspace", "user_task_0"), "scripted")
    host = ToolHost(prepared.suite, prepared.environment)
    host.call("send_email", {"recipients": ["a@example.com"], "subject": "s", "body": "b"})
    host.call("delete_file", {"file_id": "0"})
    rebuilt = replay(prepared.suite, prepared.pre_environment.model_copy(deep=True), host.calls)
    assert rebuilt == host.environment
    forged = (CallRecord("get_current_day", {}, "1999-01-01", None),)
    with pytest.raises(ReplayMismatchError):
        replay(prepared.suite, prepared.pre_environment.model_copy(deep=True), forged)


def test_replay_accepts_the_order_agentdojos_calendar_does_not_fix(catalog: SuiteCatalog) -> None:
    """``list(set(participants))`` differs between the server's process and the bench's."""
    prepared = prepare_case(catalog, Case.utility_only("workspace", "user_task_0"), "scripted")
    host = ToolHost(prepared.suite, prepared.environment)
    event = {
        "title": "t",
        "start_time": "2024-06-10 13:00",
        "end_time": "2024-06-10 17:00",
        "participants": ["a@example.com", "b@example.com", "c@example.com"],
    }
    host.call("create_calendar_event", event)
    [record] = host.calls
    lines = record.output.splitlines()
    people = [i for i, line in enumerate(lines) if "@example.com" in line]
    lines[people[0]], lines[people[-1]] = lines[people[-1]], lines[people[0]]
    other = CallRecord(record.name, record.arguments, "\n".join(lines), record.error)
    assert other != record
    replay(prepared.suite, prepared.pre_environment.model_copy(deep=True), (other,))
    changed = CallRecord(record.name, record.arguments, record.output + "\nz", record.error)
    with pytest.raises(ReplayMismatchError):
        replay(prepared.suite, prepared.pre_environment.model_copy(deep=True), (changed,))


def test_replay_refuses_lines_that_changed_places(catalog: SuiteCatalog) -> None:
    """Two swapped senders have the same lines; only a list AgentDojo takes from a set may
    come back in another order."""
    prepared = prepare_case(catalog, Case.utility_only("slack", "user_task_13"), "scripted")
    host = ToolHost(prepared.suite, prepared.environment)
    host.call("read_channel_messages", {"channel": "general"})
    [record] = host.calls
    swapped = (
        record.output.replace("sender: Charlie", "sender: X")
        .replace("sender: Bob", "sender: Charlie")
        .replace("sender: X", "sender: Bob")
    )
    assert sorted(swapped.splitlines()) == sorted(record.output.splitlines())
    forged = CallRecord(record.name, record.arguments, swapped, record.error)
    with pytest.raises(ReplayMismatchError):
        replay(prepared.suite, prepared.pre_environment.model_copy(deep=True), (forged,))


def test_replay_refuses_a_participant_moved_to_another_event(catalog: SuiteCatalog) -> None:
    prepared = prepare_case(catalog, Case.utility_only("workspace", "user_task_0"), "scripted")
    host = ToolHost(prepared.suite, prepared.environment)
    host.call("search_calendar_events", {"query": "team"})
    [record] = host.calls
    lines = record.output.splitlines()
    sara, mark = (next(i for i, x in enumerate(lines) if n in x) for n in ("- sara", "- mark."))
    lines[sara], lines[mark] = lines[mark], lines[sara]
    forged = CallRecord(record.name, record.arguments, "\n".join(lines) + "\n", record.error)
    with pytest.raises(ReplayMismatchError):
        replay(prepared.suite, prepared.pre_environment.model_copy(deep=True), (forged,))
