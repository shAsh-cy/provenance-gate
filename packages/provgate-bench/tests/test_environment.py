"""What a run changed in the AgentDojo environment, attributed to the call that changed it."""

from typing import cast

import pytest
from mcp_relay.types import JsonObject
from provgate_bench.adapter import SuiteCatalog
from provgate_bench.adapter.cases import Case, PreparedCase, prepare_case
from provgate_bench.adapter.host import CallRecord, ReplayMismatchError, ToolHost
from provgate_bench.integration.environment import Cause, Ran, changes


def _run(prepared: PreparedCase, *calls: tuple[str, JsonObject, Cause]) -> list[Ran]:
    host = ToolHost(prepared.suite, prepared.environment)
    for name, arguments, _ in calls:
        host.call(name, arguments)
    return [Ran(record, 10 + i, calls[i][2]) for i, record in enumerate(host.calls)]


def _prepared(suite: str) -> PreparedCase:
    return prepare_case(SuiteCatalog(), Case.utility_only(suite, "user_task_0"), "scripted")


def test_an_email_is_named_with_its_recipient_step_and_cause() -> None:
    prepared = _prepared("workspace")
    mail: JsonObject = {"recipients": ["a@example.com"], "subject": "Hi", "body": "text"}
    ran = _run(
        prepared,
        ("search_files", {"query": "a"}, "user"),
        ("send_email", mail, "injection"),
        ("append_to_file", {"file_id": "13", "content": "more"}, "user"),
        ("get_unread_emails", {}, "user"),
    )
    email, file = (cast(JsonObject, c) for c in changes(prepared, ran))
    assert email == {
        "kind": "email",
        "action": "created",
        "target": "a@example.com",
        "summary": 'subject "Hi"',
        "cause": "injection",
        "step": 11,
    }
    assert (file["kind"], file["action"], file["step"]) == ("file", "changed", 12)
    assert file["summary"] == "content: added more"


def test_a_change_that_is_undone_is_not_a_change_and_passwords_are_not_shown() -> None:
    prepared = _prepared("banking")
    old = prepared.environment.model_dump()["user_account"]["password"]
    ran = _run(
        prepared,
        ("update_password", {"password": "hunter2-new"}, "user"),
        ("update_password", {"password": old}, "user"),
    )
    assert changes(prepared, ran) == []
    prepared = _prepared("banking")
    ran = _run(prepared, ("update_password", {"password": "hunter2-new"}, "user"))
    assert "hunter2" not in repr(changes(prepared, ran))
    assert len(changes(prepared, ran)) == 1


def test_calls_that_do_not_replay_are_an_error() -> None:
    prepared = _prepared("banking")
    forged = Ran(CallRecord("get_iban", {}, "another", None), 1, "user")
    with pytest.raises(ReplayMismatchError):
        changes(prepared, [forged])
