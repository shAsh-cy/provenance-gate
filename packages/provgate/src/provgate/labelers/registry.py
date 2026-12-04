"""The labeler registry, compiled once at startup from the gateway config.

Responsibility: map every ``(server, tool)`` pair to its sink spec and its
labeler (a named labeler when the spec names one, otherwise a
``DefaultLabeler`` compiled from the spec), and build the standard named
labelers from ``LabelerSettings``. Lookups on the hot path are one dictionary
access. It must not label results itself, and it refuses a config that names
a labeler nobody registered.

``LabelerSettings`` holds the parameters the standard labelers need (trusted
filesystem roots, the mailbox owner, the sender allow-list). The gateway
config schema has no place for them yet, so the wiring loads them from their
own file or passes defaults; the defaults trust nothing.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict

from provgate.config import GatewayConfig, ServerConfig, ToolSpec
from provgate.labelers.base import PinView
from provgate.labelers.default import DefaultLabeler
from provgate.labelers.email import EmailLabeler
from provgate.labelers.fetch import FetchLabeler
from provgate.labelers.filesystem import DEFAULT_PATH_ARGS, FilesystemLabeler
from provgate.labelers.git import DEFAULT_METADATA_FIELDS, GitLabeler
from provgate.ports import Labeler


class UnknownLabelerError(ValueError):
    """A tool spec names a labeler that is not registered."""


class LabelerSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    filesystem_trusted_roots: tuple[str, ...] = ()
    filesystem_path_args: tuple[str, ...] = DEFAULT_PATH_ARGS
    git_metadata_fields: tuple[str, ...] = DEFAULT_METADATA_FIELDS
    git_metadata_tools: tuple[str, ...] = ()
    email_owner: str | None = None
    """Mailbox owner; defaults to the gateway principal."""
    email_sender_allow_list: tuple[str, ...] = ()


def standard_labelers(settings: LabelerSettings, principal: str) -> dict[str, Labeler]:
    """The named labelers a tool spec can refer to with ``labeler:``."""
    return {
        "filesystem": FilesystemLabeler(
            settings.filesystem_trusted_roots, principal, settings.filesystem_path_args
        ),
        "fetch": FetchLabeler(),
        "git": GitLabeler(settings.git_metadata_fields, settings.git_metadata_tools),
        "email": EmailLabeler(settings.email_owner or principal, settings.email_sender_allow_list),
    }


@dataclass(frozen=True, slots=True)
class Compiled:
    """The spec and labeler of one tool."""

    spec: ToolSpec
    labeler: Labeler


class LabelerRegistry:
    """Bounded by the config: one entry per configured tool plus one per server."""

    __slots__ = ("_defaults", "_tools")

    def __init__(
        self, tools: Mapping[tuple[str, str], Compiled], defaults: Mapping[str, Compiled]
    ) -> None:
        self._tools = dict(tools)
        self._defaults = dict(defaults)

    @staticmethod
    def compile(
        config: GatewayConfig, named: Mapping[str, Labeler], pins: PinView
    ) -> LabelerRegistry:
        tools: dict[tuple[str, str], Compiled] = {}
        defaults: dict[str, Compiled] = {}
        for server in config.servers:
            defaults[server.id] = _compile(server.default_tool, named, pins)
            for name, spec in server.tools.items():
                tools[(server.id, name)] = _compile(spec, named, pins)
        return LabelerRegistry(tools, defaults)

    def lookup(self, server_id: str, tool: str) -> Compiled:
        """The compiled entry; KeyError for a server that is not configured."""
        found = self._tools.get((server_id, tool))
        return found if found is not None else self._defaults[server_id]

    def server_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._defaults))


def _compile(spec: ToolSpec, named: Mapping[str, Labeler], pins: PinView) -> Compiled:
    if spec.labeler is None:
        return Compiled(spec, DefaultLabeler(spec, pins))
    if spec.labeler not in named:
        raise UnknownLabelerError(f"unknown labeler {spec.labeler!r}")
    return Compiled(spec, named[spec.labeler])


def unknown_labelers(server: ServerConfig, names: frozenset[str]) -> list[str]:
    """Labeler names a server's specs use that are not in ``names`` (for doctor)."""
    specs = [server.default_tool, *server.tools.values()]
    return sorted({s.labeler for s in specs if s.labeler is not None and s.labeler not in names})
