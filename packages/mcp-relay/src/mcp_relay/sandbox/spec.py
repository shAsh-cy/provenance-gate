"""What a sandboxed stdio server is allowed to do.

Responsibility: the relay-level description of a sandbox, passed to the
launcher as JSON. provgate converts its operator config into this; the relay
must not import provgate. It must not contain enforcement code.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Literal


@dataclass(frozen=True, slots=True)
class RLimitSpec:
    address_space_mb: int = 2048
    open_files: int = 256
    processes: int = 64
    cpu_seconds: int = 600
    file_size_mb: int = 1024


@dataclass(frozen=True, slots=True)
class SandboxSpec:
    """``mode``: ``required`` refuses to start when a requested protection is
    missing; ``best_effort`` starts and logs exactly which are missing; ``off``
    applies none (rlimits and scrubbed environment still apply)."""

    mode: Literal["required", "best_effort", "off"] = "required"
    network: Literal["none", "host"] = "none"
    read_only: tuple[str, ...] = ()
    read_write: tuple[str, ...] = ()
    rlimits: RLimitSpec = field(default_factory=RLimitSpec)
    env: tuple[tuple[str, str], ...] = ()
    """The complete child environment (already resolved). Nothing else is inherited."""

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)

    @staticmethod
    def from_json(text: str) -> SandboxSpec:
        data = json.loads(text)
        return SandboxSpec(
            mode=data["mode"],
            network=data["network"],
            read_only=tuple(data["read_only"]),
            read_write=tuple(data["read_write"]),
            rlimits=RLimitSpec(**data["rlimits"]),
            env=tuple((str(k), str(v)) for k, v in data["env"]),
        )
