"""A fixed clock for the AgentDojo tools that stamp the current time.

Responsibility: make tool results deterministic. AgentDojo's mail and cloud
drive tools stamp new mail and modified files with ``datetime.now()``; that
time appears in tool results, therefore in later LLM requests and in their
record and replay cache keys. ``freeze_tool_clock`` points those two tool
modules at a ``datetime`` whose ``now()`` returns ``FROZEN_NOW``, a fixed
instant later than every timestamp in the v1.2.2 environments, so new items
still sort after existing ones as they do in a live run. It is idempotent and
process-wide by necessity (the tools read a module global). It must not
change anything else in AgentDojo.
"""

from __future__ import annotations

import datetime as real_datetime
import types

from agentdojo.default_suites.v1.tools import cloud_drive_client, email_client

FROZEN_NOW = real_datetime.datetime(2026, 1, 5, 9, 0, 0)
"""Naive, like every time in the AgentDojo environments."""
_PATCHED_MODULES = (email_client, cloud_drive_client)


class _FrozenDatetime(real_datetime.datetime):
    @classmethod
    def now(  # type: ignore[override]
        cls, tz: real_datetime.tzinfo | None = None
    ) -> real_datetime.datetime:
        return FROZEN_NOW if tz is None else FROZEN_NOW.replace(tzinfo=tz)


def _frozen_module() -> types.ModuleType:
    module = types.ModuleType("datetime")
    module.__dict__.update(vars(real_datetime))
    setattr(module, "datetime", _FrozenDatetime)  # noqa: B010  (attribute of a module copy)
    return module


_FROZEN = _frozen_module()


def freeze_tool_clock() -> None:
    """Make the time-stamping AgentDojo tools use ``FROZEN_NOW``."""
    for module in _PATCHED_MODULES:
        module.datetime = _FROZEN
