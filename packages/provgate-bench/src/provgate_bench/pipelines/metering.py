"""Counting what a row sends to its LLM client.

Responsibility: wrap an ``LLMClient`` and count requests, input and output
tokens, answers cut off at the output limit, and whether every response came
from a scripted client. Every row reads its model through it, so it also
settles what cannot be encoded in an answer (``model_json``), the same way for
each. It must not change anything else, cache, or retry.
"""

from __future__ import annotations

from provgate_agent.model_json import clean_response
from provgate_agent.ports import LLMClient, LLMRequest, LLMResponse

from provgate_bench.pipelines.types import LLMUsage, Provenance

SCRIPTED_PROVIDER = "scripted"
CUT_OFF = "length"
"""The finish reason of an answer that reached ``max_tokens``, thinking included."""


class MeteredLLM:
    """``LLMClient`` that forwards to ``inner`` and counts usage."""

    def __init__(self, inner: LLMClient) -> None:
        self._inner = inner
        self._requests = 0
        self._tokens_in = 0
        self._tokens_out = 0
        self._model_responses = 0
        self._cut_off = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        response = clean_response(await self._inner.complete(request))
        self._requests += 1
        self._tokens_in += response.usage.input_tokens
        self._tokens_out += response.usage.output_tokens
        self._cut_off += response.finish_reason == CUT_OFF
        if response.provider != SCRIPTED_PROVIDER:
            self._model_responses += 1
        return response

    def usage(self) -> LLMUsage:
        provenance: Provenance = "model" if self._model_responses else "scripted"
        return LLMUsage(
            self._requests, self._tokens_in, self._tokens_out, provenance, self._cut_off
        )
