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

from provgate_console.shapes import JsonObject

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
    """What the page and the terminal show. ``message`` says what happened,
    ``next_step`` what a person does about it, ``fix`` the command for it."""

    state: LinkState
    url: str
    message: str
    next_step: str | None = None
    fix: str | None = None
    gateway_version: str | None = None
    mode: str | None = None
    retry_in_s: float | None = None

    def to_json(self, dropped: int) -> JsonObject:
        return {
            "state": self.state,
            "url": self.url,
            "message": self.message,
            "next_step": self.next_step,
            "fix": self.fix,
            "gateway_version": self.gateway_version,
            "mode": self.mode,
            "retry_in_s": self.retry_in_s,
            "dropped": dropped,
        }


@dataclass(frozen=True, slots=True)
class Launch:
    """How this console was started, as far as a restart has to repeat it."""

    arguments: tuple[str, ...]
    token_file: str | None = None
    config_in_environment: bool = False


@dataclass(frozen=True, slots=True)
class Fixes:
    """The command for each state a person has to fix. Run from the repository root."""

    start_gateway: str
    new_token: str
    same_version: str
    list_waiting: str
    listing: str
    """``list_waiting`` in short, for a sentence."""
    # What to fill in by hand before running any of them.
    fill_in: str | None


CONFIG_PLACEHOLDER = "GATEWAY_CONFIG"
_FILL_IN = f"Put the path of the gateway's config file in place of {CONFIG_PLACEHOLDER}."


def fixes_for(gateway: GatewayAddress, launch: Launch) -> Fixes:
    """The console does not know the gateway's config file. ``provgate`` finds it by
    itself only when PROVGATE_CONFIG is set; otherwise the commands have a placeholder."""
    known = launch.config_in_environment
    provgate = (
        "uv run provgate" if known else f"PROVGATE_CONFIG={CONFIG_PLACEHOLDER} uv run provgate"
    )
    start = f"{provgate} serve --http {shlex.quote(gateway.netloc)}"
    return Fixes(
        start_gateway=start,
        new_token=_new_token(provgate, launch),
        list_waiting=_with_token(launch, f"{provgate} {_listing(gateway)}"),
        listing=f"provgate {_listing(gateway)}",
        same_version=f"uv sync --frozen && {start}",
        fill_in=None if known else _FILL_IN,
    )


def _listing(gateway: GatewayAddress) -> str:
    """Names this gateway: the port in its config file may be another program's, which
    would then get the operator token."""
    return f"approvals list --gateway {shlex.quote(gateway.netloc)}"


def _with_token(launch: Launch, command: str) -> str:
    """The command, given the token from the console's token file if it has one."""
    if launch.token_file is None:
        return command
    return f'PROVGATE_TOKEN="$(cat {shlex.quote(launch.token_file)})" {command}'


def _new_token(provgate: str, launch: Launch) -> str:
    """Issue a token and start the console again as it was started. The token goes
    through a shell variable to the environment or the token file: it is not printed
    and is in no argument list. Without a token the console is not started."""
    issue = f"{provgate} client add console --operator | sed -n 's/^token: //p'"
    serve = "uv run provgate-console serve " + shlex.join(launch.arguments)
    if launch.token_file is None:
        use = f'PROVGATE_TOKEN="$T" {serve}'
    else:
        file = shlex.quote(launch.token_file)
        use = f'(umask 077; printf "%s\\n" "$T" >{file}) && {serve} --token-file {file}'
    return (
        f'{provgate} client remove console >/dev/null 2>&1; (T="$({issue})"; [ -n "$T" ] && {use})'
    )
