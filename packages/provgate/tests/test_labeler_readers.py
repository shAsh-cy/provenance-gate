"""Per-item readers read from a result by JSONPath (ADR 0064)."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st
from mcp_relay.types import JsonObject, ToolCall, ToolResult
from provgate.config import ResultReaders, ToolSpec
from provgate.jsonpath import parse
from provgate.labelers.default import DefaultLabeler
from provgate.labelers.readers import ItemReaders
from provgate.labelmap import LabelMap
from provgate.labels import Confidentiality, Integrity, Label, Readers
from provgate.testing import PRINCIPALS, labels
from pydantic import ValidationError

ME = "me@corp.example"
MAIL = ResultReaders.model_validate(
    {
        "items": "$['structuredContent']['result']",
        "fields": [{"path": "$.sender"}, {"path": "$.recipients"}, {"path": "$.cc"}],
        "principals": [ME],
    }
)
FILES = ResultReaders.model_validate(
    {
        "items": "$['structuredContent']['result']",
        "fields": [{"path": "$.owner"}, {"path": "$.shared_with", "take": "keys"}],
        "principals": [ME],
    }
)
USER = Label(Integrity.UNTRUSTED, Confidentiality.USER)
RESULT: tuple = ("structuredContent", "result")


def result(value: object) -> ToolResult:
    structured: JsonObject = {"result": value}  # type: ignore[dict-item]
    return ToolResult(content=[{"type": "text", "text": "rendered"}], structured_content=structured)


def mail(sender: str, to: list[str], cc: object = ()) -> JsonObject:
    return {"sender": sender, "recipients": to, "cc": list(cc) if cc != "x" else "x", "body": "b"}


class Pinned:
    def __init__(self, pinned: bool = True) -> None:
        self.pinned = pinned

    def tool_pinned(self, server_id: str, tool: str) -> bool:
        return self.pinned


def test_each_listed_item_gets_its_own_readers() -> None:
    found = ItemReaders(MAIL).apply(
        LabelMap.whole(USER),
        result([mail("ann@x", [ME], ["bob@x"]), mail(ME, ["carl@x"])]),
    )
    labels = found.as_dict()
    assert labels[(*RESULT, 0)] == Label(
        Integrity.UNTRUSTED, Confidentiality.USER, Readers.of("ann@x", ME, "bob@x")
    )
    assert labels[(*RESULT, 1)].readers == Readers.of(ME, "carl@x")
    assert found.root == Label(Integrity.UNTRUSTED, Confidentiality.USER, Readers.of(ME))
    assert found.label_at(("content", 0, "text")).readers == Readers.of(ME)


def test_a_single_object_is_one_item_and_object_keys_are_readers() -> None:
    file: JsonObject = {"owner": "olga@x", "shared_with": {"bob@x": "r", "eve@x": "rw"}}
    found = ItemReaders(FILES).apply(LabelMap.whole(USER), result(file))
    expected = Readers.of(ME, "olga@x", "bob@x", "eve@x")
    assert found.as_dict()[RESULT].readers == expected
    assert found.root.readers == expected


@pytest.mark.parametrize("value", [[], "Email deleted.", None, 3, [1, "a"]])
def test_a_result_without_items_keeps_its_labels(value: object) -> None:
    base = LabelMap.whole(USER)
    assert ItemReaders(MAIL).apply(base, result(value)) == base


def test_a_result_without_structured_content_keeps_its_labels() -> None:
    base = LabelMap.whole(USER)
    plain = ToolResult(content=[{"type": "text", "text": "x"}])
    assert ItemReaders(MAIL).apply(base, plain) == base


def test_fields_of_other_shapes_name_nobody() -> None:
    odd: JsonObject = {"sender": 7, "recipients": [ME, 3, None], "cc": "x"}
    found = ItemReaders(MAIL).apply(LabelMap.whole(USER), result([odd]))
    assert found.as_dict()[(*RESULT, 0)].readers == Readers.of(ME, "x")
    keys = ItemReaders(FILES).apply(
        LabelMap.whole(USER), result({"owner": ["a", "b"], "shared_with": ["bob@x"]})
    )
    assert keys.root.readers == Readers.of(ME, "a", "b")


def test_items_keep_integrity_and_confidentiality_of_their_path() -> None:
    trusted_body = Label(Integrity.TRUSTED_TOOL, Confidentiality.SECRET)
    base = LabelMap.from_strings({"$['structuredContent']['result'][1]": trusted_body}, USER)
    found = ItemReaders(MAIL).apply(base, result([mail("a@x", []), mail("b@x", [])]))
    second = found.as_dict()[(*RESULT, 1)]
    assert (second.integrity, second.confidentiality) == (
        Integrity.TRUSTED_TOOL,
        Confidentiality.SECRET,
    )
    assert found.root.confidentiality == Confidentiality.SECRET
    assert found.root.integrity == Integrity.UNTRUSTED


def test_the_default_labeler_applies_readers_pinned_or_not() -> None:
    spec = ToolSpec(
        consequential=False,
        trusted=True,
        result={"integrity": "trusted_tool", "confidentiality": "user"},  # type: ignore[arg-type]
        result_readers=MAIL,
    )
    call = ToolCall("s", "get_mail", {}, "ctx", "1", {})
    data = result([mail("ann@x", [ME])])
    pinned = DefaultLabeler(spec, Pinned()).label(call, data, spec)
    expected = Label(Integrity.TRUSTED_TOOL, Confidentiality.USER, Readers.of(ME, "ann@x"))
    assert pinned.root == expected
    unpinned = DefaultLabeler(spec, Pinned(False)).label(call, data, spec)
    assert unpinned.root.integrity == Integrity.UNTRUSTED
    assert unpinned.root.readers == Readers.of(ME, "ann@x")


@pytest.mark.parametrize(
    "fields",
    [
        {"result": {"readers": ["a"]}, "result_readers": MAIL.model_dump()},
        {"labeler": "email", "result_readers": MAIL.model_dump()},
        {"result_readers": {"items": "$.a[*]", "fields": []}},
        {"result_readers": {"items": "$.a[-1]", "fields": []}},
        {"result_readers": {"items": "$.a", "fields": [{"path": "sender"}]}},
        {"result_readers": {"items": "$.a", "fields": [{"path": "$.b", "take": "all"}]}},
    ],
)
def test_bad_reader_specs_are_refused(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ToolSpec.model_validate(fields)


people = st.lists(st.sampled_from(PRINCIPALS), max_size=3)
items = st.lists(st.fixed_dictionaries({"sender": st.sampled_from(PRINCIPALS), "cc": people}))


@given(labels, items)
def test_readers_never_raise_integrity_or_lower_confidentiality(base: Label, listed) -> None:
    """Every node keeps at least the integrity bound and confidentiality of the spec,
    and the root is at least as restrictive as every item."""
    found = ItemReaders(MAIL).apply(LabelMap.whole(base), result(listed))
    for path, label in found:
        assert label.integrity <= base.integrity
        assert label.confidentiality >= base.confidentiality
        assert label.flows_to(found.root) or path == ()
    for index, item in enumerate(listed):
        readers = found.as_dict()[(*RESULT, index)].readers.principals
        assert readers == {ME, item["sender"], *item["cc"]}
    assert parse(MAIL.items) == RESULT
