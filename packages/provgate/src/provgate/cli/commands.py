"""The commands of ``provgate``.

Responsibility: parse arguments and dispatch to gateway, pin, client, context,
approval and audit operations on a ``Services`` object built from the config
(``--config`` or ``PROVGATE_CONFIG``). Commands print results for an
operator; they must never print secret values or token hashes. A new client
token is printed exactly once, by ``client add``. A command that cannot be
carried out prints one sentence and the next step (``provgate.cli.failures``)
and exits non-zero.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import shlex
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from mcp_relay.sandbox.probe import launch_capabilities, probe

from provgate.audit.anchor import AnchorError, Head
from provgate.cli.doctor import (
    DAMAGE,
    STANDARD_LABELERS,
    Finding,
    capability_lines,
    check_labelers,
    check_pins,
    check_policies,
    check_sandboxes,
    check_secrets,
    check_servers,
    check_state_dir,
    finding_lines,
)
from provgate.cli.failures import (
    CONFIG_ENV,
    CONFIG_FAILURES,
    FAILURES,
    CliError,
    UsageError,
    audit_damaged,
    config_failure,
    explain,
    load_config,
    no_config,
)
from provgate.cli.services import (
    Services,
    ServicesFactory,
    ServicesUnavailableError,
    default_factory,
)
from provgate.cli.state import check_state
from provgate.cli.state_dir import StateDirError, check_access
from provgate.config import GatewayConfig
from provgate.gateway.tokens import TokenError, TokenScope
from provgate.pins.store import PinError
from provgate.ports import ApprovalRequest, ArgLabel, PinStatus
from provgate.printable import one_line

EXIT_OK, EXIT_FAIL, EXIT_USAGE = 0, 1, 2


ON_A_GATEWAY = ("approvals", "context")
"""The command groups that send the operator token to a running gateway."""


@dataclass(frozen=True, slots=True)
class Runtime:
    factory: ServicesFactory
    config: Path | None
    gateway: str | None = None
    """The --gateway option of a command on a running gateway."""

    def services(self, *, writes: bool) -> Services:
        """The services of a command. One that changes something, or has the gateway do
        so, is refused when another user can change ``state_dir``; others are warned."""
        services = self.build()
        try:
            access = check_access(services.state_path)
            warnings = () if access is None else access.warnings
        except StateDirError as exc:
            if writes:
                raise
            warnings = (f"{exc.problem} Next: {exc.step}",)
        for text in warnings:
            print(f"warning: {text}", file=sys.stderr)
        return services

    def build(self) -> Services:
        """The services without a look at ``state_dir``."""
        if self.config is None:
            raise no_config()
        try:
            services = self.factory(self.config)
        except CONFIG_FAILURES as exc:
            raise config_failure(self.config, exc, self.command) from exc
        if self.gateway is not None:
            services.use_gateway(*_parse_gateway(self.gateway))
        return services

    def command(self, *words: str) -> str:
        """A ``provgate`` command line for the same config and gateway, ready to paste."""
        named = self.config is None or os.environ.get(CONFIG_ENV) == str(self.config)
        config = [] if named else ["--config", str(self.config)]
        asks = self.gateway is not None and words[0] in ON_A_GATEWAY
        gateway = ["--gateway", str(self.gateway)] if asks else []
        return shlex.join(["provgate", *config, *words, *gateway])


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
        config = load_config(runtime.config, runtime.command)
    except CliError as exc:
        _say("", f"fail  config   {type(exc.__cause__).__name__} in {runtime.config}")
        raise
    root = runtime.config.expanduser().resolve().parent
    findings = [
        *check_secrets(config, root),
        *check_state_dir(config, root),
        *check_policies(config, root),
        *check_servers(config, root),
        *check_sandboxes(config, launch_capabilities()),
        *check_labelers(config, STANDARD_LABELERS),
        *_pin_findings(config, runtime),
        *check_state(config, root, runtime.command("audit", "verify")),
    ]
    _say("", f"Config checks for {runtime.config}", *finding_lines(findings))
    return EXIT_FAIL if any(f.level == "fail" for f in findings) else EXIT_OK


def _pin_findings(config: GatewayConfig, runtime: Runtime) -> list[Finding]:
    try:
        services = runtime.build()
        states = {s.server_id: _state(s) for s in services.pins.statuses()}
        return check_pins(config, states, services.pins.approved_tool_names)
    except ServicesUnavailableError as exc:
        return [Finding("warn", "pins", f"{exc}; pin checks skipped")]
    except (OSError, *DAMAGE) as exc:
        return [Finding("fail", "pins", f"the pin files cannot be read ({type(exc).__name__})")]


def _state(status: PinStatus) -> str:
    return "changed" if status.identity_changed else status.state


# ---- serve --------------------------------------------------------------------


MAX_PORT = 65535


def _parse_listen(value: str, runtime: Runtime) -> tuple[str, int]:
    step = f"use `{runtime.command('serve', '--http', '127.0.0.1:8787')}`"
    return _loopback(value, "--http", "the gateway binds loopback addresses only.", step)


def _parse_gateway(value: str) -> tuple[str, int]:
    """Where to send the operator token. The operator routes have no TLS, so the
    token goes to this host only. The form the console takes, a URL, is accepted too."""
    refusal = "--gateway takes a loopback address only, since the token is sent in clear."
    step = "pass the address the gateway was started with, as in `--gateway 127.0.0.1:8787`"
    return _loopback(value.removeprefix("http://"), "--gateway", refusal, step)


def _loopback(value: str, option: str, refusal: str, step: str) -> tuple[str, int]:
    host, sep, port = value.rpartition(":")
    if not sep or not (port.isascii() and port.isdigit()):
        raise UsageError(f"{option} takes HOST:PORT.", step)
    if not 1 <= int(port[:6]) <= MAX_PORT:
        raise UsageError(f"{option} takes a port from 1 to {MAX_PORT}.", step)
    host = host.strip("[]")
    try:
        loopback = "%" not in host and ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
    if not loopback:
        raise UsageError(refusal, step)
    return host, int(port)


def _serve(args: argparse.Namespace, runtime: Runtime) -> int:
    if args.http is None:
        return runtime.services(writes=True).serve_stdio()
    host, port = _parse_listen(args.http, runtime)
    return runtime.services(writes=True).serve_http(host, port)


# ---- pins ---------------------------------------------------------------------


def _printable(text: str) -> str:
    """``text`` with its own line breaks; every other control character is escaped."""
    return "\n".join(map(one_line, text.split("\n")))


def _pin_list(_: argparse.Namespace, runtime: Runtime) -> int:
    pins = runtime.services(writes=False).pins
    statuses, unseen = pins.statuses(), pins.unseen()
    _say(f"{'server':<24} {'state':<10} {'identity':<10} {'changes':<8} observed sha256")
    for status in statuses:
        identity = "changed" if status.identity_changed else "same"
        digest = status.manifest_sha256 or "-"
        _say(
            f"{status.server_id:<24} {status.state:<10} {identity:<10}"
            f" {len(status.changes):<8} {digest}"
        )
    for server_id in unseen:
        _say(_guidance(_unseen(server_id, runtime)))
    return EXIT_OK


def _unseen(server_id: str, runtime: Runtime) -> CliError:
    """Why there is nothing to review or approve, and how it comes to be there."""
    return CliError(
        f"the gateway has not seen a server {server_id} yet: no gateway ran with it, or the"
        " server has not answered so far.",
        "start the gateway, connect a client, wait until the server is up and let the client"
        " list the tools again, then review them with"
        f" `{runtime.command('pin', 'diff', server_id)}`",
    )


def _guidance(exc: CliError) -> str:
    """What an error says, for a command that succeeds."""
    return f"{exc.problem} Next: {exc.step}"


def _check_server(server_id: str, runtime: Runtime) -> None:
    """Refuse a server that has no observed manifest and that the config does not name."""
    if runtime.config is None:
        raise no_config()
    known = [s.id for s in load_config(runtime.config, runtime.command).servers]
    if server_id not in known:
        names = ", ".join(known) or "none"
        raise CliError(
            f"the config names no server {server_id}.",
            f"use the id of a server in {runtime.config}; it names {names}",
        )


def _pin_approve(args: argparse.Namespace, runtime: Runtime) -> int:
    pins = runtime.services(writes=True).pins
    try:
        pins.approve(args.server, args.sha256)
    except PinError as exc:
        review = f"`{runtime.command('pin', 'diff', args.server)}`"
        if pins.diff(args.server).manifest_sha256 is None:
            _check_server(args.server, runtime)
            raise _unseen(args.server, runtime) from exc
        raise CliError(
            f"the observed manifest of {args.server} is not the one given.",
            f"review what the server offers now with {review}, which prints its sha256",
        ) from exc
    _say(f"approved the observed manifest of {args.server} ({args.sha256})")
    return EXIT_OK


def _pin_diff(args: argparse.Namespace, runtime: Runtime) -> int:
    pins = runtime.services(writes=False).pins
    status = pins.diff(args.server)
    if status.manifest_sha256 is None:
        _check_server(args.server, runtime)
        _say(f"{status.server_id}: {status.state}", _guidance(_unseen(args.server, runtime)))
        return EXIT_OK
    _say(f"{status.server_id}: {status.state}")
    if status.identity_changed:
        _say("  identity changed (executable, arguments, environment names, URL or TLS)")
    for change in status.changes:
        _say(f"  {change.change:<8} {one_line(change.tool)}: {', '.join(change.fields) or '-'}")
    _say(_printable(pins.diff_text(args.server)))
    _say(f"observed manifest sha256: {status.manifest_sha256}")
    command = runtime.command("pin", "approve", args.server, "--sha256", status.manifest_sha256)
    _say(f"approve it with: {command}")
    return EXIT_OK


# ---- clients and contexts -----------------------------------------------------


def _client_add(args: argparse.Namespace, runtime: Runtime) -> int:
    scope: TokenScope = "operator" if args.operator else "mcp"
    clients = runtime.services(writes=True).clients
    try:
        token = clients.add(args.name, scope)
    except TokenError as exc:
        raise _client_name_failure(exc, args, runtime) from exc
    _say(
        f"client {args.name} ({scope} scope)",
        f"token: {token}",
        "This token is shown once. Only its HMAC is stored.",
    )
    return EXIT_OK


def _flags(operator: bool) -> list[str]:
    return ["--operator"] if operator else []


def _client_name_failure(exc: TokenError, args: argparse.Namespace, runtime: Runtime) -> CliError:
    held = runtime.build().clients.scope(args.name)
    if held is not None:
        remove = runtime.command("client", "remove", args.name)
        again = runtime.command("client", "add", args.name, *_flags(held == "operator"))
        return CliError(
            f"{exc}.",
            f"choose another name, or, to replace its token, run `{remove}` and then `{again}`",
        )
    example = runtime.command("client", "add", "my-client", *_flags(args.operator))
    return CliError(
        "a client name has 1 to 64 lowercase letters, digits, `-` and `_`, and starts with a"
        " letter or a digit.",
        f"choose such a name, as in `{example}`",
    )


def _client_remove(args: argparse.Namespace, runtime: Runtime) -> int:
    if not runtime.services(writes=True).clients.remove(args.name):
        raise CliError(
            f"there is no client named {args.name}.",
            "check the spelling: the name is the one given to `client add`, and a client that is"
            " not there has no valid token",
        )
    _say(f"removed {args.name}")
    return EXIT_OK


_ID = re.compile(r"(?!\.+$)[!-~]+")
_ID_RESERVED = re.compile(r"[/?#%\\]")


def _checked_id(value: str, runtime: Runtime) -> str:
    """An approval or context id as it can appear in the gateway's operator routes."""
    if not _ID.fullmatch(value) or _ID_RESERVED.search(value):
        raise UsageError(
            "the id holds a character that no id has.",
            f"copy the id from `{runtime.command('approvals', 'list')}`, which prints approval"
            " and context ids",
        )
    return value


def _context_reset(args: argparse.Namespace, runtime: Runtime) -> int:
    context = _checked_id(args.context, runtime)
    kind, colon, name = context.partition(":")
    if not colon or kind not in ("client", "stdio"):
        likely = context.rpartition(":")[2] or "NAME"
        raise UsageError(
            f"`{context}` is not a context id.",
            "a client's context is client:NAME, so for the client of this name run"
            f" `{runtime.command('context', 'reset', f'client:{likely}')}`",
        )
    services = runtime.services(writes=True)
    if services.contexts.reset(context):
        _say(f"reset {context}")
        return EXIT_OK
    unknown = kind == "client" and services.clients.scope(name) is None
    who = f"; there is no client {name}" if unknown else ""
    _say(f"{context} had no label; nothing to clear{who}")
    return EXIT_OK


# ---- approvals ----------------------------------------------------------------


SHOWN = 300
"""Characters of a source or a reason, which quote arguments, before it is cut."""


def _approval_line(request: ApprovalRequest) -> str:
    return one_line(
        f"{request.approval_id:<34} {request.status:<9} {request.server_id}/{request.tool}"
        f" rule={request.decision.rule} context={request.context_id}"
    )


def _argument_labels(role: str, labels: Sequence[ArgLabel]) -> list[str]:
    """Each argument of the call with its role and label, so the reader sees who wrote it."""
    lines = []
    for item in labels:
        label, readers = item.label, item.label.readers.sorted()
        who = "any" if readers is None else ",".join(readers) or "none"
        lines.append(
            one_line(
                f"  {role}: {one_line(item.path, SHOWN)}"
                f" [{label.integrity.wire}, {label.confidentiality.wire}, readers={who}]"
            )
        )
    return lines


def _approval_details(request: ApprovalRequest) -> list[str]:
    """Arguments (redacted by the gateway) and the flow path, for the operator to judge."""
    arguments = json.dumps(request.arguments, sort_keys=True, ensure_ascii=True)
    lines = [f"  arguments: {arguments}"]
    for step in request.decision.path:
        label = step.label
        readers = label.readers.sorted()
        who = "any" if readers is None else ",".join(readers) or "none"
        lines.append(
            one_line(
                f"  path: {one_line(step.source, SHOWN)}"
                f" [{label.integrity.wire}, {label.confidentiality.wire}, readers={who}]"
                f" {one_line(step.reason, SHOWN)}"
            )
        )
    lines += _argument_labels("authority", request.decision.authority_labels)
    lines += _argument_labels("content", request.decision.content_labels)
    if request.batched:
        lines.append(f"  batched: {request.batched} more requests collapsed into this one")
    return lines


def _approvals_list(_: argparse.Namespace, runtime: Runtime) -> int:
    approvals = runtime.services(writes=False).approvals
    pending = approvals.pending()
    if not pending:
        _say(f"no pending approvals on the gateway at {approvals.address}")
    for request in pending:
        _say(_approval_line(request), *_approval_details(request))
    return EXIT_OK


def _approvals_approve(args: argparse.Namespace, runtime: Runtime) -> int:
    approval = _checked_id(args.id, runtime)
    _say(_approval_line(runtime.services(writes=True).approvals.approve(approval)))
    return EXIT_OK


def _approvals_deny(args: argparse.Namespace, runtime: Runtime) -> int:
    approval = _checked_id(args.id, runtime)
    _say(_approval_line(runtime.services(writes=True).approvals.deny(approval)))
    return EXIT_OK


# ---- audit --------------------------------------------------------------------


def _check_head(value: str, runtime: Runtime) -> None:
    try:
        Head.parse(value)
    except AnchorError as exc:
        raise UsageError(
            "--expected-head takes SEQ:HASH, a number and 64 hex digits.",
            f"pass a head that `{runtime.command('audit', 'verify')}` printed earlier after"
            " `head:`",
        ) from exc


def _audit_verify(args: argparse.Namespace, runtime: Runtime) -> int:
    if args.expected_head is not None:
        _check_head(args.expected_head, runtime)
    result = runtime.services(writes=False).audit.verify(args.expected_head)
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
    if args.n < 1:
        raise UsageError("-n takes a number of records, 1 or more.", "use `-n 20`, or leave it out")
    audit = runtime.services(writes=False).audit
    try:
        records = audit.tail(args.n)
    except DAMAGE as exc:
        damaged = audit_damaged(runtime.command)
        raise CliError(damaged.problem, damaged.step) from exc
    for record in records:
        # Still JSON: \u escapes for the control characters that JSON lets through.
        line = record.to_line()
        _say("".join(c if c.isprintable() else json.dumps(c)[1:-1] for c in line))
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


def _gateway_command(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
    name: str,
    text: str,
    handler: Handler,
    *positionals: str,
) -> None:
    """A command that asks a running gateway."""
    _command(sub, name, text, handler, *positionals).add_argument(
        "--gateway",
        metavar="HOST:PORT",
        help="the running gateway's loopback address, if it is not http.host:http.port of the"
        " config, as after `serve --http`",
    )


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
    _gateway_command(context, "reset", "clear one context label", _context_reset, "context")
    approvals = _group(sub, "approvals", "pending approvals")
    _gateway_command(approvals, "list", "list pending approvals", _approvals_list)
    _gateway_command(approvals, "approve", "approve one exact call", _approvals_approve, "id")
    _gateway_command(approvals, "deny", "deny a pending approval", _approvals_deny, "id")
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


def run(argv: Sequence[str] | None, services: ServicesFactory | None) -> int:
    args = build_parser().parse_args(argv)
    runtime = Runtime(
        services or default_factory, _config_path(args), getattr(args, "gateway", None)
    )
    handler: Handler = args.handler
    try:
        return handler(args, runtime)
    except FAILURES as exc:
        print(explain(exc, runtime.command).line(), file=sys.stderr)
        return EXIT_USAGE if isinstance(exc, UsageError) else EXIT_FAIL
