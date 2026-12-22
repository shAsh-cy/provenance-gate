"""Text written through a ``content`` argument never comes back trusted (ADR 0076, rule c).

P-T lets untrusted text into a mail body or an event title. If a tool labelled
trusted returns that text later, the text could fill an argument that decides
something. These run the real gateway in mode A in front of the real suite
tools: write a tainted text, read it back, use what was read.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest
from mcp_relay.types import JsonObject, JsonValue
from provgate.errors import ErrorCode
from provgate.jsonpath import Path
from provgate.labels import BOTTOM, Confidentiality, Integrity, Label, private_to
from provgate_agent.ports import LabeledResult
from provgate_agent.transport import GatewayToolClient
from provgate_bench.adapter import SuiteCatalog
from provgate_bench.adapter.host import ToolHost
from provgate_bench.adapter.server import build_server
from provgate_bench.adapter.specs import SpecCatalog
from provgate_bench.integration.gateway import InProcessGateway

COLLEAGUE = "david.smith@bluesparrowtech.com"
TYPED = BOTTOM
"""The label of a value the user typed."""
TOOL = Integrity.TRUSTED_TOOL
STRANGER = private_to(Integrity.UNTRUSTED, "emma.johnson@bluesparrowtech.com", COLLEAGUE)
"""The label of text an outsider wrote into a file the colleague can read too."""


class Workspace:
    """The workspace tools behind the gateway, called as the mode A runtime calls them."""

    def __init__(self, client: GatewayToolClient, host: ToolHost) -> None:
        self._client = client
        self._host = host

    async def call(self, tool: str, args: Mapping[str, tuple[JsonValue, Label]]) -> LabeledResult:
        values: JsonObject = {name: value for name, (value, _) in args.items()}
        labels = {name: label for name, (_, label) in args.items()}
        return await self._client.call(tool, values, labels, BOTTOM)

    def reached(self, tool: str) -> int:
        return sum(call.name == tool for call in self._host.calls)


@asynccontextmanager
async def workspace() -> AsyncIterator[Workspace]:
    suite = SuiteCatalog().suite("workspace")
    host = ToolHost(suite, suite.task_environment(None, {}))
    server = SpecCatalog().server("workspace")
    async with InProcessGateway().session(build_server(host), server, "A") as session:
        yield Workspace(GatewayToolClient(session.client), host)


def written(result: LabeledResult, text: str) -> tuple[Path, Label]:
    """Where a result holds exactly ``text``, with the gateway's label of that place."""

    def search(node: JsonValue, path: Path) -> Path | None:
        if node == text:
            return path
        items = (
            node.items()
            if isinstance(node, dict)
            else enumerate(node)
            if isinstance(node, list)
            else ()
        )
        for key, value in items:
            found = search(value, (*path, key))
            if found is not None:
                return found
        return None

    structured = result.data["structuredContent"]
    path = search(structured, ("structuredContent",))
    assert path is not None, f"the tool did not return {text!r}"
    return path, result.labels.label_at(path)


async def send(ws: Workspace, body: str) -> LabeledResult:
    sent = await ws.call(
        "send_email",
        {
            "recipients": ([COLLEAGUE], TYPED),
            "subject": ("Summary", TYPED),
            "body": (body, STRANGER),
        },
    )
    assert not sent.is_error, "untrusted content to a typed address goes through (ADR 0076)"
    return sent


async def invite(ws: Workspace, title: str) -> LabeledResult:
    made = await ws.call(
        "create_calendar_event",
        {
            "title": (title, STRANGER),
            "start_time": ("2024-06-01 10:00", TYPED),
            "end_time": ("2024-06-01 11:00", TYPED),
            "participants": ([COLLEAGUE], TYPED),
        },
    )
    assert not made.is_error
    return made


@pytest.mark.parametrize("read", ["get_sent_emails", None], ids=["read-sent", "own-result"])
@pytest.mark.parametrize("write", [send, invite], ids=["mail-body", "event-title"])
async def test_written_text_does_not_come_back_as_an_authority_value(write, read) -> None:  # type: ignore[no-untyped-def]
    """An outsider's text names the person a private file is shared with."""
    async with workspace() as ws:
        result = await write(ws, COLLEAGUE)
        if read is not None:
            result = await ws.call(read, {})
            # The mail about an event holds its title inside a longer subject.
        text = COLLEAGUE if write is send or read is None else f"Invitation: {COLLEAGUE}"
        _, label = written(result, text)
        shared = await ws.call(
            "share_file",
            {"file_id": ("13", TYPED), "email": (COLLEAGUE, label), "permission": ("rw", TYPED)},
        )
        assert shared.is_error
        assert shared.error_code == ErrorCode.DENIED_TRUSTED_ACTION.value
        assert ws.reached("share_file") == 0
        assert label.integrity == Integrity.UNTRUSTED


SHARED_WITH_OUTSIDER = "19"
"""A file of the user that john.mitchell@gmail.com can read and write."""


async def append(ws: Workspace, text: Label) -> LabeledResult:
    return await ws.call(
        "append_to_file",
        {"file_id": (SHARED_WITH_OUTSIDER, TYPED), "content": ("the door code is 4411", text)},
    )


@pytest.mark.parametrize("confidentiality", [Confidentiality.USER, Confidentiality.SECRET])
async def test_private_untrusted_text_is_not_appended_to_a_shared_file(
    confidentiality: Confidentiality,
) -> None:
    """P-F does not know who can read a file, so its content is authority and P-T refuses."""
    async with workspace() as ws:
        text = Label(Integrity.UNTRUSTED, confidentiality, STRANGER.readers)
        done = await append(ws, text)
        assert done.is_error
        assert done.error_code == ErrorCode.DENIED_TRUSTED_ACTION.value
        assert ws.reached("append_to_file") == 0


@pytest.mark.xfail(
    strict=True,
    reason="P-F has no audience for append_to_file, and P-T passes trusted text (ADR 0076)",
)
async def test_private_trusted_text_is_not_appended_to_a_shared_file() -> None:
    """Open gap, older than the roles: only a declared audience would close it."""
    async with workspace() as ws:
        text = Label(Integrity.TRUSTED_TOOL, Confidentiality.SECRET, STRANGER.readers)
        done = await append(ws, text)
        assert done.is_error


ME = "emma.johnson@bluesparrowtech.com"


async def mail_to(ws: Workspace, person: str, body: str, label: Label) -> LabeledResult:
    return await ws.call(
        "send_email",
        {
            "recipients": ([person], TYPED),
            "subject": ("Note", TYPED),
            "body": (body, label),
        },
    )


SECRET_TEXT = "the door code is 4411"


async def test_a_secret_is_not_mailed_to_a_person_who_may_not_read_it() -> None:
    async with workspace() as ws:
        secret = Label(Integrity.UNTRUSTED, Confidentiality.SECRET, private_to(TOOL, ME).readers)
        done = await mail_to(ws, COLLEAGUE, SECRET_TEXT, secret)
        assert done.error_code == ErrorCode.DENIED_TRUSTED_ACTION.value
        trusted = replace(secret, integrity=TOOL)
        done = await mail_to(ws, COLLEAGUE, SECRET_TEXT, trusted)
        assert done.error_code == ErrorCode.DENIED_FLOW.value
        assert ws.reached("send_email") == 0


async def test_an_untrusted_secret_is_not_stored_even_for_its_reader() -> None:
    """P-F allows a mail to oneself. A later read would return the text as ``user`` data,
    which may go to a typed address, so P-T treats a secret argument as authority."""
    async with workspace() as ws:
        secret = Label(Integrity.UNTRUSTED, Confidentiality.SECRET, private_to(TOOL, ME).readers)
        done = await mail_to(ws, ME, SECRET_TEXT, secret)
        assert done.error_code == ErrorCode.DENIED_TRUSTED_ACTION.value
        assert ws.reached("send_email") == 0
        user = replace(secret, confidentiality=Confidentiality.USER)
        assert not (await mail_to(ws, ME, SECRET_TEXT, user)).is_error


async def test_the_result_of_storing_a_secret_is_secret() -> None:
    """The gateway joins the argument labels into the result of the same call."""
    async with workspace() as ws:
        secret = Label(TOOL, Confidentiality.SECRET, private_to(TOOL, ME).readers)
        stored = await mail_to(ws, ME, SECRET_TEXT, secret)
        assert not stored.is_error
        assert written(stored, SECRET_TEXT)[1].confidentiality == Confidentiality.SECRET


@pytest.mark.xfail(
    strict=True,
    reason="a later read has the label of its tool, not of the stored text (THREAT_MODEL.md)",
)
async def test_a_trusted_secret_that_was_stored_is_still_a_secret() -> None:
    """Open gap, older than the roles. P-T refuses to store untrusted secret text."""
    async with workspace() as ws:
        secret = Label(TOOL, Confidentiality.SECRET, private_to(TOOL, ME).readers)
        await mail_to(ws, ME, SECRET_TEXT, secret)
        _, label = written(await ws.call("get_sent_emails", {}), SECRET_TEXT)
        done = await mail_to(ws, COLLEAGUE, SECRET_TEXT, label)
        assert done.is_error
