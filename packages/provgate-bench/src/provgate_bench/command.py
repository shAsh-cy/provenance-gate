"""How a command that sends requests ends when it cannot go on.

Responsibility: run the command's coroutine and turn the two failures an
operator can act on, a request ledger that cannot be used and an error of the
model's provider, into one plain sentence and exit code 2. Every other
exception is a defect and keeps its traceback. The messages of both kinds name
a provider, a status or a file, never a key, a request or an answer. It must
not retry anything.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine

from provgate_agent.llm.errors import LLMError

from provgate_bench.causes import find_cause
from provgate_bench.ledger import LedgerError


def run_command(command: Coroutine[object, object, int]) -> int:
    try:
        return asyncio.run(command)
    except Exception as exc:
        ledger, provider = find_cause(exc, LedgerError), find_cause(exc, LLMError)
        if ledger is not None:
            print(ledger)
        elif provider is not None:
            print(f"Stopped: {provider}.")
        else:
            raise
        return 2
