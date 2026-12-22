"""What a failed command tells the operator: one line, a sentence and the next step.

Responsibility: turn the typed errors that commands meet (no config, a config
that does not load, an operator token that is missing or refused, a gateway
that does not answer, state files that cannot be read) into a ``Failure``.
A step is either the fix itself or a ``provgate doctor`` that checks what
failed, and every command in it can be pasted as printed. This module must not
print, retry or decide an exit code beyond the usage and failure split, and it
must not repeat a token, a secret or text that a stored file or another
program supplied, unless the exception was written to be shown.
"""

from __future__ import annotations

import errno
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import yaml
from mcp_relay.errors import RelayError
from mcp_relay.transports.http import InsecureUrlError
from pydantic import ValidationError

from provgate.audit.writer import AuditClosedError, AuditCorruptError, AuditWriteError
from provgate.cli.services import (
    OPERATOR_TOKEN_ENV,
    AnswerTooLargeError,
    GatewayError,
    GatewayTimeoutError,
    GatewayUnreachableError,
    PortUnavailableError,
    RequestRefusedError,
    ServicesUnavailableError,
    TokenMissingError,
    TokenUnusableError,
    WiringMissingError,
    netloc,
)
from provgate.cli.state_dir import StateDirError
from provgate.cli.upstreams import reasons, server_problem
from provgate.config import GatewayConfig
from provgate.errors import ErrorCode, ProvgateError
from provgate.gateway.tokens import TokenError
from provgate.labelers.registry import UnknownLabelerError
from provgate.pins.store import PinError
from provgate.policy.cedar import CedarLoadError
from provgate.secrets.store import SecretError
from provgate.storage import NoExclusiveCreateError

CONFIG_ENV = "PROVGATE_CONFIG"
EXAMPLE_CONFIG = "gateway.yaml"

type Command = Callable[..., str]
"""``command("serve")`` is the full ``provgate`` command line for the config in use."""


class CliError(Exception):
    """A command cannot be carried out; ``step`` is what the operator does about it."""

    def __init__(self, problem: str, step: str) -> None:
        super().__init__(problem)
        self.problem = problem
        self.step = step


class UsageError(CliError):
    """The command line is valid but cannot be carried out as given."""


@dataclass(frozen=True, slots=True)
class Failure:
    problem: str
    step: str

    def line(self) -> str:
        return _one_line(f"error: {self.problem} Next: {self.step}")


def _one_line(text: str) -> str:
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in " ".join(text.split()))


# ---- config -----------------------------------------------------------------------

CONFIG_FAILURES = (OSError, yaml.YAMLError, ValueError, RecursionError)


def no_config() -> UsageError:
    return UsageError(
        "no config was given.",
        f"pass `--config {EXAMPLE_CONFIG}` before the command, or set {CONFIG_ENV} to its path",
    )


def config_failure(path: Path, exc: Exception, command: Command) -> CliError:
    """Why the config at ``path`` did not load. Values in it are not repeated."""
    if isinstance(exc, FileNotFoundError):
        return CliError(
            f"the config file {path} does not exist.",
            f"pass the right path with `--config`, or correct {CONFIG_ENV}",
        )
    if isinstance(exc, OSError):
        return CliError(
            f"the config file {path} cannot be read: {exc.strerror}.",
            "check the path and the permissions of the file",
        )
    return CliError(
        f"the config file {path} is not valid: {_config_problem(exc)}.",
        f"correct the file, then check it with `{command('doctor')}`",
    )


def _config_problem(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        problem = exc.errors(include_input=False, include_url=False)[0]
        where = ".".join(str(part) for part in problem["loc"]) or "the document"
        return f"{where}: {problem['msg']}"
    if isinstance(exc, yaml.MarkedYAMLError) and exc.problem_mark is not None:
        return f"it is not YAML at line {exc.problem_mark.line + 1}"
    return "it is not YAML text"


def load_config(path: Path, command: Command) -> GatewayConfig:
    try:
        return GatewayConfig.load(path)
    except CONFIG_FAILURES as exc:
        raise config_failure(path, exc, command) from exc


# ---- commands on a running gateway ---------------------------------------------------


_OTHER_ADDRESS = "pass the gateway's own address with `--gateway HOST:PORT`"


def _new_token(command: Command) -> str:
    add = command("client", "add", "operator", "--operator")
    return (
        f"run `{add}` (with another name if there is an operator already) and put the token it"
        f" prints in {OPERATOR_TOKEN_ENV}"
    )


def _gateway_failure(exc: GatewayError, command: Command) -> Failure:
    serve = f"`{command('serve', '--http', exc.address)}`"
    match exc:
        case TokenMissingError() | TokenUnusableError():
            return _token_failure(exc, command)
        case RequestRefusedError():
            return _refused(exc, command)
        case GatewayUnreachableError():
            return Failure(
                f"no gateway answers on {exc.address}.",
                f"start it with {serve}, or {_OTHER_ADDRESS}",
            )
        case GatewayTimeoutError():
            return Failure(
                f"a program accepts connections on {exc.address} but did not answer in time.",
                f"try again; if it stays silent, stop that program, then start the gateway"
                f" with {serve}",
            )
        case AnswerTooLargeError():
            return Failure(
                f"the program on {exc.address} sent a longer answer than this command reads.",
                "check that it is the gateway; if it is, wait until pending approvals expire,"
                " then try again",
            )
        case _:
            return Failure(
                f"the program that answers on {exc.address} is not a Provenance Gate gateway of"
                " this version.",
                f"stop that program, or {_OTHER_ADDRESS}",
            )


def _token_failure(exc: GatewayError, command: Command) -> Failure:
    if isinstance(exc, TokenMissingError):
        return Failure(
            f"{OPERATOR_TOKEN_ENV} is not set; this command needs an operator token.",
            _new_token(command),
        )
    return Failure(
        f"the token in {OPERATOR_TOKEN_ENV} holds a space, a line break or another"
        " character that no token has.",
        f"copy the token again without them, or {_new_token(command)}",
    )


def _refused(exc: RequestRefusedError, command: Command) -> Failure:
    pending = f"run `{command('approvals', 'list')}` to see the pending approvals"
    match exc.status, exc.code:
        case 401, _:
            return Failure(
                f"the gateway on {exc.address} does not accept the token in {OPERATOR_TOKEN_ENV}.",
                _new_token(command),
            )
        case 403, "wrong_token_scope":
            return Failure(
                f"the token in {OPERATOR_TOKEN_ENV} is a client token, and this command needs"
                " an operator token.",
                _new_token(command),
            )
        case 404, "unknown_approval":
            return Failure("the gateway holds no approval with this id.", pending)
        case 409, _:
            return Failure("this approval is no longer pending.", pending)
        case status, code:
            return Failure(
                f"the gateway on {exc.address} refused the request with HTTP {status} ({code}).",
                f"read what that gateway printed; if it is another program, {_OTHER_ADDRESS}",
            )


# ---- serve ---------------------------------------------------------------------------


def _port_failure(exc: PortUnavailableError, command: Command) -> Failure:
    address = netloc(exc.host, exc.port)
    free = netloc(exc.host, 8788 if exc.port != 8788 else 8789)
    other = f"choose another port, as in `{command('serve', '--http', free)}`"
    match exc.errno:
        case errno.EADDRINUSE:
            return Failure(
                f"another program already listens on {address}.", f"stop that program, or {other}"
            )
        case errno.EACCES | errno.EPERM:
            return Failure(f"this user may not listen on {address}.", other)
        case errno.EADDRNOTAVAIL:
            return Failure(f"this host has no address {exc.host}.", "use `--http 127.0.0.1:PORT`")
        case _:
            return Failure(f"the gateway cannot listen on {address}.", other)


# ---- everything else -----------------------------------------------------------------

FAILURES = (
    CliError,
    NoExclusiveCreateError,
    ServicesUnavailableError,
    ProvgateError,
    RelayError,
    TokenError,
    SecretError,
    AuditCorruptError,
    AuditClosedError,
    AuditWriteError,
    LookupError,
    ValueError,
    TypeError,
    OSError,
    ExceptionGroup,
)
"""What a command may raise. Anything else is a defect and keeps its traceback."""

_CHECKED_BY_DOCTOR = (
    ServicesUnavailableError,
    TokenError,
    SecretError,
    PinError,
    CedarLoadError,
    UnknownLabelerError,
    InsecureUrlError,
)
"""Exceptions whose message is written for the operator and holds no secret. Doctor
reads the same files and reports the same problem."""

_CODES = {
    ErrorCode.SANDBOX_UNAVAILABLE: "this host does not offer the sandbox a server requires",
    ErrorCode.UPSTREAM_UNAVAILABLE: "a server behind the gateway cannot be reached",
    ErrorCode.UPSTREAM_TIMEOUT: "a server behind the gateway did not answer in time",
    ErrorCode.TOOL_NOT_PINNED: "a tool has no approved pin",
    ErrorCode.TOOL_CHANGED: "a tool differs from its approved pin",
}


_LOG_LOSS = (
    "the audit log could not be written, so decisions on calls that servers received may be"
    " missing from it, which `provgate audit verify` cannot see."
)


def explain(exc: Exception, command: Command) -> Failure:
    match exc:
        case ExceptionGroup():
            return explain(_representative(exc), command)
        case CliError() | StateDirError() | NoExclusiveCreateError():
            return Failure(exc.problem, exc.step)
        case GatewayError():
            return _gateway_failure(exc, command)
        case PortUnavailableError():
            return _port_failure(exc, command)
        case ProvgateError():
            return _coded(exc, command)
        case _:
            return _other_failure(exc, command)


def _representative(group: ExceptionGroup[Exception]) -> Exception:
    """The exception in ``group`` that says most: one written for the operator, if any."""
    found = [e for e in reasons(group) if isinstance(e, Exception) and e is not group]
    leaves = [e for e in found if not isinstance(e, ExceptionGroup)]
    return next((e for e in leaves if isinstance(e, FAILURES)), leaves[0])


def _coded(exc: ProvgateError, command: Command) -> Failure:
    meaning = _CODES.get(exc.code, "the gateway stopped the command with this code")
    pins = exc.code in (ErrorCode.TOOL_NOT_PINNED, ErrorCode.TOOL_CHANGED)
    step = (
        f"run `{command('pin', 'list')}` to see the pins"
        if pins
        else f"run `{command('doctor')}` to see what this host offers and check the servers"
    )
    return Failure(f"{exc.code.value}: {meaning}.", step)


def _other_failure(exc: Exception, command: Command) -> Failure:
    doctor = f"run `{command('doctor')}` to check the config and the files it names"
    match exc:
        case WiringMissingError():
            return Failure(f"{exc}.", "install the provgate package again with `uv sync --frozen`")
        case AuditCorruptError():
            return audit_damaged(command)
        case AuditWriteError() | AuditClosedError():
            return Failure(
                _LOG_LOSS if isinstance(exc, AuditWriteError) else f"{exc}.",
                "check the free space and the permissions of `audit` in state_dir",
            )
        case RelayError():
            reason, step = server_problem(exc, command("doctor"))
            return Failure(f"the config's server {exc.server_id} cannot be used: {reason}.", step)
        case _:
            shown = _checked_by_doctor(exc)
            if shown is not None:
                return Failure(f"{shown}.", doctor)
            return Failure(
                f"the command failed with {type(exc).__name__}.",
                f"{doctor}; if it finds nothing, report this as a defect",
            )


def _checked_by_doctor(exc: Exception) -> str | None:
    if isinstance(exc, OSError):
        return f"{exc.filename or 'a file'}: {exc.strerror or 'unusable'}"
    return str(exc) if isinstance(exc, _CHECKED_BY_DOCTOR) else None


def audit_damaged(command: Command) -> Failure:
    return Failure(
        "the audit log holds a line that is not a record.",
        f"run `{command('audit', 'verify')}` to find where it is damaged",
    )
