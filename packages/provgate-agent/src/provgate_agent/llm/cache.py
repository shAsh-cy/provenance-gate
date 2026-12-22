"""Record and replay cache for LLM requests.

Responsibility: wrap an LLMClient so that a request that has been recorded is
answered from disk with no request sent, and a new request is sent once and
recorded atomically (one JSON file per key under a two-character shard
directory, canonical serialisation, written to a temporary file and renamed).
For a real provider the key is the hash of the bytes that are sent (``sent``),
taken after every rewrite of the body, so two requests share an answer only
when the provider would have seen no difference. Without ``sent`` (a scripted
stand-in, which sends nothing) it is the canonical hash of the request and the
settings. That a provider refused a schema is recorded once for that schema,
not for the request that met it, so no later request asks again, in any order.
With no inner client the cache is replay-only and a miss raises
:class:`ReplayMissError`. It counts hits, misses and requests sent.
It must never delete or prune a recording.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from provgate.canonical import JsonObject, canonical_hash, canonical_json

from provgate_agent.llm.errors import ReplayMissError, SchemaRefusedError
from provgate_agent.llm.serial import response_from_json, response_to_json
from provgate_agent.ports import LLMClient, LLMRequest, LLMResponse

RECORD_FORMAT = "provgate.llm-record/1"
SENT_FORMAT = "provgate.llm-record/2"
"""A record whose key is the hash of the bytes sent."""


class RecordReplayLLM:
    def __init__(
        self,
        inner: LLMClient | None,
        directory: Path,
        settings: JsonObject | None = None,
        sent: Callable[[LLMRequest], bytes] | None = None,
    ) -> None:
        self._inner = inner
        self._directory = directory
        self._settings = settings or None
        self._sent = sent
        self.hits = 0
        self.misses = 0
        self.requests_sent = 0

    def path_for(self, key: str) -> Path:
        return self._directory / key[:2] / f"{key}.json"

    def key(self, request: LLMRequest) -> str:
        """The hash of the bytes sent; without ``sent`` the hash of request and settings."""
        if self._sent is not None:
            return hashlib.sha256(self._sent(request)).hexdigest()
        if self._settings is None:
            return request.canonical_hash()
        return canonical_hash({"request": request.to_json(), "settings": self._settings})

    def schema_key(self, request: LLMRequest) -> str:
        """Where a refusal of the request's schema is kept: the hash of what is sent for the
        same model, role and schema without the conversation."""
        return hashlib.sha256(f"schema {self.key(_schema_only(request))}".encode()).hexdigest()

    def contains(self, request: LLMRequest) -> bool:
        return self.path_for(self.key(request)).is_file()

    async def complete(self, request: LLMRequest) -> LLMResponse:
        key = self.key(request)
        path = self.path_for(key)
        if path.is_file():
            self.hits += 1
            return _read(path)
        refusal = None if request.json_schema is None else self.path_for(self.schema_key(request))
        if refusal is not None and refusal.is_file():
            self.hits += 1
            raise _read_refusal(refusal)
        self.misses += 1
        if self._inner is None:
            raise ReplayMissError(key)
        self.requests_sent += 1
        try:
            response = await self._inner.complete(request)
        except SchemaRefusedError as exc:
            if refusal is not None:
                said: JsonObject = {"provider": exc.provider, "status": exc.status}
                probe = _schema_only(request)
                record = self._record(self.schema_key(request), probe, {"schema_refused": said})
                _write_atomic(refusal, record)
            raise
        _write_atomic(path, self._record(key, request, {"response": response_to_json(response)}))
        return response

    def _record(self, key: str, request: LLMRequest, answer: JsonObject) -> JsonObject:
        record: JsonObject = {
            "format": RECORD_FORMAT if self._sent is None else SENT_FORMAT,
            "key": key,
            "request": request.to_json(),
            **answer,
        }
        if self._settings is not None:
            record["settings"] = self._settings
        return record


def _read(path: Path) -> LLMResponse:
    document = json.loads(path.read_text(encoding="utf-8"))
    return response_from_json(document["response"])


def _read_refusal(path: Path) -> SchemaRefusedError:
    said = json.loads(path.read_text(encoding="utf-8"))["schema_refused"]
    return SchemaRefusedError(said["provider"], said["status"])


def _schema_only(request: LLMRequest) -> LLMRequest:
    return replace(request, messages=(), tools=())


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
