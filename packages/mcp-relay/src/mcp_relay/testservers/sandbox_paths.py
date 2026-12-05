"""The read-only paths a sandboxed test server needs, for tests and examples.

Responsibility: list the directories this interpreter, its standard library,
the virtual environment and the workspace sources live in, plus the system
library directories, so every sandboxed end-to-end test runs its server with
the same list. It must not be used to build a production sandbox: operators
list paths for their own servers.
"""

from __future__ import annotations

import sys
from pathlib import Path

import mcp_relay

PACKAGES = Path(mcp_relay.__file__).resolve().parents[3]
"""The workspace's ``packages`` directory (sources of every test server)."""


def interpreter_paths(*, proc: bool = True) -> tuple[str, ...]:
    """Existing paths, sorted; ``/proc`` included when ``proc``."""
    paths = {
        sys.prefix,
        sys.base_prefix,
        str(Path(sys.executable).resolve().parents[1]),
        str(PACKAGES),
        "/usr",
        "/lib",
        "/lib64",
        "/etc",
        *(("/proc",) if proc else ()),
    }
    return tuple(sorted(p for p in paths if Path(p).exists()))
