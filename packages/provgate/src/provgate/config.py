"""Gateway configuration and sink specifications.

Responsibility: the validated, immutable shape of operator configuration:
upstream servers, their sandbox and secrets references, per-tool sink specs and
result labelling, and the bounds of every in-memory map. Loading from YAML
lives here; compiling (JSONPath selectors, Cedar policies) happens at startup in
the modules that use it. It must not perform I/O beyond reading the config file.
"""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from provgate.jsonpath import JsonPathError, parse
from provgate.labels import ANY, Confidentiality, Integrity, Label, Readers

IntegrityName = Literal["trusted_user", "trusted_tool", "untrusted"]
ConfidentialityName = Literal["public", "user", "secret"]
UpstreamTimeoutSeconds = Annotated[float, Field(gt=0, allow_inf_nan=False)]
ArgRole = Literal["authority", "content"]
"""What an argument of a sink does (ADR 0076). ``authority``: it decides where something
goes, how much, or what is changed. ``content``: it is only carried."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class LabelSpec(_Frozen):
    """A label as written in config. ``readers`` None means ANY.

    On ``user`` or ``secret`` data, readers ANY name no recipient in P-F
    (ADR 0049): list the readers that may receive such data.
    """

    integrity: IntegrityName = "untrusted"
    confidentiality: ConfidentialityName = "public"
    readers: tuple[str, ...] | None = None

    def to_label(self) -> Label:
        readers = ANY if self.readers is None else Readers(frozenset(self.readers))
        return Label(
            Integrity.from_wire(self.integrity),
            Confidentiality.from_wire(self.confidentiality),
            readers,
        )


def _checked_path(value: str) -> str:
    try:
        parse(value)
    except JsonPathError as exc:
        raise ValueError(str(exc)) from exc
    return value


_READERS = "(?:recipient|user|channel|member|participant|attendee|contact|invitee|receiver)s?"
_SENDING = "(?:send|mail|email|forward|share|invite|deliver|message)"
_TO = f"(?:(?:{_SENDING} )*to|b?cc)"
_NAMES_READERS = re.compile(
    f"{_TO}(?: address(?:es)?)?|"
    f"(?:{_TO} )?(?:{_READERS} )*(?:{_READERS}(?: ids?)?|emails?|email address(?:es)?)"
)
"""Argument names, as lower-case words, that say they name people or places that receive
data. ``to`` counts alone or after words of sending (``share_to``), not in ``save_to`` or
``date_to``. The other words count only with each other or after ``to``, ``cc`` or ``bcc``:
``created_by_user``, ``draft_email`` and ``email_id`` name something else."""
_MESSAGES = frozenset({"message", "msg", "mail", "email"})
"""Objects whose fields may name readers, as in ``$.message.to``."""


def _names_readers(name: str) -> bool:
    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", name)
    words = " ".join(word for word in re.split(r"[\W_]+", spaced.lower()) if word)
    return _NAMES_READERS.fullmatch(words) is not None


class RecipientArg(_Frozen):
    """An argument whose value names a recipient of the data in the call.

    ``extract``: ``value`` uses the string (or each string of a list) as is;
    ``url_host`` takes the host of a URL; ``email_domain`` the domain of an
    address. Recipients are compared with label readers.
    """

    path: str
    extract: Literal["value", "url_host", "email_domain"] = "value"
    audience: bool = False
    """The operator states that the value names who can read the call's data, although the
    argument's name does not say so. Needed only beside a ``content`` role (ADR 0076)."""

    def names_an_audience(self) -> bool:
        """Whether the argument is known to name readers: a host, a mail domain, a name such
        as ``to`` or ``channel_id``, or ``audience``. ``file_id`` and ``save_to`` are none."""
        if self.audience or self.extract != "value":
            return True
        names = [part for part in parse(self.path) if isinstance(part, str)]
        if not names or not _names_readers(names[-1]):
            return False
        return all(name.lower() in _MESSAGES or _names_readers(name) for name in names[:-1])

    @field_validator("path")
    @classmethod
    def _valid_path(cls, value: str) -> str:
        return _checked_path(value)


class ReaderField(_Frozen):
    """Where an item names its readers, as a singular JSONPath relative to the item.

    ``take: value`` reads a string or each string of a list; ``take: keys``
    reads the keys of an object (a share list such as ``{"bob@x": "r"}``).
    Anything else at the path, or no node, names nobody.
    """

    path: str
    take: Literal["value", "keys"] = "value"

    @field_validator("path")
    @classmethod
    def _valid_path(cls, value: str) -> str:
        return _checked_path(value)


class ResultReaders(_Frozen):
    """Per-item readers of a result (ADR 0064), read by the default labeler.

    ``items`` is a singular JSONPath into the result (``$['structuredContent']...``)
    naming one item (an object) or a list of items. Each item's readers are the
    ``principals`` plus every reader its ``fields`` name; its integrity and
    confidentiality stay those of the spec, and an item labelled ``secret``
    keeps its readers (ADR 0064, Amended). The whole result (``$``) gets the
    join of every element at ``items``, other elements of a list with their spec
    label: use this only when every part of the result is an item or a
    rendering of the items.
    """

    items: str
    fields: tuple[ReaderField, ...]
    principals: tuple[str, ...] = ()
    """Readers of every item: the account the data belongs to."""

    @field_validator("items")
    @classmethod
    def _valid_items(cls, value: str) -> str:
        if any(isinstance(s, int) and s < 0 for s in parse(_checked_path(value))):
            raise ValueError("items must not use a negative index")
        return value


class ToolSpec(_Frozen):
    """Sink spec plus result labelling for one upstream tool."""

    consequential: bool = True
    required_integrity: IntegrityName = "trusted_tool"
    recipient_args: tuple[RecipientArg, ...] = ()
    open_world: bool = False
    arg_roles: dict[str, ArgRole] = Field(default_factory=dict)
    """Role of each top-level argument, by name (ADR 0076). An argument that is not
    listed is ``authority``. Mode A only: mode B ignores the roles. A consequential tool
    may declare ``content`` only if P-F knows who reads the call's data: it names
    ``recipient_args`` or is ``open_world``."""
    trusted: bool = False
    """Operator marks the tool's output trusted (only honoured on a pinned server)."""
    result: LabelSpec = LabelSpec()
    """Label of the whole result."""
    result_paths: dict[str, LabelSpec] = Field(default_factory=dict)
    """Per-JSONPath labels of parts of the result (more specific wins)."""
    labeler: str | None = None
    """Name of a registered labeler that computes the result label map."""
    result_readers: ResultReaders | None = None
    """Readers per item of the result (ADR 0064). They replace readers the spec leaves
    open, so the spec may then name readers neither in ``result`` nor in ``result_paths``."""

    def role_of(self, argument: str) -> ArgRole:
        """The role of a top-level argument; ``authority`` unless declared."""
        return self.arg_roles.get(argument, "authority")

    @model_validator(mode="after")
    def _recipients_are_authority(self) -> ToolSpec:
        """A recipient decides where the data goes, so it can never be content."""
        for recipient in self.recipient_args:
            path = parse(recipient.path)
            names = self.arg_roles if not path else [str(path[0])]
            if any(self.role_of(name) == "content" for name in names):
                raise ValueError(f"recipient argument {recipient.path} cannot have role content")
        return self

    @model_validator(mode="after")
    def _content_has_an_audience(self) -> ToolSpec:
        """P-T does not check content, so P-F must be able to (ADR 0076, rule d)."""
        content = sorted(name for name in self.arg_roles if self.role_of(name) == "content")
        if content and self.consequential and not self.recipient_args and not self.open_world:
            raise ValueError(
                f"argument {content[0]} cannot have role content, because the tool does not say "
                "who can read it: declare recipient_args or open_world, or remove the role"
            )
        unclear = [r.path for r in self.recipient_args if not r.names_an_audience()]
        if content and self.consequential and unclear:
            raise ValueError(
                f"argument {content[0]} cannot have role content, because recipient argument "
                f"{unclear[0]} does not look like a person or a place that receives data: set "
                "audience: true on it if it names who can read the call, or remove the role"
            )
        return self

    @model_validator(mode="after")
    def _readers_once(self) -> ToolSpec:
        if self.result_readers is not None and self.result.readers is not None:
            raise ValueError("give result.readers or result_readers, not both")
        if self.result_readers is not None and any(
            p.readers is not None for p in self.result_paths.values()
        ):
            raise ValueError("give result_paths readers or result_readers, not both")
        if self.result_readers is not None and self.labeler is not None:
            raise ValueError("result_readers is read by the default labeler only")
        return self


class RLimits(_Frozen):
    address_space_mb: int = 2048
    open_files: int = 256
    processes: int = 64
    cpu_seconds: int = 600
    file_size_mb: int = 1024
    """Largest file the server may write (RLIMIT_FSIZE); bounds disk use per file."""


class SandboxConfig(_Frozen):
    mode: Literal["required", "best_effort", "off"] = "required"
    network: Literal["none", "host"] = "none"
    read_only: tuple[str, ...] = ("/usr", "/lib", "/lib64", "/bin", "/etc")
    read_write: tuple[str, ...] = ()
    rlimits: RLimits = RLimits()


class StdioTransport(_Frozen):
    kind: Literal["stdio"] = "stdio"
    command: str
    args: tuple[str, ...] = ()
    env: dict[str, str] = Field(default_factory=dict)
    """Values may be ``secret://name`` handles; only names are pinned."""
    cwd: str | None = None
    timeout_seconds: UpstreamTimeoutSeconds | None = None
    """How long one answer may take; None means ``http.upstream_timeout_seconds``."""
    sandbox: SandboxConfig = SandboxConfig()


class HttpTransport(_Frozen):
    kind: Literal["http"] = "http"
    url: str
    headers: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: UpstreamTimeoutSeconds | None = None
    """How long one answer may take; None means ``http.upstream_timeout_seconds``."""


class ServerConfig(_Frozen):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    transport: Annotated[StdioTransport | HttpTransport, Field(discriminator="kind")]
    trust_labels: bool = False
    """Accept upstream labels that raise integrity or widen readers. Pinned servers only."""
    tools: dict[str, ToolSpec] = Field(default_factory=dict)
    default_tool: ToolSpec = ToolSpec(open_world=True)
    """Spec for tools not listed: consequential, open world and untrusted output.

    A tool the operator did not describe may send its arguments anywhere, so
    only public data with readers ANY may reach it without approval (ADR 0049).
    A ``default_tool`` written in the config replaces this spec as a whole.
    """

    def spec_for(self, tool: str) -> ToolSpec:
        return self.tools.get(tool, self.default_tool)


class AuditConfig(_Frozen):
    segment_bytes: int = 16 * 1024 * 1024
    keep_segments: int = 64
    keep_days: int = 90
    fsync_interval_ms: int = 50


class ApprovalConfig(_Frozen):
    ttl_seconds: float = 120.0
    per_minute: int = 5
    auto_deny: bool = False
    """Benchmark only: deny every approval request and count it."""


class ContextConfig(_Frozen):
    max_contexts: int = 1024
    ttl_seconds: float = 3600.0


class PolicyConfig(_Frozen):
    cedar_dir: str = "policies"
    cache_size: int = 4096
    declassify_user_recipients: bool = True
    """Mode A: P-F lets public and user data reach a recipient read from an argument
    whose label and ``pc`` are ``trusted_user`` (ADR 0063). False turns this off
    (the ablation). Mode B never declassifies."""


class HttpConfig(_Frozen):
    host: str = "127.0.0.1"
    """The HTTP endpoint and the operator API bind here; loopback only (threat T9)."""
    port: int = Field(default=8787, ge=0, le=65535)
    max_body_bytes: int = 1024 * 1024
    max_json_depth: int = 64
    allowed_origins: tuple[str, ...] = ()
    upstream_timeout_seconds: UpstreamTimeoutSeconds = 30.0
    """How long one answer of an upstream server may take, on stdio and on HTTP,
    unless the server's transport sets its own ``timeout_seconds``."""

    @field_validator("host")
    @classmethod
    def _loopback_only(cls, host: str) -> str:
        bare = host.strip("[]")
        try:
            loopback = ipaddress.ip_address(bare).is_loopback
        except ValueError:
            loopback = bare == "localhost"
        if not loopback:
            raise ValueError("http.host must be a loopback address")
        return host


DEFAULT_PATH_ARGS = ("path", "paths", "source", "destination")
"""Argument names the filesystem labeler reads a path from."""

DEFAULT_METADATA_FIELDS = ("sha", "hash", "oid", "parents", "tree")
"""Result fields the git labeler treats as repository metadata."""


class LabelerSettings(_Frozen):
    """Parameters of the standard labelers (ADR 0023)."""

    filesystem_trusted_roots: tuple[str, ...] = ()
    filesystem_path_args: tuple[str, ...] = DEFAULT_PATH_ARGS
    git_metadata_fields: tuple[str, ...] = DEFAULT_METADATA_FIELDS
    git_metadata_tools: tuple[str, ...] = ()
    email_owner: str | None = None
    """Mailbox owner; defaults to the gateway principal."""
    email_sender_allow_list: tuple[str, ...] = ()


class GatewayConfig(_Frozen):
    version: Literal[1] = 1
    mode: Literal["A", "B"] = "B"
    state_dir: str = "~/.local/state/provgate"
    secrets_file: str | None = None
    principal: str = "user"
    servers: tuple[ServerConfig, ...] = ()
    audit: AuditConfig = AuditConfig()
    approvals: ApprovalConfig = ApprovalConfig()
    contexts: ContextConfig = ContextConfig()
    policy: PolicyConfig = PolicyConfig()
    http: HttpConfig = HttpConfig()
    labelers: LabelerSettings = LabelerSettings()
    pin_ttl_seconds: float = Field(default=30.0, ge=0)
    """``pin_ttl``: the oldest an upstream's tool list may be when a call to it is
    forwarded; when it is older, the gateway lists the server again before
    forwarding. 0 lists on every call (ADR 0060)."""

    def server(self, server_id: str) -> ServerConfig:
        for server in self.servers:
            if server.id == server_id:
                return server
        raise KeyError(server_id)

    @staticmethod
    def load(path: Path) -> GatewayConfig:
        with path.open(encoding="utf-8") as handle:
            data = yaml.safe_load(handle)
        return GatewayConfig.model_validate(data)
