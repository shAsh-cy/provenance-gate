"""Finding the exception that matters inside another one.

Responsibility: search an exception, its explicit causes and exception groups
(a task group wraps what its tasks raise) for one of a given type. It must not
handle or raise anything.
"""

from __future__ import annotations


def find_cause[E: BaseException](exc: BaseException | None, kind: type[E]) -> E | None:
    while exc is not None:
        if isinstance(exc, kind):
            return exc
        if isinstance(exc, BaseExceptionGroup):
            found = (find_cause(inner, kind) for inner in exc.exceptions)
            return next((e for e in found if e is not None), None)
        exc = exc.__cause__
    return None
