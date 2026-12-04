"""Singular JSONPath parsing and label-map semantics."""

import pytest
from hypothesis import given
from provgate.jsonpath import JsonPathError, format_path, get, is_prefix, normalize, parse
from provgate.labelmap import LabelMap
from provgate.labels import BOTTOM, UNTRUSTED_PUBLIC, Integrity, Label, public
from provgate.testing import label_maps, paths


@given(paths)
def test_format_parse_round_trip(path: tuple[str | int, ...]) -> None:
    assert parse(format_path(path)) == path


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("$", ()),
        ("$.name", ("name",)),
        ("$['a']['b'][0]", ("a", "b", 0)),
        ('$["it\'s"]', ("it's",)),
        ("$['tab\\t']", ("tab\t",)),
        ("$['\\u0041']", ("A",)),
        ("$.arguments.items[2].v", ("arguments", "items", 2, "v")),
    ],
)
def test_parse(text: str, expected: tuple[str | int, ...]) -> None:
    assert parse(text) == expected


@pytest.mark.parametrize("text", ["", "a", "$[*]", "$..a", "$[0:1]", "$['a',", "$[01]", "$['\\q']"])
def test_parse_rejects_non_singular(text: str) -> None:
    with pytest.raises(JsonPathError):
        parse(text)


def test_normalize_and_quote() -> None:
    assert normalize("$.a[0]") == "$['a'][0]"
    assert format_path(("it's", "back\\slash", "nl\n", "\x01")) == (
        "$['it\\'s']['back\\\\slash']['nl\\n']['\\u0001']"
    )


def test_get_and_prefix() -> None:
    doc = {"content": [{"text": "hi"}], "n": 1}
    assert get(doc, ("content", 0, "text")) == "hi"
    for bad in [("missing",), ("content", "x"), ("n", 0), ("content", 5)]:
        with pytest.raises((KeyError, IndexError)):
            get(doc, bad)
    assert is_prefix((), ("a",))
    assert not is_prefix(("a", 1), ("a",))


def test_label_at_nearest_and_descendants() -> None:
    trusted = public(Integrity.TRUSTED_TOOL)
    lm = LabelMap.from_strings({"$['content'][0]": UNTRUSTED_PUBLIC}, fallback=trusted)
    assert lm.label_at(("content", 0, "text")) == UNTRUSTED_PUBLIC
    assert lm.label_at(("content", 1)) == trusted
    assert lm.label_at(()) == UNTRUSTED_PUBLIC  # the root covers its descendants
    assert lm.whole_label() == UNTRUSTED_PUBLIC
    assert lm.root == trusted
    assert [p for p, _ in lm.string_items()] == ["$", "$['content'][0]"]
    assert list(LabelMap(()).entries) == []
    assert LabelMap(()).root == BOTTOM


@given(label_maps(), label_maps(), paths)
def test_restrict_is_at_least_both(a: LabelMap, b: LabelMap, path: tuple[str | int, ...]) -> None:
    r = a.restrict(b)
    assert a.label_at(path).flows_to(r.label_at(path))
    assert b.label_at(path).flows_to(r.label_at(path))


@given(label_maps(), paths)
def test_label_at_bounded_by_whole(lm: LabelMap, path: tuple[str | int, ...]) -> None:
    assert lm.label_at(path).flows_to(lm.whole_label())


@given(label_maps())
def test_whole_is_join(lm: LabelMap) -> None:
    assert lm.whole_label() == Label.join_all(label for _, label in lm)
