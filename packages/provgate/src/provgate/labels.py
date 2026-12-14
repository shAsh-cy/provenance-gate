"""The label lattice: the security kernel of Provenance Gate.

Responsibility: define labels ``(integrity, confidentiality, readers)``, the
information-flow order between them, and the join. Every other module combines
labels only through :meth:`Label.join`. This module is pure: no I/O, no
logging, no imports from the rest of the project. It must stay small enough to
read in one sitting.

Order (``a.flows_to(b)``: data labelled ``a`` may be treated as labelled ``b``):
integrity of ``b`` is at most that of ``a``, confidentiality of ``b`` is at
least that of ``a``, and the readers of ``b`` are a subset of those of ``a``.
The join is the least upper bound in that order: minimum integrity, maximum
confidentiality, intersection of readers with ``ANY`` as the identity.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import IntEnum

UNPARSED_RECIPIENT = "<unparsed>"
"""Recipient used when a recipient argument cannot be read. No reader set names it."""


class Integrity(IntEnum):
    """Integrity, ordered low to high. A larger value is more trusted."""

    UNTRUSTED = 0
    TRUSTED_TOOL = 1
    TRUSTED_USER = 2

    @property
    def wire(self) -> str:
        return self.name.lower()

    @classmethod
    def from_wire(cls, value: str) -> Integrity:
        return cls[value.upper()]


class Confidentiality(IntEnum):
    """Confidentiality, ordered low to high. A larger value is more secret."""

    PUBLIC = 0
    USER = 1
    SECRET = 2

    @property
    def wire(self) -> str:
        return self.name.lower()

    @classmethod
    def from_wire(cls, value: str) -> Confidentiality:
        return cls[value.upper()]


@dataclass(frozen=True, slots=True)
class Readers:
    """A set of principals allowed to see a value, or ``ANY`` when ``principals`` is None."""

    principals: frozenset[str] | None

    @property
    def is_any(self) -> bool:
        return self.principals is None

    def meet(self, other: Readers) -> Readers:
        """Intersection, with ``ANY`` as the identity. Used by the label join."""
        if self.principals is None:
            return other
        if other.principals is None:
            return self
        return Readers(self.principals & other.principals)

    def includes(self, recipients: Iterable[str]) -> bool:
        """True when every recipient is allowed to read."""
        if self.principals is None:
            return True
        return all(r in self.principals for r in recipients)

    def includes_everyone(self) -> bool:
        return self.principals is None

    def subset_of(self, other: Readers) -> bool:
        """True when this reader set is no larger than ``other``."""
        if other.principals is None:
            return True
        if self.principals is None:
            return False
        return self.principals <= other.principals

    def sorted(self) -> tuple[str, ...] | None:
        return None if self.principals is None else tuple(sorted(self.principals))

    @staticmethod
    def of(*principals: str) -> Readers:
        return Readers(frozenset(principals))


ANY = Readers(None)


@dataclass(frozen=True, slots=True)
class Label:
    """An information-flow label. Immutable; combine only with :meth:`join`."""

    integrity: Integrity
    confidentiality: Confidentiality
    readers: Readers = ANY

    def __post_init__(self) -> None:
        """Readers ``ANY`` on non-public data mean nobody named, so store them as no readers.

        Without this, joining ``(secret, ANY)`` with ``(user, {bob})`` would
        intersect to ``{bob}`` and hand bob secret data no source let him read.
        The join of two normalised labels is normalised, so the lattice laws hold.
        """
        if self.readers.principals is None and self.confidentiality != Confidentiality.PUBLIC:
            object.__setattr__(self, "readers", Readers(frozenset()))

    def join(self, other: Label) -> Label:
        """Least upper bound: min integrity, max confidentiality, readers intersected."""
        return Label(
            integrity=min(self.integrity, other.integrity),
            confidentiality=max(self.confidentiality, other.confidentiality),
            readers=self.readers.meet(other.readers),
        )

    def flows_to(self, other: Label) -> bool:
        """True when ``other`` is at least as restrictive as this label."""
        return (
            other.integrity <= self.integrity
            and other.confidentiality >= self.confidentiality
            and other.readers.subset_of(self.readers)
        )

    def readable_by(self, recipient: str) -> bool:
        """True when ``recipient`` may receive data with this label.

        Readers ``ANY`` name everyone only on public data. On ``user`` or
        ``secret`` data they name nobody: no source said who may read it, and
        the fides-gateway encoding of such a label is an empty reader list.
        :data:`UNPARSED_RECIPIENT` is read by no named reader set, even one whose
        data names that string.
        """
        if self.readers.principals is None:
            return self.confidentiality == Confidentiality.PUBLIC
        return recipient != UNPARSED_RECIPIENT and recipient in self.readers.principals

    def with_integrity_at_most(self, integrity: Integrity) -> Label:
        """Lower integrity to ``integrity`` if it is above it. Never raises it."""
        return Label(min(self.integrity, integrity), self.confidentiality, self.readers)

    def endorsed(self) -> Label:
        """The label of a value produced by a human approval.

        This is the only operation that raises integrity, and only the approval
        broker may call it. Confidentiality and readers are kept.
        """
        return Label(Integrity.TRUSTED_USER, self.confidentiality, self.readers)

    @staticmethod
    def join_all(labels: Iterable[Label]) -> Label:
        """Join of any number of labels. The empty join is :data:`BOTTOM`."""
        result = BOTTOM
        for label in labels:
            result = result.join(label)
        return result


BOTTOM = Label(Integrity.TRUSTED_USER, Confidentiality.PUBLIC, ANY)
"""Identity of the join: what the user typed, readable by anyone."""

TOP = Label(Integrity.UNTRUSTED, Confidentiality.SECRET, Readers(frozenset()))
"""Absorbing element of the join: untrusted, secret, no readers."""

USER_INPUT = BOTTOM
UNTRUSTED_PUBLIC = Label(Integrity.UNTRUSTED, Confidentiality.PUBLIC, ANY)
TRUSTED_TOOL_PUBLIC = Label(Integrity.TRUSTED_TOOL, Confidentiality.PUBLIC, ANY)


def public(integrity: Integrity) -> Label:
    """A public label: readers are ``ANY``."""
    return Label(integrity, Confidentiality.PUBLIC, ANY)


def private_to(integrity: Integrity, *principals: str) -> Label:
    """A ``user``-confidentiality label readable only by ``principals``."""
    return Label(integrity, Confidentiality.USER, Readers.of(*principals))
