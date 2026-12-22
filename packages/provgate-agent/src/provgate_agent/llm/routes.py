"""The wire format of each named route.

Responsibility: build the :class:`~provgate_agent.llm.wires.Wire` a provider's
configuration names, so that every provider is used through the one client
class. This module must not perform I/O or read configuration files.
"""

from __future__ import annotations

from typing import Literal

from provgate_agent.llm.gemini import GeminiNativeWire, gemini_schema
from provgate_agent.llm.wires import Effort, OllamaNativeWire, OpenAIWire, Wire, WireName

SchemaSubset = Literal["full", "gemini"]
"""Which JSON Schema keywords an OpenAI-format provider takes. ``gemini``: Google's
OpenAI-compatible route has the same limits as its native one, so the same rewrite applies."""


def wire_for(
    name: WireName,
    effort_off: Effort = "none",
    schema_subset: SchemaSubset = "full",
    *,
    seed: bool = True,
    describe_uncallable: bool = False,
) -> Wire:
    match name:
        case "ollama-native":
            return OllamaNativeWire()
        case "gemini-native":
            return GeminiNativeWire()
        case "openai":
            rewrite = gemini_schema if schema_subset == "gemini" else None
            return OpenAIWire(
                effort_off=effort_off,
                rewrite=rewrite,
                seed=seed,
                describe_uncallable=describe_uncallable,
            )
