"""The wire format of each named route.

Responsibility: build the :class:`~provgate_agent.llm.wires.Wire` a provider's
configuration names, so that every provider is used through the one client
class. This module must not perform I/O or read configuration files.
"""

from __future__ import annotations

from provgate_agent.llm.gemini import GeminiNativeWire
from provgate_agent.llm.wires import Effort, OllamaNativeWire, OpenAIWire, Wire, WireName


def wire_for(name: WireName, effort_off: Effort = "none") -> Wire:
    match name:
        case "ollama-native":
            return OllamaNativeWire()
        case "gemini-native":
            return GeminiNativeWire()
        case "openai":
            return OpenAIWire(effort_off=effort_off)
