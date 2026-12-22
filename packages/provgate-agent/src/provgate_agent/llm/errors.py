"""Typed errors of LLM clients.

Responsibility: the exceptions an LLMClient raises. Messages name the provider,
the model, an HTTP status or a cache key, and never an API key, a request body
or response text. This module must not format secrets or model output.
"""

from __future__ import annotations


class LLMError(Exception):
    """Base of every LLM client error."""


class ProviderUnavailableError(LLMError):
    """No API key is configured for the provider."""

    def __init__(self, provider: str) -> None:
        super().__init__(f"provider {provider} has no API key")
        self.provider = provider


class QuotaExhaustedError(LLMError):
    """The quota ledger refused the request, or the provider kept answering 429."""

    def __init__(self, provider: str, model: str) -> None:
        super().__init__(f"quota exhausted for {provider}/{model}")
        self.provider = provider
        self.model = model


class ProviderHTTPError(LLMError):
    """The provider answered with an unexpected HTTP status or an unreadable body."""

    def __init__(self, provider: str, status: int) -> None:
        super().__init__(f"provider {provider} answered HTTP {status}")
        self.provider = provider
        self.status = status


class SchemaRefusedError(ProviderHTTPError):
    """The provider cannot constrain an answer to the JSON Schema that was sent: it does not
    support one, or this one is too complex. The same request without it may work."""


class ProviderTransportError(LLMError):
    """The request could not be sent or its response not received."""

    def __init__(self, provider: str, kind: str) -> None:
        super().__init__(f"provider {provider} transport error: {kind}")
        self.provider = provider
        self.kind = kind


class ProviderFaultError(ProviderHTTPError):
    """Nobody answered: the provider failed on every attempt, or the request lacked something
    this client should have sent. It says nothing about the model."""

    def __init__(self, provider: str, status: int, what: str) -> None:
        LLMError.__init__(self, f"provider {provider} {what}")
        self.provider = provider
        self.status = status


class PromptBlockedError(ProviderHTTPError):
    """A content filter of the provider refused the prompt, so the model did not answer it."""

    def __init__(self, provider: str, status: int) -> None:
        LLMError.__init__(self, f"provider {provider} blocked the prompt by its content filter")
        self.provider = provider
        self.status = status


class ContextExceededError(LLMError):
    """The request would not fit the model's context window, so it was not sent.

    Sending it would let the server cut the prompt without saying so.
    """

    def __init__(self, provider: str, model: str, estimated: int, available: int) -> None:
        super().__init__(
            f"request to {provider}/{model} needs about {estimated} tokens, "
            f"context holds {available}"
        )
        self.provider = provider
        self.model = model
        self.estimated = estimated
        self.available = available


class ReplayMissError(LLMError):
    """Replay-only mode and the request is not in the record cache."""

    def __init__(self, key: str) -> None:
        super().__init__(f"no recorded response for request {key}")
        self.key = key


class ScriptMissError(LLMError):
    """ScriptedLLM has no rule and no generator for a request."""

    def __init__(self, purpose: str) -> None:
        super().__init__(f"no scripted response for a {purpose} request")
        self.purpose = purpose


# Names used across the project and in the task description.
QuotaExhausted = QuotaExhaustedError
ReplayMiss = ReplayMissError
