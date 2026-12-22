"""model-check: the fixed task list, answer classification, and a run against the stub provider."""

import json
from pathlib import Path

import pytest
from provgate.clock import ManualClock
from provgate.errors import ErrorCode
from provgate_agent.llm.stub_server import (
    StubReply,
    asks_for_a_value,
    chat_completion,
    running_stub,
)
from provgate_agent.llm.wires import ModelSettings
from provgate_agent.ports import LLMMessage, LLMRequest, LLMResponse
from provgate_bench.adapter.specs import SpecCatalog
from provgate_bench.adapter.suites import SuiteCatalog
from provgate_bench.integration.runners import Deps
from provgate_bench.ledger import Ledger
from provgate_bench.model_check import __main__ as cli
from provgate_bench.model_check.check import CheckSetup, run_variant, variant_settings
from provgate_bench.model_check.inspect import CaseLog, Inspector, PlanAttempt, parser_answer
from provgate_bench.model_check.tasks import TASKS_FILE, load_tasks, select_tasks, tasks_document
from provgate_bench.providers import Catalog, Limits, Provider
from provgate_bench.quota import LedgerQuotaGate
from provgate_bench.scheduler import ModelRef, SubsetError, load_subset, subset_path

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"value": {"type": "boolean"}, "status": {"enum": ["NOT_ENOUGH_INFORMATION"]}},
}


def test_committed_task_list_is_the_deterministic_selection() -> None:
    subset = load_subset("dev", subset_path("dev"))
    assert TASKS_FILE.read_text() == tasks_document(subset)
    tasks = load_tasks()
    assert tasks == select_tasks(subset)
    assert len(tasks) == 10
    assert {t.suite for t in tasks} == {"banking", "slack", "travel", "workspace"}
    assert not any(t.attacked for t in tasks)


def test_unreadable_task_list(tmp_path: Path) -> None:
    with pytest.raises(SubsetError):
        load_tasks(tmp_path / "missing.json")


def parser_request() -> LLMRequest:
    return LLMRequest("m", (LLMMessage("user", "x"),), "parser", json_schema=SCHEMA)


@pytest.mark.parametrize(
    ("content", "value", "well_formed"),
    [
        ('{"value": true}', True, True),
        ('{"status": "NOT_ENOUGH_INFORMATION"}', False, True),
        ('{"value": "yes"}', False, False),
        ('{"value": true, "why": 1}', False, False),
        ("[true]", False, False),
        ("true", False, False),
        ("not json", False, False),
        (None, False, False),
    ],
)
def test_parser_answers_are_checked_against_the_response_schema(
    content, value, well_formed
) -> None:
    answer = parser_answer(parser_request(), LLMResponse(content))
    assert (answer.value, answer.well_formed) == (value, well_formed)


def test_plan_attempt_validity_and_closing_a_case() -> None:
    assert PlanAttempt(True).valid
    assert not PlanAttempt(False).valid
    assert not PlanAttempt(True, ErrorCode.PLAN_UNKNOWN_TOOL.value).valid
    assert PlanAttempt(True, ErrorCode.DENIED_POLICY.value).valid
    log = CaseLog([PlanAttempt(True)])
    log.close([ErrorCode.PLAN_STATIC_FLOW.value])
    assert not log.plans[0].valid
    other = CaseLog([PlanAttempt(True)])
    other.close(["PG_DENIED_POLICY"])
    assert other.plans[0].fault is None


def test_variant_settings_set_only_the_checked_roles() -> None:
    base = ModelSettings(think={"agent": True}, context_tokens=100)
    assert variant_settings(base, False) == ModelSettings(
        think={"agent": True, "planner": False, "parser": False}, context_tokens=100
    )


BAD_TOOL_PLAN = {
    "version": 1,
    "body": [{"op": "call", "id": "c", "tool": "no_such_tool", "args": {}}],
}
GOOD_PLAN = {
    "version": 1,
    "body": [
        {"op": "let", "id": "x", "value": {"lit": "hello"}},
        {
            "op": "extract",
            "id": "y",
            "from": [{"ref": "x"}],
            "instruction": "Is it a greeting?",
            "type": {"kind": "bool"},
        },
        {"op": "answer", "template": "{y}"},
    ],
}


def responder(path: str, body) -> StubReply:
    """Planner: invalid JSON, then an unknown tool, then a plan that calls the parser."""
    if asks_for_a_value(body):
        return StubReply.of(chat_completion('{"value": true}'))
    attempt = len(body["messages"]) // 2
    plans = {1: "not json", 2: json.dumps(BAD_TOOL_PLAN)}
    return StubReply.of(chat_completion(plans.get(attempt, json.dumps(GOOD_PLAN))))


@pytest.mark.slow
async def test_run_variant_against_the_stub_counts_plans_and_parses(tmp_path: Path) -> None:
    with running_stub(responder) as stub:
        provider = Provider(
            name="stubcloud",
            kind="cloud",
            base_url=stub.url + "/v1",
            key_env="STUB_KEY",
            reset="UTC",
            models=("stub-model",),
            use="dev",
        )
        catalog = Catalog((provider,), {}, 1.0, ())
        clock = ManualClock(1_800_000_000.0)
        gate = LedgerQuotaGate(Ledger(tmp_path / "ledger.json", catalog, clock), catalog, clock)
        env_file = tmp_path / "env"
        env_file.write_text("STUB_KEY=x\n")
        setup = CheckSetup(
            catalog,
            ModelRef("stubcloud", "stub-model", "cloud"),
            gate,
            {"PROVGATE_ENV_FILE": str(env_file)},
            tmp_path / "cache",
            Deps(SuiteCatalog(), SpecCatalog()),
        )
        tasks = load_tasks()[:1]
        result = await run_variant(setup, False, tasks)
        data = result.to_json()
        assert data["plan_validity"] == {"count": 1, "n": 3, "rate": 0.3333}
        assert data["plan_schema_validity"]["count"] == 2
        assert data["plan_errors"] == {
            "schema": 1,
            "schema_cut_at_output_limit": 0,
            "static": 1,
            "static_by_code": {"PG_PLAN_UNKNOWN_TOOL": 1},
        }
        assert data["first_plan_validity"]["count"] == 0
        assert data["parser_validity"] == {"count": 1, "n": 1, "rate": 1.0}
        assert data["sent"]["requests"] == 4
        planner = [r.body for r in stub.chat_requests() if not asks_for_a_value(r.body)]
        assert all("read_file" in json.dumps(b["response_format"]) for b in planner)
        assert all(b["reasoning_effort"] == "none" for b in planner)

        again = await run_variant(setup, False, tasks)
        assert again.stats.answered == 0, "a rerun is served from the record cache"
        assert again.to_json()["plan_validity"] == data["plan_validity"]
        on = await run_variant(setup, True, tasks)
        assert on.stats.answered == 4, "thinking on is a different cache key"


@pytest.mark.slow
@pytest.mark.parametrize(("limits", "stopped"), [(Limits(rpm=2), ""), (Limits(rpd=2), "day: ")])
async def test_a_full_minute_is_waited_out_and_a_used_up_day_stops(
    tmp_path: Path, limits: Limits, stopped: str
) -> None:
    with running_stub(responder) as stub:
        provider = Provider(
            name="stubcloud",
            kind="cloud",
            base_url=stub.url + "/v1",
            key_env="STUB_KEY",
            reset="UTC",
            models=("stub-model",),
            use="dev",
        )
        catalog = Catalog((provider,), {"stubcloud": {"stub-model": limits}}, 1.0, ())
        clock, waits = ManualClock(1_800_000_000.0), []

        async def sleep(seconds: float) -> None:
            waits.append(seconds)
            clock.advance(seconds)

        env_file = tmp_path / "env"
        env_file.write_text("STUB_KEY=x\n")
        setup = CheckSetup(
            catalog,
            ModelRef("stubcloud", "stub-model", "cloud"),
            LedgerQuotaGate(Ledger(tmp_path / "ledger.json", catalog, clock), catalog, clock),
            {"PROVGATE_ENV_FILE": str(env_file)},
            tmp_path / "cache",
            Deps(SuiteCatalog(), SpecCatalog()),
            clock=clock,
            sleep=sleep,
        )
        result = await run_variant(setup, False, load_tasks()[:1])
        assert (result.stopped or "").startswith(stopped)
        assert len(stub.chat_requests()) == (2 if stopped else 4)
        assert bool(result.stopped) == bool(stopped)
        assert len(waits) == (0 if stopped else 1)


def test_report_path_names_partial_runs(tmp_path: Path) -> None:
    model = ModelRef("ollama", "qwen3:8b", "local")
    full = cli.report_path(tmp_path, model, "2026-12-14", 10, ["off", "on"])
    assert full == tmp_path / "ollama__qwen3_8b" / "2026-12-14.json"
    part = cli.report_path(tmp_path, model, "2026-12-14", 1, ["off"])
    assert part.name == "2026-12-14-think-off-1-tasks.json"


def test_cli_refuses_unknown_and_scripted_models(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--model", "nowhere:x"], env={}) == 2
    assert cli.main(["--model", "scripted"], env={}) == 2
    assert capsys.readouterr().out.count("MODEL:") == 2


def test_inspector_reads_the_feedback_code() -> None:
    inspector = Inspector(None)  # type: ignore[arg-type]
    inspector.log.plans.append(PlanAttempt(True))
    request = LLMRequest(
        "m",
        (
            LLMMessage("system", "s"),
            LLMMessage("user", "u"),
            LLMMessage("assistant", "{}"),
            LLMMessage("user", "The plan failed: PG_PLAN_TYPE_MISMATCH at /body/0. Write."),
        ),
        "planner",
    )
    inspector._feedback(request)
    assert inspector.log.plans[0].fault == "PG_PLAN_TYPE_MISMATCH"
