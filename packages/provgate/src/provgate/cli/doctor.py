"""``provgate doctor``: the sandbox capability table and config checks.

Responsibility: print what the kernel grants an unprivileged user, then, when
a config is given, check it: the secrets file is a regular file of ours with
mode 600 and every ``secret://`` handle in the config resolves; the state
directory is ours and closed to group and others; no tool spec names an
unknown labeler; and, when services are available, every server has an
approved pin and every configured tool spec names a tool the pin knows.
Findings name files, servers, tools and handles, never secret values. It must
not change any file.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from mcp_relay.sandbox.probe import Capability

from provgate.config import GatewayConfig, HttpTransport, ServerConfig
from provgate.labelers.registry import unknown_labelers
from provgate.secrets.store import SecretError, SecretStore, is_handle

STANDARD_LABELERS = frozenset({"filesystem", "fetch", "git", "email"})


@dataclass(frozen=True, slots=True)
class Finding:
    level: Literal["ok", "warn", "fail"]
    subject: str
    message: str


def capability_lines(capabilities: Iterable[Capability]) -> list[str]:
    lines = ["Sandbox capabilities on this host", f"{'protection':<24} {'available':<10} detail"]
    for cap in capabilities:
        lines.append(f"{cap.protection:<24} {'yes' if cap.available else 'no':<10} {cap.detail}")
    return lines


def _handles(server: ServerConfig) -> list[str]:
    transport = server.transport
    values = transport.headers if isinstance(transport, HttpTransport) else transport.env
    return sorted(v for v in values.values() if is_handle(v))


def check_secrets(config: GatewayConfig) -> list[Finding]:
    handles = [(s.id, h) for s in config.servers for h in _handles(s)]
    if config.secrets_file is None:
        if handles:
            return [Finding("fail", "secrets", "handles are used but secrets_file is not set")]
        return [Finding("ok", "secrets", "no secrets file configured and no handles used")]
    try:
        store = SecretStore(Path(config.secrets_file).expanduser())
    except SecretError as exc:
        return [Finding("fail", "secrets", str(exc))]
    findings = [Finding("ok", "secrets", f"{len(store.names())} names, mode 600")]
    known = set(store.names())
    for server_id, handle in handles:
        if handle.removeprefix("secret://") not in known:
            findings.append(Finding("fail", f"server {server_id}", f"{handle} does not resolve"))
    return findings


def check_state_dir(config: GatewayConfig) -> list[Finding]:
    path = Path(config.state_dir).expanduser()
    try:
        info = path.lstat()
    except FileNotFoundError:
        return [Finding("warn", "state_dir", f"{path} does not exist yet")]
    if not stat.S_ISDIR(info.st_mode):
        return [Finding("fail", "state_dir", f"{path} is not a directory")]
    if info.st_uid != os.getuid():
        return [Finding("fail", "state_dir", f"{path} is not owned by the current user")]
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o077:
        return [Finding("fail", "state_dir", f"{path} has mode {mode:o}, must be 700")]
    return [Finding("ok", "state_dir", f"{path} mode {mode:o}")]


def check_labelers(config: GatewayConfig, names: frozenset[str]) -> list[Finding]:
    findings = []
    for server in config.servers:
        for name in unknown_labelers(server, names):
            findings.append(Finding("fail", f"server {server.id}", f"unknown labeler {name!r}"))
    return findings or [Finding("ok", "labelers", "every tool spec names a known labeler")]


def check_pins(
    config: GatewayConfig,
    states: dict[str, str],
    approved_tools: Callable[[str], list[str]],
) -> list[Finding]:
    findings = []
    for server in config.servers:
        state = states.get(server.id, "unpinned")
        if state != "match":
            findings.append(Finding("warn", f"server {server.id}", f"pin state {state}"))
            continue
        known = set(approved_tools(server.id))
        for tool in sorted(set(server.tools) - known):
            findings.append(
                Finding("warn", f"server {server.id}", f"sink spec for unknown tool {tool!r}")
            )
    return findings or [Finding("ok", "pins", "every server is pinned")]


def finding_lines(findings: Iterable[Finding]) -> list[str]:
    return [f"{f.level:<5} {f.subject:<24} {f.message}" for f in findings]
