"""Several gateways on one ``state_dir`` write one audit log that holds up.

Two windows of one stdio client start two gateways from the same config. The
log must verify, and must hold every decision of every process, however their
writes fall together, when one of them is killed, and while ``audit verify``
reads. A log that somebody changed must still fail.

Waiting for: the robustness branch (defect D15). Today each process chains its
records to its own last one, and ``audit verify`` says "hash chain broken".
"""

import contextlib
import itertools
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from acceptance_kit import (
    Gateway,
    StdioClient,
    audit_verify,
    decided_calls,
    numbered_call,
    received_calls,
    wait_until,
)

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

CALLS, UNANSWERED = 300, 100
NUMBERS = 1_000_000
"""Call numbers set aside for each window."""


class Window(StdioClient):
    """One window of a stdio client: a ``provgate serve`` of its own on the shared config."""

    def __init__(self, gateway: Gateway, number: int) -> None:
        self._numbers = itertools.count(number * NUMBERS)
        self._sent: list[int] = []
        self._stop = threading.Event()
        self._sender: threading.Thread | None = None
        super().__init__(gateway, f"window-{number}")
        self.ask("tools/list", 120)

    def flood(self, calls: int | None = CALLS) -> None:
        """Keep up to ``UNANSWERED`` calls in progress, ``calls`` in all or until the end."""

        def send() -> None:
            with contextlib.suppress(OSError):  # the gateway may be killed meanwhile
                while not self._stop.is_set() and (calls is None or len(self._sent) < calls):
                    if len(self._sent) - self.answered() >= UNANSWERED:
                        time.sleep(0.001)
                        continue
                    number = next(self._numbers)
                    self._sent.append(number)
                    params = numbered_call(number)
                    self.send({"id": number, "method": "tools/call", "params": params})

        self._sender = threading.Thread(target=send, daemon=True)
        self._sender.start()

    def answered(self) -> int:
        return len(self.answers)

    def end_flood(self) -> None:
        self._stop.set()

    def finish(self) -> set[int]:
        """Wait for every answer, close the window as a client does, and name its calls."""
        assert self._sender is not None
        self._sender.join(120)
        self.await_answers(set(self._sent))
        failed = [n for n in self._sent if self.answers[n]["result"].get("isError")]
        assert not failed, self.answers[failed[0]]
        assert self.process.stdin is not None
        self.process.stdin.close()
        assert self.process.wait(30) == 0
        return set(self._sent)

    def kill(self) -> None:
        self._stop.set()
        super().kill()


@pytest.fixture
def shared(new_gateway: Callable[..., Gateway]) -> Gateway:
    """The config every window uses, with its pins approved and no gateway running."""
    gateway = new_gateway("A")
    gateway.kill()
    return gateway


@pytest.fixture
def window(shared: Gateway) -> Iterator[Callable[[], Window]]:
    made: list[Window] = []

    def build() -> Window:
        made.append(Window(shared, len(made)))
        return made[-1]

    try:
        yield build
    finally:
        for each in made:
            each.kill()


def _assert_whole(gateway: Gateway, calls: set[int]) -> None:
    missing = calls - decided_calls(gateway)
    assert not missing, f"{len(missing)} of {len(calls)} calls have no decision"
    done = audit_verify(gateway)
    assert done.returncode == 0, done.stdout + done.stderr


def test_windows_that_write_at_the_same_time_leave_one_whole_log(
    shared: Gateway, window: Callable[[], Window]
) -> None:
    windows = [window(), window()]
    for each in windows:
        each.flood()
    wait_until(lambda: all(each.answered() for each in windows), "calls in both windows", 60)
    late = window()  # finds a log that others are writing to
    late.flood()
    calls = set().union(*(each.finish() for each in (*windows, late)))
    assert received_calls(shared) == calls
    _assert_whole(shared, calls)
    # The next gateway goes on from there.
    again = window()
    again.flood()
    _assert_whole(shared, calls | again.finish())


def test_a_killed_window_takes_nothing_from_the_others(
    shared: Gateway, window: Callable[[], Window]
) -> None:
    """The killed process itself may lose the records it had not written yet (ADR 0062)."""
    killed, other = window(), window()
    killed.flood(None)
    other.flood(None)
    wait_until(lambda: killed.answered() > CALLS and other.answered(), "calls in both", 120)
    written = decided_calls(shared)
    assert written
    killed.kill()
    seen = other.answered()
    wait_until(lambda: other.answered() > seen + CALLS, "calls after the kill", 120)
    other.end_flood()
    calls = other.finish()
    _assert_whole(shared, calls | written)
    again = window()
    again.flood()
    _assert_whole(shared, calls | written | again.finish())


def test_the_log_verifies_while_windows_write(
    shared: Gateway, window: Callable[[], Window]
) -> None:
    windows = [window(), window()]
    for each in windows:
        each.flood(None)
    wait_until(lambda: all(each.answered() for each in windows), "calls in both windows", 60)
    for _ in range(5):
        done = audit_verify(shared)
        assert done.returncode == 0, done.stdout + done.stderr
    for each in windows:
        each.end_flood()
    _assert_whole(shared, set().union(*(each.finish() for each in windows)))


def _changes(path: Path) -> Iterator[tuple[str, bytes]]:
    """What somebody with an editor could do to a segment of the log."""
    lines = path.read_bytes().splitlines(keepends=True)
    middle = next(i for i, line in enumerate(lines) if i > len(lines) // 2 and b"call-" in line)
    before, line, after = lines[:middle], lines[middle], lines[middle + 1 :]
    assert len(after) > 1
    yield "changed", b"".join([*before, line.replace(b"call-", b"cell-"), *after])
    yield "removed", b"".join([*before, *after])
    yield "repeated", b"".join([*before, line, line, *after])
    yield "swapped", b"".join([*before, after[0], line, *after[1:]])
    yield "cut off", b"".join([*before, line])


@pytest.mark.parametrize("count", [1, 2])
def test_a_log_that_somebody_changed_still_fails(
    shared: Gateway, window: Callable[[], Window], count: int
) -> None:
    windows = [window() for _ in range(count)]
    for each in windows:
        each.flood()
    _assert_whole(shared, set().union(*(each.finish() for each in windows)))
    segment = max(shared.audit_dir.rglob("*.jsonl"), key=lambda path: path.stat().st_size)
    original = segment.read_bytes()
    for name, content in _changes(segment):
        assert content != original
        segment.write_bytes(content)
        assert audit_verify(shared).returncode != 0, f"a record was {name}, and the log verifies"
    segment.write_bytes(original)
    assert audit_verify(shared).returncode == 0
