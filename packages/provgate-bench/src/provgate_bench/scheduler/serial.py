"""One request at a time to a local model: it has one GPU.

Responsibility: wrap the LLM client of a local provider so that only one
request is in flight at a time, across tasks in this process and across
processes on this machine (an exclusive ``flock`` on a lock file under
``bench/state/``), and say which model column a lane belongs to. The time
spent waiting for the lock is not part of a request's measured seconds (the
client times only its own request). It must not cache, retry or change a
request.
"""

from __future__ import annotations

import fcntl
import os
from pathlib import Path

import anyio
from provgate_agent.ports import LLMClient, LLMRequest, LLMResponse

from provgate_bench.providers import ROOT

LOCAL_LOCK = ROOT / "bench" / "state" / "local-model.lock"


class SerialisedLLM:
    """Holds an exclusive lock on ``lock_path`` for the duration of each request."""

    def __init__(self, inner: LLMClient, lock_path: Path = LOCAL_LOCK) -> None:
        self._inner = inner
        self._lock_path = lock_path
        self._in_process = anyio.Lock()
        self.waits = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        async with self._in_process:
            self._lock_path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self._lock_path, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                if not _try_lock(fd):
                    self.waits += 1
                    await anyio.to_thread.run_sync(fcntl.flock, fd, fcntl.LOCK_EX)
                return await self._inner.complete(request)
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)


def _try_lock(fd: int) -> bool:
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True
