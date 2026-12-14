"""Unit tests for scripts/workers.py: the xdist worker count bounded by memory."""

import importlib.util
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "workers", Path(__file__).resolve().parent.parent / "workers.py"
)
assert _SPEC is not None
assert _SPEC.loader is not None
workers = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(workers)


def test_available_memory_is_read_in_megabytes():
    meminfo = "MemTotal:       12249088 kB\nMemAvailable:    4194304 kB\n"
    assert workers.available_mb(meminfo) == 4096


def test_a_meminfo_without_available_is_an_error():
    with pytest.raises(ValueError, match="MemAvailable"):
        workers.available_mb("MemTotal: 1 kB\n")


@pytest.mark.parametrize(
    ("available", "cpus", "expected"),
    [
        (100_000, 64, 3),  # never more than 3
        (100_000, 2, 2),  # never more than the CPUs
        (2048 + 2 * 1024, 6, 2),  # what memory allows after the reserve
        (2048 + 1023, 6, 1),
        (500, 6, 1),  # always at least one
    ],
)
def test_worker_count(available, cpus, expected):
    assert workers.workers(available, cpus) == expected
