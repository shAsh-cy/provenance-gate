"""The provgate command line.

Responsibility: parse arguments and dispatch to gateway, pin, client, context,
approval and audit operations on a ``Services`` object built from the config
(``--config`` or ``PROVGATE_CONFIG``). Commands print results for an
operator; they must never print secret values or token hashes. A new client
token is printed exactly once, by ``client add``.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from mcp_relay.sandbox.probe import probe
from pydantic import ValidationError

from provgate.cli.doctor import (
    STANDARD_LABELERS,
    Finding,
    capability_lines,
    check_labelers,
    check_pins,
    check_secrets,
    check_state_dir,
    finding_lines,
)
from provgate.cli.services import (
    Services,
    ServicesFactory,
    ServicesUnavailableError,
    default_factory,
)
from provgate.config import GatewayConfig
from provgate.errors import ProvgateError
from provgate.gateway.tokens import TokenError, TokenScope
from provgate.ports import ApprovalRequest, PinStatus
from provgate.secrets.store import SecretError

CONFIG_ENV = "PROVGATE_CONFIG"
EXIT_OK, EXIT_FAIL, EXIT_USAGE = 0, 1, 2


class UsageError(Exception):
    """The command line is valid but cannot be carried out as given."""


@dataclass(frozen=True, slots=True)
class Runtime:
    factory: ServicesFactory
    config: Path | None

    def services(self) -> Services:
        if self.config is None:
            raise UsageError(f"no config: pass --config or set {CONFIG_ENV}")
        return self.factory(self.config)


type Handler = Callable[[argparse.Namespace, Runtime], int]


def _say(*lines: str) -> None:
    for line in lines:
        print(line)


# ---- doctor -------------------------------------------------------------------


def _doctor(_: argparse.Namespace, runtime: Runtime) -> int:
    _say(*capability_lines(probe()))
    if runtime.config is None:
        _say("", f"No config given (--config or {CONFIG_ENV}); config checks skipped.")
        return EXIT_OK
    try:
        config = GatewayConfig.load(runtime.config)
    except (OSError, ValidationError, ValueError) as exc:
        _say("", f"fail  config                   {type(exc).__name__} in {runtime.config}")
        return EXIT_FAIL
    findings = [
        *check_secrets(config),
        *check_state_dir(config),
        *check_labelers(config, STANDARD_LABELERS),
        *_pin_findings(config, runtime),
    ]
    _say("", f"Config checks for {runtime.config}", *finding_lines(findings))
    return EXIT_FAIL if any(f.level == "fail" for f in findings) else EXIT_OK


def _pin_findings(config: GatewayConfig, runtime: Runtime) -> list[Finding]:
    try:
        services = runtime.services()
    except ServicesUnavailableError:
        return [Finding("warn", "pins", "services are not wired; pin checks skipped")]
    states = {s.server_id: _state(s) for s in services.pins.statuses()}
    return check_pins(config, states, services.pins.approved_tool_names)


def _state(status: PinStatus) -> str:
    return "changed" if status.identity_changed else status.state


# ---- serve --------------------------------------------------------------------


def _parse_listen(value: str) -> tuple[str, int]:
    host, sep, port = value.rpartition(":")
    if not sep or not port.isdigit():
        raise UsageError("--http takes HOST:PORT")
    host = host.strip("[]")
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
    if not loopback:
        raise UsageError("the gateway binds loopback addresses only")
    return host, int(port)


def _serve(args: argparse.Namespace, runtime: Runtime) -> int:
    if args.http is None:
        return runtime.services().serve_stdio()
    host, port = _parse_listen(args.http)
    return runtime.services().serve_http(host, port)


# ---- pins ---------------------------------------------------------------------


def _printable(text: str) -> str:
    """Escape control characters from server-supplied text before it reaches a terminal."""
    return "".join(c if c == "\n" or c.isprintable() else repr(c)[1:-1] for c in text)


def _pin_list(_: argparse.Namespace, runtime: Runtime) -> int:
    _say(f"{'server':<24} {'state':<10} {'identity':<10} {'changes':<8} observed sha256")
    for status in runtime.services().pins.statuses():
        identity = "changed" if status.identity_changed else "same"
        digest = status.manifest_sha256 or "-"
        _say(
            f"{status.server_id:<24} {status.state:<10} {identity:<10}"
            f" {len(status.changes):<8} {digest}"
        )
    return EXIT_OK


def _pin_approve(args: argparse.Namespace, runtime: Runtime) -> int:
    runtime.services().pins.approve(args.server, args.sha256)
    _say(f"approved the observed manifest of {args.server} ({args.sha256})")
    return EXIT_OK


def _pin_diff(args: argparse.Namespace, runtime: Runtime) -> int:
    pins = runtime.services().pins
    status = pins.diff(args.server)
    _say(f"{status.server_id}: {status.state}")
    if status.identity_changed:
        _say("  identity changed (executable, arguments, environment names, URL or TLS)")
    for change in status.changes:
        _say(f"  {change.change:<8} {change.tool}: {', '.join(change.fields) or '-'}")
    _say(_printable(pins.diff_text(args.server)))
    if status.manifest_sha256 is not None:
        _say(f"observed manifest sha256: {status.manifest_sha256}")
        command = f"provgate pin approve {args.server} --sha256 {status.manifest_sha256}"
        _say(f"approve it with: {command}")
    return EXIT_OK


# ---- clients and contexts -----------------------------------------------------


def _client_add(args: argparse.Namespace, runtime: Runtime) -> int:
    scope: TokenScope = "operator" if args.operator else "mcp"
    token = runtime.services().clients.add(args.name, scope)
    _say(
        f"client {args.name} ({scope} scope)",
        f"token: {token}",
        "This token is shown once. Only its HMAC is stored.",
    )
    return EXIT_OK


def _client_remove(args: argparse.Namespace, runtime: Runtime) -> int:
    removed = runtime.services().clients.remove(args.name)
    _say(f"removed {args.name}" if removed else f"no client named {args.name}")
    return EXIT_OK if removed else EXIT_FAIL


def _context_reset(args: argparse.Namespace, runtime: Runtime) -> int:
    existed = runtime.services().contexts.reset(args.context)
    _say(f"reset {args.context}" if existed else f"{args.context} had no label; nothing to clear")
    return EXIT_OK


# ---- approvals ----------------------------------------------------------------


def _approval_line(request: ApprovalRequest) -> str:
    return _printable(
        f"{request.approval_id:<34} {request.status:<9} {request.server_id}/{request.tool}"
        f" rule={request.decision.rule} context={request.context_id}"
    )


def _approval_details(request: ApprovalRequest) -> list[str]:
    """Arguments (redacted by the gateway) and the flow path, for the operator to judge."""
    arguments = json.dumps(request.arguments, sort_keys=True, ensure_ascii=True)
    lines = [f"  arguments: {_printable(arguments)}"]
    for step in request.decision.path:
        label = step.label
        readers = label.readers.sorted()
        who = "any" if readers is None else ",".join(readers) or "none"
        lines.append(
            _printable(
                f"  path: {step.source} [{label.integrity.wire}, {label.confidentiality.wire},"
                f" readers={who}] {step.reason}"
            )
        )
    if request.batched:
        lines.append(f"  batched: {request.batched} more requests collapsed into this one")
    return lines


def _approvals_list(_: argparse.Namespace, runtime: Runtime) -> int:
    pending = runtime.services().approvals.pending()
    if not pending:
        _say("no pending approvals")
    for request in pending:
        _say(_approval_line(request), *_approval_details(request))
    return EXIT_OK


def _approvals_approve(args: argparse.Namespace, runtime: Runtime) -> int:
    _say(_approval_line(runtime.services().approvals.approve(args.id)))
    return EXIT_OK


def _approvals_deny(args: argparse.Namespace, runtime: Runtime) -> int:
    _say(_approval_line(runtime.services().approvals.deny(args.id)))
    return EXIT_OK


# ---- audit --------------------------------------------------------------------


def _audit_verify(args: argparse.Namespace, runtime: Runtime) -> int:
    result = runtime.services().audit.verify(args.expected_head)
    if result.ok:
        _say(f"ok: {result.records} records verify")
        if result.head is not None:
            _say(f"head: {result.head} (keep this off the host; pass it as --expected-head)")
        return EXIT_OK
    if result.earliest_invalid is not None:
        _say(f"fail: chain breaks at record index {result.earliest_invalid} of {result.records}")
    if result.reason is not None:
        _say(f"fail: {result.reason}")
    return EXIT_FAIL


def _audit_tail(args: argparse.Namespace, runtime: Runtime) -> int:
    for record in runtime.services().audit.tail(args.n):
        _say(record.to_line())
    return EXIT_OK


# ---- parser -------------------------------------------------------------------


def _group(
    sub: argparse._SubParsersAction[argparse.ArgumentParser], name: str, text: str
) -> argparse._SubParsersAction[argparse.ArgumentParser]:
    parser = sub.add_parser(name, help=text)
    return parser.add_subparsers(dest=f"{name}_command", required=True)


def _command(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
    name: str,
    text: str,
    handler: Handler,
    *positionals: str,
) -> argparse.ArgumentParser:
    parser = sub.add_parser(name, help=text)
    for positional in positionals:
        parser.add_argument(positional)
    parser.set_defaults(handler=handler)
    return parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="provgate", description="Information-flow-control gateway for MCP."
    )
    parser.add_argument("--config", type=Path, help=f"gateway config (default ${CONFIG_ENV})")
    sub = parser.add_subparsers(dest="command", required=True)
    _command(sub, "doctor", "print the sandbox capability table and config checks", _doctor)
    serve = _command(sub, "serve", "run the gateway on stdio, or on HTTP with --http", _serve)
    serve.add_argument("--http", metavar="HOST:PORT", help="serve HTTP on a loopback address")
    pin = _group(sub, "pin", "pinned server manifests")
    _command(pin, "list", "pin state of every server", _pin_list)
    approve = _command(
        pin, "approve", "approve the observed manifest shown by diff", _pin_approve, "server"
    )
    approve.add_argument(
        "--sha256",
        required=True,
        help="the observed manifest SHA-256 printed by `pin diff`; refused if it changed since",
    )
    _command(pin, "diff", "differences from the approved manifest", _pin_diff, "server")
    client = _group(sub, "client", "HTTP client tokens")
    add = _command(client, "add", "issue a token (printed once)", _client_add, "name")
    add.add_argument("--operator", action="store_true", help="token for events and approvals")
    _command(client, "remove", "revoke a client's token", _client_remove, "name")
    context = _group(sub, "context", "mode B context labels")
    _command(context, "reset", "clear one context label", _context_reset, "context")
    approvals = _group(sub, "approvals", "pending approvals")
    _command(approvals, "list", "list pending approvals", _approvals_list)
    _command(approvals, "approve", "approve one exact call", _approvals_approve, "id")
    _command(approvals, "deny", "deny a pending approval", _approvals_deny, "id")
    audit = _group(sub, "audit", "the audit log")
    verify = _command(audit, "verify", "verify the hash chain and the keyed head", _audit_verify)
    verify.add_argument(
        "--expected-head",
        default=None,
        metavar="SEQ:HASH",
        help="a head printed by an earlier verify, kept off this host; it must still be in the log",
    )
    tail = _command(audit, "tail", "print the latest records", _audit_tail)
    tail.add_argument("-n", type=int, default=20, help="number of records")
    return parser


def _config_path(args: argparse.Namespace) -> Path | None:
    if args.config is not None:
        return Path(args.config)
    env = os.environ.get(CONFIG_ENV)
    return Path(env) if env else None


_FAILURES = (
    UsageError,
    ServicesUnavailableError,
    ProvgateError,
    LookupError,
    TokenError,
    SecretError,
    ValueError,
)


def main(argv: Sequence[str] | None = None, services: ServicesFactory | None = None) -> int:
    args = build_parser().parse_args(argv)
    runtime = Runtime(services or default_factory, _config_path(args))
    handler: Handler = args.handler
    try:
        return handler(args, runtime)
    except _FAILURES as exc:
        print(f"error: {_describe(exc)}", file=sys.stderr)
        return EXIT_USAGE if isinstance(exc, UsageError) else EXIT_FAIL


def _describe(exc: Exception) -> str:
    if isinstance(exc, ProvgateError):
        return exc.code.value
    if isinstance(exc, ServicesUnavailableError):
        return "services are not wired (provgate.gateway.wiring is missing)"
    if isinstance(exc, (UsageError, TokenError, SecretError)):
        return str(exc)
    return type(exc).__name__


if __name__ == "__main__":
    sys.exit(main())
