"""``provgate doctor``: the sandbox capability table and config checks.

Responsibility: print what the kernel grants an unprivileged user, then, when
a config is given, check it: the secrets file is a regular file of ours with
mode 600 and every ``secret://`` handle in the config resolves; the state
directory is ours and no other user can write to it; the Cedar schema and
policies load; the ids, commands, directories, URLs and sandboxes of the
servers can be used; no tool spec names an unknown labeler; and, when services
are available, every server has an approved pin and every configured tool spec
names a tool the pin knows. What would stop ``serve`` is a ``fail``.
Findings name files, servers, tools and handles, never secret values. It must
not change any file.
"""

from __future__ import annotations

import shutil
import socket
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from mcp_relay.errors import RegistryError
from mcp_relay.registry import UpstreamRegistry
from mcp_relay.sandbox.plan import Capabilities, plan
from mcp_relay.sandbox.probe import Capability
from mcp_relay.sandbox.spec import SandboxSpec
from mcp_relay.transports import HttpUpstream
from mcp_relay.transports.http import check_url

from provgate.cli.services import netloc
from provgate.cli.state_dir import StateDirError, check_access
from provgate.config import GatewayConfig, HttpTransport, ServerConfig
from provgate.labelers.registry import unknown_labelers
from provgate.policy.cedar import CedarLoadError, load_policies
from provgate.secrets.store import SecretError, SecretStore, is_handle

STANDARD_LABELERS = frozenset({"filesystem", "fetch", "git", "email"})


DAMAGE = (ValueError, LookupError, TypeError)
"""What reading a stored file raises when its content is not what the gateway wrote."""
CONNECT_SECONDS = 2.0

type Level = Literal["ok", "warn", "fail"]


@dataclass(frozen=True, slots=True)
class Finding:
    level: Level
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


def resolve(value: str, root: Path) -> Path:
    """A path in the config, as the gateway resolves it: from the config's directory."""
    return root / Path(value).expanduser()


def check_secrets(config: GatewayConfig, root: Path) -> list[Finding]:
    handles = [(s.id, h) for s in config.servers for h in _handles(s)]
    if config.secrets_file is None:
        if handles:
            return [Finding("fail", "secrets", "handles are used but secrets_file is not set")]
        return [Finding("ok", "secrets", "no secrets file configured and no handles used")]
    try:
        store = SecretStore(resolve(config.secrets_file, root))
    except SecretError as exc:
        return [Finding("fail", "secrets", str(exc))]
    findings = [Finding("ok", "secrets", f"{len(store.names())} names, mode 600")]
    known = set(store.names())
    for server_id, handle in handles:
        if handle.removeprefix("secret://") not in known:
            findings.append(Finding("fail", f"server {server_id}", f"{handle} does not resolve"))
    return findings


def check_policies(config: GatewayConfig, root: Path) -> list[Finding]:
    directory = root / config.policy.cedar_dir
    try:
        loaded = load_policies(directory)
    except (OSError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, CedarLoadError) else type(exc).__name__
        return [Finding("fail", "policies", f"{directory}: {' '.join(reason.split())}")]
    return [Finding("ok", "policies", f"{len(loaded.policy_ids)} policies in {directory}")]


def check_servers(config: GatewayConfig, root: Path) -> list[Finding]:
    """The server ids, and the programs, directories and URLs the servers name.

    A missing program or working directory stops ``serve``, so it fails. A
    server at a URL may be started later: silence there is a warning."""
    findings = _registry_findings(config)
    for server in config.servers:
        subject, transport = f"server {server.id}", server.transport
        if isinstance(transport, HttpTransport):
            findings += _url_findings(subject, transport.url)
            continue
        if shutil.which(transport.command) is None:
            findings.append(Finding("fail", subject, f"no program {transport.command!r}"))
        if transport.cwd is not None and not resolve(transport.cwd, root).is_dir():
            path = resolve(transport.cwd, root)
            findings.append(Finding("fail", subject, f"cwd {path} is not a directory"))
        for path in (
            resolve(p, root) for p in (*transport.sandbox.read_only, *transport.sandbox.read_write)
        ):
            if not path.exists():
                findings.append(Finding("warn", subject, f"{path} does not exist"))
    return findings


def _registry_findings(config: GatewayConfig) -> list[Finding]:
    """What the relay's registry refuses: a repeated or invalid id, too many servers."""
    try:
        UpstreamRegistry([HttpUpstream(s.id, "http://127.0.0.1/") for s in config.servers])
    except RegistryError as exc:
        subject = "servers" if exc.server_id == "*" else f"server {exc.server_id}"
        return [Finding("fail", subject, exc.detail)]
    return []


def _url_findings(subject: str, url: str) -> list[Finding]:
    """Opens and closes a connection; sends nothing. The URL itself is not printed."""
    try:
        check_url(url)
        parts = urlsplit(url)
        host = parts.hostname or ""
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as exc:
        return [Finding("fail", subject, str(exc))]
    try:
        socket.create_connection((host, port), CONNECT_SECONDS).close()
    except (OSError, UnicodeError) as exc:
        reason = getattr(exc, "strerror", None) or "no answer in time"
        return [Finding("warn", subject, f"cannot connect to {netloc(host, port)}: {reason}")]
    return []


def check_sandboxes(config: GatewayConfig, offered: Capabilities) -> list[Finding]:
    """What each server's sandbox asks for and this host does not offer."""
    findings = []
    for server in config.servers:
        if isinstance(server.transport, HttpTransport):
            continue
        box = server.transport.sandbox
        planned = plan(SandboxSpec(mode=box.mode, network=box.network), offered)
        if planned.missing:
            text = f"{box.mode} sandbox: this host does not offer {', '.join(planned.missing)}"
            level: Level = "fail" if planned.refuse else "warn"
            findings.append(Finding(level, f"server {server.id}", text))
    return findings


def check_state_dir(config: GatewayConfig, root: Path) -> list[Finding]:
    path = resolve(config.state_dir, root)
    try:
        access = check_access(path)
    except NotADirectoryError:
        return [Finding("fail", "state_dir", f"{path} is not a directory")]
    except StateDirError as exc:
        return [Finding("fail", "state_dir", f"{exc}; {exc.step}")]
    except OSError as exc:
        return [Finding("fail", "state_dir", f"{exc.filename}: {exc.strerror}")]
    if access is None:
        return [Finding("warn", "state_dir", f"{path} does not exist yet")]
    warnings = [Finding("warn", "state_dir", text) for text in access.warnings]
    return warnings or [Finding("ok", "state_dir", f"{path} mode {access.mode:o}")]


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
