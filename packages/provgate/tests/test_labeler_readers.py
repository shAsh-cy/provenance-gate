"""Per-item readers read from a result by JSONPath (ADR 0064)."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st
from mcp_relay.types import JsonObject, ToolCall, ToolResult
from provgate.config import RecipientArg, ResultReaders, ToolSpec
from provgate.jsonpath import parse
from provgate.labelers.default import DefaultLabeler
from provgate.labelers.readers import ItemReaders
from provgate.labelmap import LabelMap
from provgate.labels import BOTTOM, Confidentiality, Integrity, Label, Readers
from provgate.policy.kernel import UNPARSED_RECIPIENT, Kernel, compile_sink, extract_recipients
from provgate.ports import ArgLabel, PolicyRequest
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
        readers = found.as_dict()[(*RESULT, index)].readers
        if base.confidentiality == Confidentiality.SECRET:
            assert readers == base.readers, "secret items keep their readers"
        else:
            assert readers.principals == {ME, item["sender"], *item["cc"]}
    assert parse(MAIL.items) == RESULT


def test_an_item_the_spec_marks_secret_keeps_its_readers() -> None:
    """Secret data is never declassified (ADR 0063), so a secret item does not
    become readable by the parties it names; a user item next to it does."""
    secret = Label(Integrity.TRUSTED_TOOL, Confidentiality.SECRET, Readers(frozenset()))
    base = LabelMap.from_strings({"$['structuredContent']['result'][0]": secret}, USER)
    found = ItemReaders(MAIL).apply(base, result([mail("ann@x", ["mallory@x"]), mail("b@x", [])]))
    assert found.as_dict()[(*RESULT, 0)] == secret
    assert not found.label_at((*RESULT, 0, "body")).readable_by("mallory@x")
    assert found.as_dict()[(*RESULT, 1)].readers == Readers.of(ME, "b@x")
    assert not found.root.readable_by("mallory@x")


def test_a_plain_value_next_to_an_object_item_is_not_widened() -> None:
    """A string in the list is labelled by the spec (no reader named); the root and the
    text rendering include it, so the parties of the object item cannot read them."""
    found = ItemReaders(MAIL).apply(
        LabelMap.whole(USER), result([mail("mallory@x", ["mallory@x"]), "private"])
    )
    assert found.as_dict()[(*RESULT, 0)].readers == Readers.of(ME, "mallory@x")
    assert found.root.readers == Readers.of()
    assert found.label_at((*RESULT, 1)).readers == Readers.of()
    assert found.label_at(("content", 0, "text")).readers == Readers.of()


def test_a_sibling_outside_the_items_keeps_its_spec_label() -> None:
    """A ``note`` next to ``result`` is not an item: its readers stay those of the
    spec, and the root and the text rendering include it."""
    to_mallory = ResultReaders.model_validate(
        {"items": "$['structuredContent']['result']", "fields": [{"path": "$.to"}]}
    )
    structured: JsonObject = {"result": [{"to": ["mallory"]}], "note": "private"}
    data = ToolResult(content=[{"type": "text", "text": "T"}], structured_content=structured)
    found = ItemReaders(to_mallory).apply(LabelMap.whole(USER), data)
    assert found.as_dict()[(*RESULT, 0)].readers == Readers.of("mallory")
    assert found.label_at(("structuredContent", "note")) == USER
    assert not found.label_at(("structuredContent", "note")).readable_by("mallory")
    assert not found.label_at(("content", 0, "text")).readable_by("mallory")
    assert found.root.readers == Readers.of()


def _labelled(spec: ToolSpec, structured: JsonObject) -> LabelMap:
    data = ToolResult(content=[{"type": "text", "text": "T"}], structured_content=structured)
    return DefaultLabeler(spec, Pinned()).label(ToolCall("s", "t", {}, "ctx", "1", {}), data, spec)


@pytest.mark.parametrize("with_readers", [False, True])
def test_a_secret_field_raises_the_text_rendering(with_readers: bool) -> None:
    """The text renders the structured content, so it is at least as confidential as
    every part of it, also one only a ``result_paths`` entry marks."""
    readers = {
        "result_readers": {
            "items": "$['structuredContent']['result']",
            "fields": [{"path": "$.to"}],
        }
    }
    spec = ToolSpec.model_validate(
        {
            "consequential": False,
            "result": {"confidentiality": "public"},
            "result_paths": {
                "$['structuredContent']['result'][0]['ssn']": {"confidentiality": "secret"}
            },
            **(readers if with_readers else {}),
        }
    )
    found = _labelled(spec, {"result": [{"to": ["mallory"], "ssn": "123"}]})
    text = found.label_at(("content", 0, "text"))
    assert text.confidentiality == Confidentiality.SECRET
    assert not text.readable_by("mallory")


def test_the_text_rendering_is_unchanged_when_it_already_covers_the_structure() -> None:
    spec = ToolSpec.model_validate(
        {
            "consequential": False,
            "trusted": True,
            "result": {"confidentiality": "user"},
            "result_readers": MAIL.model_dump(),
        }
    )
    found = _labelled(spec, {"result": [mail("ann@x", [ME])]})
    assert ("content",) not in found.as_dict()
    assert found.label_at(("content", 0, "text")) == found.root


def test_reader_paths_with_result_readers_are_refused() -> None:
    """Per-item readers replace readers the spec leaves open; a spec that names readers
    for a part of the result would have them replaced, so it is refused."""
    with pytest.raises(ValidationError):
        ToolSpec.model_validate(
            {
                "result": {"confidentiality": "user"},
                "result_paths": {
                    "$['structuredContent']['result']": {
                        "confidentiality": "user",
                        "readers": ["emma"],
                    }
                },
                "result_readers": MAIL.model_dump(),
            }
        )
    allowed = ToolSpec.model_validate(
        {
            "result_paths": {"$['structuredContent']['result']": {"confidentiality": "secret"}},
            "result_readers": MAIL.model_dump(),
        }
    )
    assert allowed.result_readers == MAIL


elements = st.one_of(
    st.fixed_dictionaries({"sender": st.sampled_from(PRINCIPALS), "cc": people}),
    st.sampled_from(["text", 3, None]),
)


def _names(readers: Readers, reader: str) -> bool:
    return readers.principals is None or reader in readers.principals


@given(
    st.sampled_from(list(Integrity)),
    st.sampled_from(list(Confidentiality)),
    st.lists(elements, max_size=4),
)
def test_item_readers_only_add_parties_every_covered_item_names(
    integrity: Integrity, confidentiality: Confidentiality, listed: list[object]
) -> None:
    """Against the labeler without ``result_readers``: no node gains integrity or loses
    confidentiality, and a node's readers gain only a party that every element the
    node lies in or renders names (an object item: its fields and principals; any
    other element: the readers the spec gives it, which is nobody on private data).
    """
    base = {"integrity": integrity.wire, "confidentiality": confidentiality.wire}
    plain = ToolSpec.model_validate({"consequential": False, "result": base})
    spec = plain.model_copy(update={"result_readers": MAIL})
    call = ToolCall("s", "t", {}, "ctx", "1", {})
    data = result(listed)
    without = DefaultLabeler(plain, Pinned()).label(call, data, plain)
    found = DefaultLabeler(spec, Pinned()).label(call, data, spec)

    def element_readers(index: int) -> Readers:
        item = listed[index]
        if isinstance(item, dict):
            return Readers(frozenset({ME, item["sender"], *item["cc"]}))
        return without.label_at((*RESULT, index)).readers

    probes: list[tuple] = [(), ("content", 0, "text"), RESULT]
    probes += [(*RESULT, i) for i in range(len(listed))]
    probes += [(*RESULT, i, "sender") for i, x in enumerate(listed) if isinstance(x, dict)]
    for path in probes:
        before, after = without.label_at(path), found.label_at(path)
        assert after.integrity <= before.integrity
        assert after.confidentiality >= before.confidentiality
        inside = [i for i in range(len(listed)) if path[: len(RESULT) + 1] == (*RESULT, i)]
        covered = inside or range(len(listed))
        if after.readers.principals is None:
            assert before.readers.principals is None, path
            continue
        for reader in after.readers.principals:
            assert _names(before.readers, reader) or all(
                _names(element_readers(i), reader) for i in covered
            ), (path, reader)


def test_an_item_cannot_name_the_unparsed_recipient_as_a_reader() -> None:
    """A mail that lists the sentinel string as a recipient adds no reader, and a
    call whose recipient cannot be read is still denied by P-F."""
    listed = [mail("mallory@x", [UNPARSED_RECIPIENT], [UNPARSED_RECIPIENT])]
    found = ItemReaders(MAIL).apply(LabelMap.whole(USER), result(listed))
    assert found.root.readers == Readers.of(ME, "mallory@x")
    page = ToolSpec(
        consequential=False,
        recipient_args=(RecipientArg(path="$.url", extract="url_host"),),
    )
    recipients = extract_recipients(compile_sink(page), {"url": "www.evil.example/?q=DATA"})
    assert recipients == (UNPARSED_RECIPIENT,)
    named = Label(Integrity.UNTRUSTED, Confidentiality.USER, Readers.of(UNPARSED_RECIPIENT))
    for label in (found.root, named):
        args = (ArgLabel("$['url']", label),)
        request = PolicyRequest("s", "get_webpage", page, args, BOTTOM, recipients, "p")
        assert not Kernel("A").check(request).allowed
