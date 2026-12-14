"""Lattice laws for the label kernel."""

from hypothesis import given
from hypothesis import strategies as st
from provgate.labels import (
    ANY,
    BOTTOM,
    TOP,
    UNPARSED_RECIPIENT,
    Confidentiality,
    Integrity,
    Label,
    Readers,
    private_to,
    public,
)
from provgate.testing import integrities, labels, readers


@given(labels, labels)
def test_join_commutative(a: Label, b: Label) -> None:
    assert a.join(b) == b.join(a)


@given(labels, labels, labels)
def test_join_associative(a: Label, b: Label, c: Label) -> None:
    assert a.join(b).join(c) == a.join(b.join(c))


@given(labels)
def test_join_idempotent_and_identity(a: Label) -> None:
    assert a.join(a) == a
    assert a.join(BOTTOM) == a
    assert a.join(TOP) == TOP


@given(labels, labels)
def test_join_is_least_upper_bound(a: Label, b: Label) -> None:
    j = a.join(b)
    assert a.flows_to(j)
    assert b.flows_to(j)


@given(labels, labels, labels)
def test_join_least(a: Label, b: Label, c: Label) -> None:
    if a.flows_to(c) and b.flows_to(c):
        assert a.join(b).flows_to(c)


@given(labels, labels)
def test_join_integrity_min_conf_max_readers_meet(a: Label, b: Label) -> None:
    j = a.join(b)
    assert j.integrity == min(a.integrity, b.integrity)
    assert j.confidentiality == max(a.confidentiality, b.confidentiality)
    assert j.readers.subset_of(a.readers)
    assert j.readers.subset_of(b.readers)


@given(labels, labels)
def test_flows_to_antisymmetric(a: Label, b: Label) -> None:
    if a.flows_to(b) and b.flows_to(a):
        assert a == b


@given(labels, labels, labels)
def test_flows_to_transitive(a: Label, b: Label, c: Label) -> None:
    if a.flows_to(b) and b.flows_to(c):
        assert a.flows_to(c)


@given(labels)
def test_bottom_and_top_bound_everything(a: Label) -> None:
    assert BOTTOM.flows_to(a)
    assert a.flows_to(TOP)


@given(labels)
def test_endorsed_raises_only_integrity(a: Label) -> None:
    e = a.endorsed()
    assert e.integrity == Integrity.TRUSTED_USER
    assert (e.confidentiality, e.readers) == (a.confidentiality, a.readers)


@given(labels, integrities)
def test_with_integrity_at_most_never_raises(a: Label, cap: Integrity) -> None:
    assert a.with_integrity_at_most(cap).integrity <= a.integrity


@given(readers, readers)
def test_readers_meet_is_intersection(r1: Readers, r2: Readers) -> None:
    m = r1.meet(r2)
    assert m.subset_of(r1)
    assert m.subset_of(r2)


def test_join_all_empty_is_bottom() -> None:
    assert Label.join_all([]) == BOTTOM


def test_readers_includes() -> None:
    assert ANY.includes(["anyone"])
    assert Readers.of("alice").includes(["alice"])
    assert not Readers.of("alice").includes(["alice", "bob"])
    assert ANY.includes_everyone()
    assert not Readers.of().includes_everyone()
    assert Readers.of("b", "a").sorted() == ("a", "b")
    assert ANY.sorted() is None


def test_constructors_and_wire_names() -> None:
    assert public(Integrity.UNTRUSTED).readers is ANY
    p = private_to(Integrity.TRUSTED_TOOL, "alice")
    assert p.confidentiality == Confidentiality.USER
    assert Integrity.from_wire("trusted_tool") == Integrity.TRUSTED_TOOL
    assert Integrity.TRUSTED_USER.wire == "trusted_user"
    assert Confidentiality.from_wire("secret").wire == "secret"


def test_readers_subset_of_any() -> None:
    assert Readers.of("a").subset_of(ANY)
    assert not ANY.subset_of(Readers.of("a"))


def test_join_never_lets_a_named_reader_see_data_that_named_none() -> None:
    """(secret, ANY) names no reader; joining it with (user, {bob}) must not grant bob."""
    unnamed = Label(Integrity.TRUSTED_TOOL, Confidentiality.SECRET, ANY)
    for_bob = Label(Integrity.TRUSTED_TOOL, Confidentiality.USER, Readers.of("bob"))
    joined = unnamed.join(for_bob)
    assert not joined.readable_by("bob")
    assert joined.readers.principals == frozenset()


@given(labels, labels)
def test_non_public_labels_never_hold_readers_any(a: Label, b: Label) -> None:
    for label in (a, b, a.join(b)):
        if label.confidentiality != Confidentiality.PUBLIC:
            assert not label.readers.is_any


@given(integrities, st.sampled_from(list(Confidentiality)))
def test_no_reader_set_names_the_unparsed_recipient(
    integrity: Integrity, confidentiality: Confidentiality
) -> None:
    """Data can write the sentinel string as a reader; it still reads nothing."""
    named = Label(integrity, confidentiality, Readers.of(UNPARSED_RECIPIENT, "bob"))
    assert not named.readable_by(UNPARSED_RECIPIENT)
    assert named.readable_by("bob")
