"""One retry without the JSON Schema when a provider refuses it.

Responsibility: stand above the record cache and, when the provider answers
that it does not support a request's schema or finds it too complex, ask the
same request once more without the schema. Above the cache, so an answer is
always recorded under the request that got it; the cache remembers the refusal
and answers later requests with that schema by raising it again, with nothing
sent. It keeps no memory of its own, which would make a result depend on the
order in which requests are made. The schema saves re-plans and is no security
control: whoever reads the answer validates it in full (ADR 0075). Each such
answer is counted, so a result shows that it was made this way. Every other
error passes through. It must not read an answer or decide what is valid.
"""

from __future__ import annotations

from dataclasses import replace

from provgate_agent.llm.errors import SchemaRefusedError
from provgate_agent.llm.openai_compat import ClientStats
from provgate_agent.ports import LLMClient, LLMRequest, LLMResponse


class SchemaFallbackLLM:
    def __init__(self, inner: LLMClient, stats: ClientStats) -> None:
        self._inner = inner
        self._stats = stats

    async def complete(self, request: LLMRequest) -> LLMResponse:
        if request.json_schema is None:
            return await self._inner.complete(request)
        try:
            return await self._inner.complete(request)
        except SchemaRefusedError:
            response = await self._inner.complete(replace(request, json_schema=None))
        self._stats.without_schema += 1
        return response
