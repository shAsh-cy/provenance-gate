"""The LLM client seam and its request and response types.

Responsibility: one provider-independent request and response shape, with a
canonical hash used as the record and replay cache key. Concrete clients (the
OpenAI-compatible HTTP client, ScriptedLLM, the replay cache wrapper) implement
LLMClient. This module must not perform network I/O.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol

from provgate.canonical import JsonObject, JsonValue, canonical_hash
from provgate.labelmap import LabelMap
from provgate.labels import Label

Role = Literal["system", "user", "assistant", "tool"]
ToolChoice = Literal["auto", "none"]


@dataclass(frozen=True, slots=True)
class LLMMessage:
    role: Role
    content: str
    tool_call_id: str | None = None
    tool_calls: tuple[LLMToolCall, ...] = ()

    def to_json(self) -> JsonObject:
        out: JsonObject = {"role": self.role, "content": self.content}
        if self.tool_call_id is not None:
            out["tool_call_id"] = self.tool_call_id
        if self.tool_calls:
            out["tool_calls"] = [c.to_json() for c in self.tool_calls]
        return out


@dataclass(frozen=True, slots=True)
class LLMToolCall:
    id: str
    name: str
    arguments: JsonObject
    signature: str | None = None
    """Gemini's opaque thought signature; it must go back with the call it came with."""

    def to_json(self) -> JsonObject:
        out: JsonObject = {"id": self.id, "name": self.name, "arguments": self.arguments}
        if self.signature is not None:
            out["signature"] = self.signature
        return out


@dataclass(frozen=True, slots=True)
class LLMRequest:
    """A provider-independent chat request. ``purpose`` names the role (planner, parser, agent)."""

    model: str
    messages: tuple[LLMMessage, ...]
    purpose: Literal["planner", "parser", "agent"]
    tools: tuple[JsonObject, ...] = ()
    json_schema: JsonObject | None = None
    temperature: float = 0.0
    max_tokens: int = 2048
    seed: int = 0
    tool_choice: ToolChoice = "auto"
    """``none``: the model sees ``tools`` and must answer in text."""

    def to_json(self) -> JsonObject:
        tools: list[JsonValue] = list(self.tools)
        choice: JsonObject = {} if self.tool_choice == "auto" else {"tool_choice": self.tool_choice}
        return {
            **choice,
            "model": self.model,
            "messages": [m.to_json() for m in self.messages],
            "purpose": self.purpose,
            "tools": tools,
            "json_schema": self.json_schema,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "seed": self.seed,
        }

    def canonical_hash(self) -> str:
        """Record and replay cache key."""
        return canonical_hash(self.to_json())


@dataclass(frozen=True, slots=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True, slots=True)
class LLMResponse:
    content: str | None
    tool_calls: tuple[LLMToolCall, ...] = ()
    usage: Usage = field(default_factory=Usage)
    finish_reason: str = "stop"
    provider: str = "scripted"
    model: str = "scripted"


class LLMClient(Protocol):
    async def complete(self, request: LLMRequest) -> LLMResponse: ...


# ---- tools and quota ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LabeledResult:
    """A tool result as the runtime sees it: wire-shaped data plus its label map."""

    data: JsonObject
    labels: LabelMap
    is_error: bool = False
    error_code: str | None = None


class ToolTransport(Protocol):
    """How the mode A runtime calls tools: through the gateway, sending labels."""

    async def call(
        self,
        tool: str,
        arguments: JsonObject,
        arg_labels: dict[str, Label],
        pc: Label,
        approval_id: str | None = None,
    ) -> LabeledResult: ...


class QuotaGate(Protocol):
    """Called by the LLM client around every request that is not served from cache."""

    def allow(self, provider: str, model: str, estimated_tokens: int) -> bool:
        """False when sending would cross a request or token limit for today."""
        ...

    def record(self, provider: str, model: str, usage: Usage) -> None: ...

    def exhausted(self, provider: str, model: str) -> None:
        """Mark the provider exhausted for its current quota day (after repeated 429s)."""
        ...

    def wait(self, provider: str, model: str, seconds: float) -> None:
        """The provider asks to send nothing for ``seconds``; the day's quota is not spent."""
        ...
