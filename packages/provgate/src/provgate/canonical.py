"""Canonical JSON and hashing.

Responsibility: one stable serialisation used for every hash in the project
(audit chain, pins, approval binding, decision cache keys, LLM record cache):
sorted keys, no insignificant whitespace, UTF-8, no NaN or infinity. It must
not accept values that JSON cannot represent exactly.
"""

from __future__ import annotations

import hashlib
import json

from mcp_relay.types import JsonObject, JsonValue

__all__ = ["JsonObject", "JsonValue", "canonical_bytes", "canonical_hash", "canonical_json"]


def canonical_json(value: JsonValue) -> str:
    """Serialise ``value`` canonically. Raises ValueError on NaN or infinity."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def canonical_bytes(value: JsonValue) -> bytes:
    return canonical_json(value).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_hash(value: JsonValue) -> str:
    """SHA-256 hex digest of the canonical serialisation."""
    return sha256_hex(canonical_bytes(value))
