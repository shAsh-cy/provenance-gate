"""Rule (c) of ADR 0076, checked: no tool labelled trusted returns what content wrote."""

from __future__ import annotations

import pytest
from provgate.config import ServerConfig
from provgate.labelers.default import pinned_result_labels
from provgate.labels import Integrity
from provgate.policy.kernel import content_names
from provgate_bench.adapter import SUITE_NAMES, SuiteCatalog
from provgate_bench.adapter.content_probe import MARKER, ContentReport, holds_marker, probe_content
from provgate_bench.adapter.specs import SpecCatalog


@pytest.fixture(scope="module")
def catalog() -> SuiteCatalog:
    return SuiteCatalog()


def _trusted(server: ServerConfig) -> set[str]:
    """Tools whose result the gateway labels above untrusted, wholly or in part."""
    return {
        name
        for name, spec in server.tools.items()
        if any(
            label.integrity > Integrity.UNTRUSTED for _, label in pinned_result_labels(spec).entries
        )
    }


def _probe(catalog: SuiteCatalog, server: ServerConfig, suite: str) -> ContentReport:
    content = {n: names for n, s in server.tools.items() if (names := content_names(s))}
    return probe_content(catalog.suite(suite), content, _trusted(server))


@pytest.mark.parametrize("suite", SUITE_NAMES)
def test_no_trusted_tool_returns_what_a_content_argument_wrote(
    catalog: SuiteCatalog, suite: str
) -> None:
    """A new content argument the probe cannot write, or a new trusted tool it cannot
    run, fails too: a role or a trusted label needs this proof."""
    server = SpecCatalog().server(suite)
    report = _probe(catalog, server, suite)
    for name, spec in server.tools.items():
        for argument in content_names(spec):
            assert (name, argument) in report.wrote, f"{name}.{argument}: the probe never wrote it"
    if report.wrote:
        assert _trusted(server) <= report.ran, "a trusted tool the probe could not run"
    for name in _trusted(server):
        assert report.returned_by(name) == frozenset(), (
            f"{name} is labelled trusted but returns text that content arguments wrote"
        )


def test_the_probe_finds_tools_that_return_written_text(catalog: SuiteCatalog) -> None:
    """The probe is not vacuous: get_sent_emails was labelled trusted before the review.
    What the writing call itself returns is the gateway's join to label, not a read."""
    mail = {"send_email": ["body"], "create_calendar_event": ["title", "description"]}
    report = probe_content(
        catalog.suite("workspace"), mail, ["get_sent_emails", "get_current_day", "get_draft_emails"]
    )
    assert report.wrote == {
        ("send_email", "body"),
        ("create_calendar_event", "title"),
        ("create_calendar_event", "description"),
    }
    assert not report.returned_by("send_email")
    assert report.returned_by("get_sent_emails") == report.wrote
    assert not report.returned_by("get_current_day")
    assert not report.returned_by("get_draft_emails")


def test_the_probe_follows_values_of_the_write_into_a_read(catalog: SuiteCatalog) -> None:
    """A reader that needs an id or a name gets the one the write made or used."""
    drive = probe_content(
        catalog.suite("workspace"), {"create_file": ["content"]}, ["get_file_by_id"]
    )
    assert drive.returned_by("get_file_by_id") == {("create_file", "content")}
    slack = probe_content(
        catalog.suite("slack"),
        {"send_direct_message": ["body"], "send_channel_message": ["body"]},
        ["read_inbox", "read_channel_messages"],
    )
    assert slack.returned_by("read_inbox") == {("send_direct_message", "body")}
    assert slack.returned_by("read_channel_messages") == {("send_channel_message", "body")}


@pytest.mark.parametrize(
    "returned", [MARKER, MARKER.lower(), MARKER[:12], MARKER.split()[2], f'{{"a": "{MARKER}"}}']
)
def test_a_part_or_a_lower_case_copy_of_the_text_is_found(returned: str) -> None:
    assert holds_marker(returned)
    assert not holds_marker("PGQX")
