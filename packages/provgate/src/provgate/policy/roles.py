"""Do the argument roles and recipients in a config fit the server's tools (ADR 0076)?

Responsibility: compare the names in ``arg_roles``, and the arguments that
``recipient_args`` start at, with the arguments a tool's input schema
declares, and say in one sentence what is wrong. A recipient path the tool does
not have reads no recipient. Only the argument a path starts at is checked, not
what is inside it and not whether it names readers. A role for an
argument the tool does not have is a typing error: the argument it was meant
for stays ``authority``, and a client could send one under the wrong name. A
tool whose schema lists no ``properties`` says nothing about its arguments, so
it is not checked. It must not read files or decide a call.
"""

from __future__ import annotations

from collections.abc import Sequence

from mcp_relay.types import ToolDef

from provgate.config import ServerConfig
from provgate.jsonpath import parse


def role_problem(server: ServerConfig, tools: Sequence[ToolDef]) -> str | None:
    """One sentence on a role or recipient of ``server`` that its tool lacks, or None."""
    for tool in tools:
        spec = server.tools.get(tool.name)
        arguments = tool.input_schema.get("properties")
        if spec is None or not isinstance(arguments, dict):
            continue
        named = [("arg_roles", name) for name in spec.arg_roles]
        paths = [parse(recipient.path) for recipient in spec.recipient_args]
        named += [("recipient_args", str(path[0])) for path in paths if path]
        for field, name in named:
            if name not in arguments:
                return (
                    f"server {server.id}: {field} of {tool.name} names {name!r}, but the tool "
                    f"has no such argument (it has {', '.join(sorted(arguments)) or 'none'})"
                )
    return None
