"""The state of the console's connection to the gateway.

Responsibility: the value shown to the browser and the terminal, with the
exact command that fixes each state. The commands are built from the console's
own options only: text received from the gateway must never reach ``fix``,
because a person is meant to paste it into a shell.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from typing import Literal

from provgate_console.contract import JsonObject

type LinkState = Literal[
    "connecting",
    "connected",
    "unreachable",
    "token_rejected",
    "token_missing",
    "version_mismatch",
]


@dataclass(frozen=True, slots=True)
class GatewayAddress:
    host: str
    port: int

    @property
    def netloc(self) -> str:
        name = f"[{self.host}]" if ":" in self.host else self.host
        return f"{name}:{self.port}"

    @property
    def url(self) -> str:
        return f"http://{self.netloc}"


@dataclass(frozen=True, slots=True)
class LinkStatus:
    state: LinkState
    url: str
    gateway_version: str | None = None
    mode: str | None = None
    retry_in_s: float | None = None
    fix: str | None = None

    def to_json(self) -> JsonObject:
        return {
            "state": self.state,
            "url": self.url,
            "gateway_version": self.gateway_version,
            "mode": self.mode,
            "retry_in_s": self.retry_in_s,
            "fix": self.fix,
        }


@dataclass(frozen=True, slots=True)
class Fixes:
    """The command for each state a person has to fix. Run from the repository root."""

    start_gateway: str
    new_token: str
    same_version: str


def fixes_for(gateway: GatewayAddress, console_port: int) -> Fixes:
    start = f"uv run provgate serve --http {shlex.quote(gateway.netloc)}"
    issue = "uv run provgate client add console --operator | sed -n 's/^token: //p'"
    return Fixes(
        start_gateway=start,
        # The token goes from one process to the other through the environment:
        # it is not printed and is in no argument list.
        new_token=(
            "uv run provgate client remove console >/dev/null 2>&1; "
            f'PROVGATE_TOKEN="$({issue})" uv run provgate-console serve '
            f"--gateway {shlex.quote(gateway.url)} --port {console_port}"
        ),
        same_version=f"uv sync --frozen && {start}",
    )
