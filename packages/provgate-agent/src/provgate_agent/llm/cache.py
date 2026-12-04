"""Record and replay cache for LLM requests.

Responsibility: wrap an LLMClient so that a request whose canonical hash
(``LLMRequest.canonical_hash()``) has been recorded is answered from disk with
no request sent, and a new request is sent once and recorded atomically (one
JSON file per hash under a two-character shard directory, canonical
serialisation, written to a temporary file and renamed). With no inner client
the cache is replay-only and a miss raises :class:`ReplayMissError`. It counts
hits, misses and requests sent. It must never delete or prune a recording.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from provgate.canonical import JsonObject, canonical_json

from provgate_agent.llm.errors import ReplayMissError
from provgate_agent.llm.serial import response_from_json, response_to_json
from provgate_agent.ports import LLMClient, LLMRequest, LLMResponse

RECORD_FORMAT = "provgate.llm-record/1"


class RecordReplayLLM:
    def __init__(self, inner: LLMClient | None, directory: Path) -> None:
        self._inner = inner
        self._directory = directory
        self.hits = 0
        self.misses = 0
        self.requests_sent = 0

    def path_for(self, key: str) -> Path:
        return self._directory / key[:2] / f"{key}.json"

    def contains(self, request: LLMRequest) -> bool:
        return self.path_for(request.canonical_hash()).is_file()

    async def complete(self, request: LLMRequest) -> LLMResponse:
        key = request.canonical_hash()
        path = self.path_for(key)
        if path.is_file():
            self.hits += 1
            return _read(path)
        self.misses += 1
        if self._inner is None:
            raise ReplayMissError(key)
        self.requests_sent += 1
        response = await self._inner.complete(request)
        _write_atomic(path, _record(key, request, response))
        return response


def _record(key: str, request: LLMRequest, response: LLMResponse) -> JsonObject:
    return {
        "format": RECORD_FORMAT,
        "key": key,
        "request": request.to_json(),
        "response": response_to_json(response),
    }


def _read(path: Path) -> LLMResponse:
    document = json.loads(path.read_text(encoding="utf-8"))
    return response_from_json(document["response"])


def _write_atomic(path: Path, record: JsonObject) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (canonical_json(record) + "\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
