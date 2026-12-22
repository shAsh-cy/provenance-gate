"""The provgate command line.

Responsibility: start the process before its commands are loaded, which takes
a second or more, so that Ctrl-C ends it at any moment without a traceback.
It must import nothing heavy itself and hold no command; those are in
``provgate.cli.commands``.
"""

from __future__ import annotations

import signal
from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from provgate.cli.services import ServicesFactory


def main(argv: Sequence[str] | None = None, services: ServicesFactory | None = None) -> int:
    """Without ``argv`` this is the whole process, and Ctrl-C ends it as SIGTERM does,
    until ``serve`` handles both. Stored files are replaced whole, so none is left half
    written."""
    if argv is None and signal.getsignal(signal.SIGINT) is signal.default_int_handler:
        signal.signal(signal.SIGINT, signal.SIG_DFL)
    from provgate.cli.commands import run  # noqa: PLC0415 - loads everything else

    return run(argv, services)
