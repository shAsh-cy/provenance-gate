import json
import re
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest
from mcp_relay.types import ToolCall
from provgate.audit.record import GENESIS, AuditKind, seal
from provgate.cli import main
from provgate.cli import services as services_module
from provgate.cli.services import (
    AuditVerifyResult,
    ServicesUnavailableError,
    default_factory,
)
from provgate.clock import ManualClock
from provgate.errors import ErrorCode, ProvgateError
from provgate.gateway.fakes import FakeBroker, MemoryStore
from provgate.gateway.tokens import TokenScope, TokenStore
from provgate.labels import (
    UNTRUSTED_PUBLIC,
    Confidentiality,
    Integrity,
    Label,
    Readers,
    private_to,
)
from provgate.ports import ApprovalRequest, ArgLabel, Decision, FlowStep, PinStatus, ToolChange
from provgate.secrets.redactor import Redactor


def test_doctor_prints_table(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "landlock_filesystem" in out
    assert "per_host_egress" in out


def test_requires_command() -> None:
    with pytest.raises(SystemExit):
        main([])


SECRET = "sv-271828182845"
POLICIES = Path(__file__).resolve().parents[3] / "policies"


class Pins:
    def __init__(self) -> None:
        self.approved: list[str] = []

    def statuses(self) -> list[PinStatus]:
        return [
            PinStatus("fs", "match", False, (), "f" * 64),
            PinStatus(
                "mail",
                "changed",
                True,
                (ToolChange("send", "changed", ("description",)),),
                "a" * 64,
            ),
        ]

    def approve(self, server_id: str, sha256: str) -> None:
        if server_id == "nope":
            raise KeyError(server_id)
        if sha256 != "f" * 64:
            raise ValueError("observed manifest changed")
        self.approved.append(server_id)

    def diff(self, server_id: str) -> PinStatus:
        return self.statuses()[1]

    def diff_text(self, server_id: str) -> str:
        return '  tool send: changed description\n    -"Send mail."\n    +"Send mail.\x1b[2J"'

    def unseen(self) -> list[str]:
        return []

    def approved_tool_names(self, server_id: str) -> list[str]:
        return ["read"]


class Clients:
    def __init__(self) -> None:
        self.tokens = TokenStore(MemoryStore(), b"k" * 32, ManualClock())

    def add(self, client_id: str, scope: TokenScope) -> str:
        return self.tokens.add(client_id, scope)

    def remove(self, client_id: str) -> bool:
        return self.tokens.remove(client_id)

    def scope(self, client_id: str) -> TokenScope | None:
        return next((c.scope for c in self.tokens.clients() if c.client_id == client_id), None)


class Audit:
    def __init__(self, ok: bool = True, reason: str | None = None) -> None:
        self.ok = ok
        self.reason = reason
        self.expected: list[str | None] = []

    def verify(self, expected_head: str | None = None) -> AuditVerifyResult:
        self.expected.append(expected_head)
        return AuditVerifyResult(3, None if self.ok else 1, self.reason, "2:" + "a" * 64)

    def tail(self, count: int) -> list:  # type: ignore[type-arg]
        return [seal(0, 1, AuditKind.DECISION, {"allowed": True}, GENESIS)][:count]


class Contexts:
    def reset(self, context_id: str) -> bool:
        return context_id == "client:a"


class OperatorApprovals(FakeBroker):
    """Approvals as the CLI receives them from the gateway's operator routes:
    arguments redacted by the gateway's redactor (operator_api.approval_json)."""

    address = "127.0.0.1:8787"

    def _redacted(self, request: ApprovalRequest) -> ApprovalRequest:
        arguments = Redactor([SECRET]).redact_json(request.arguments)
        assert isinstance(arguments, dict)
        return replace(request, arguments=arguments)

    def pending(self) -> list[ApprovalRequest]:
        return [self._redacted(r) for r in super().pending()]

    def approve(self, approval_id: str) -> ApprovalRequest:
        return self._redacted(super().approve(approval_id))

    def deny(self, approval_id: str) -> ApprovalRequest:
        return self._redacted(super().deny(approval_id))


@dataclass
class FakeServices:
    pins: Pins = field(default_factory=Pins)
    clients: Clients = field(default_factory=Clients)
    approvals: FakeBroker = field(default_factory=lambda: OperatorApprovals(ManualClock()))
    audit: Audit = field(default_factory=Audit)
    contexts: Contexts = field(default_factory=Contexts)
    served: list[str] = field(default_factory=list)
    asked: list[tuple[str, int]] = field(default_factory=list)
    state_path: Path = Path("/no-such-state-dir")

    def use_gateway(self, host: str, port: int) -> None:
        self.asked.append((host, port))

    def serve_stdio(self) -> int:
        self.served.append("stdio")
        return 0

    def serve_http(self, host: str, port: int) -> int:
        self.served.append(f"{host}:{port}")
        return 0


def _run(services: FakeServices, *argv: str) -> int:
    return main(["--config", "gw.yaml", *argv], services=lambda _path: services)  # type: ignore[arg-type,return-value]


def test_commands_need_a_config(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["pin", "list"], services=lambda _p: FakeServices()) == 2  # type: ignore[arg-type,return-value]
    assert "no config" in capsys.readouterr().err


def test_serve_stdio_and_http(capsys: pytest.CaptureFixture[str]) -> None:
    services = FakeServices()
    assert _run(services, "serve") == 0
    assert _run(services, "serve", "--http", "127.0.0.1:8787") == 0
    assert _run(services, "serve", "--http", "[::1]:9000") == 0
    assert _run(services, "serve", "--http", "localhost:80") == 0
    assert services.served == ["stdio", "127.0.0.1:8787", "::1:9000", "localhost:80"]
    assert _run(services, "serve", "--http", "0.0.0.0:8787") == 2
    assert _run(services, "serve", "--http", "8787") == 2
    assert "loopback" in capsys.readouterr().err


ON_A_GATEWAY = [
    ("approvals", "list"),
    ("approvals", "approve", "a" * 32),
    ("approvals", "deny", "a" * 32),
    ("context", "reset", "client:a"),
]


@pytest.mark.parametrize("command", ON_A_GATEWAY)
def test_the_gateway_to_ask_can_be_named(command: tuple[str, ...]) -> None:
    services = FakeServices()
    for value in ("127.0.0.1:9", "http://127.0.0.1:9", "[::1]:9", "localhost:9"):
        _run(services, *command, "--gateway", value)
    assert services.asked == [("127.0.0.1", 9), ("127.0.0.1", 9), ("::1", 9), ("localhost", 9)]
    _run(services, *command)
    assert len(services.asked) == 4


@pytest.mark.parametrize(
    "value",
    [
        "10.0.0.1:9",
        "gw.example:9",
        "https://gw.example:9",
        "127.0.0.1@gw.example:9",
        "gw.example#127.0.0.1:9",
        "127.0.0.1",
        "127.0.0.1:0",
        "127.0.0.1:9/x",
        "::1%@a:80",
        "",
    ],
)
def test_the_token_goes_to_this_host_only(value: str, capsys: pytest.CaptureFixture[str]) -> None:
    services = FakeServices()
    for command in ON_A_GATEWAY:
        assert _run(services, *command, "--gateway", value) == 2
        assert "error: --gateway takes" in capsys.readouterr().err
    assert services.asked == []


def test_pin_commands(capsys: pytest.CaptureFixture[str]) -> None:
    services = FakeServices()
    assert _run(services, "pin", "list") == 0
    assert _run(services, "pin", "approve", "fs", "--sha256", "f" * 64) == 0
    assert _run(services, "pin", "diff", "mail") == 0
    out = capsys.readouterr().out
    assert "mail" in out
    assert "identity changed" in out
    assert "changed  send: description" in out
    assert services.pins.approved == ["fs"]
    assert _run(services, "pin", "approve", "nope", "--sha256", "f" * 64) == 1
    assert _run(services, "pin", "approve", "fs", "--sha256", "b" * 64) == 1
    assert services.pins.approved == ["fs"]


def test_pin_diff_shows_content_and_hash_and_approve_needs_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = FakeServices()
    assert _run(services, "pin", "list") == 0
    assert "a" * 64 in capsys.readouterr().out
    assert _run(services, "pin", "diff", "mail") == 0
    out = capsys.readouterr().out
    assert '+"Send mail.\\x1b[2J"' in out
    assert "\x1b" not in out
    assert "observed manifest sha256: " + "a" * 64 in out
    assert "provgate --config gw.yaml pin approve mail --sha256 " + "a" * 64 in out
    with pytest.raises(SystemExit):
        _run(services, "pin", "approve", "mail")
    assert services.pins.approved == []


def test_client_add_prints_token_once(capsys: pytest.CaptureFixture[str]) -> None:
    services = FakeServices()
    assert _run(services, "client", "add", "agent") == 0
    assert _run(services, "client", "add", "ops", "--operator") == 0
    out = capsys.readouterr().out
    tokens = [line.split()[1] for line in out.splitlines() if line.startswith("token:")]
    assert len(tokens) == 2
    assert "(operator scope)" in out
    store = services.clients.tokens
    assert store.verify(tokens[0]) is not None
    for record in store._store.data.values():  # type: ignore[attr-defined]
        assert tokens[0].encode() not in record
    assert _run(services, "client", "remove", "agent") == 0
    assert _run(services, "client", "remove", "agent") == 1
    assert _run(services, "client", "add", "Bad Name") == 1
    later = capsys.readouterr()
    assert tokens[0] not in later.out + later.err


def test_context_reset(capsys: pytest.CaptureFixture[str]) -> None:
    services = FakeServices()
    assert _run(services, "context", "reset", "client:a") == 0
    assert _run(services, "context", "reset", "client:b") == 0
    out = capsys.readouterr().out
    assert "reset client:a" in out
    assert "nothing to clear; there is no client b" in out
    services.clients.add("b", "mcp")
    assert _run(services, "context", "reset", "client:b") == 0
    assert capsys.readouterr().out.endswith("nothing to clear\n")


@pytest.mark.parametrize("name", ["alice", "clients:alice", ":alice"])
def test_context_reset_says_what_a_context_id_looks_like(
    name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(FakeServices(), "context", "reset", name) != 0
    printed = capsys.readouterr()
    assert "nothing to clear" not in printed.out + printed.err
    assert "context reset client:alice" in printed.err


_PATH = (
    FlowStep("read_inbox", UNTRUSTED_PUBLIC, "untrusted result in the context"),
    FlowStep("to", private_to(Integrity.TRUSTED_USER, "alice", "bob"), "recipient\x1b[2J"),
)


def _pending(services: FakeServices) -> ApprovalRequest:
    call = ToolCall("mail", "send", {"to": "bob", "body": SECRET}, "ctx", "r")
    decision = Decision(False, "kernel:P-T", ErrorCode.DENIED_TRUSTED_ACTION, _PATH)
    return services.approvals.request("h", call, decision)


def test_approval_commands(capsys: pytest.CaptureFixture[str]) -> None:
    services = FakeServices()
    assert _run(services, "approvals", "list") == 0
    assert "no pending approvals" in capsys.readouterr().out
    one, two = _pending(services), _pending(services)
    assert _run(services, "approvals", "list") == 0
    assert _run(services, "approvals", "approve", one.approval_id) == 0
    assert _run(services, "approvals", "deny", two.approval_id) == 0
    assert _run(services, "approvals", "deny", two.approval_id) == 1
    assert _run(services, "approvals", "approve", "missing") == 1
    captured = capsys.readouterr()
    assert "approved" in captured.out
    assert "rule=kernel:P-T" in captured.out
    assert SECRET not in captured.out + captured.err


def test_approvals_list_shows_arguments_and_flow_path(capsys: pytest.CaptureFixture[str]) -> None:
    services = FakeServices()
    _pending(services)
    assert _run(services, "approvals", "list") == 0
    out = capsys.readouterr().out
    assert '  arguments: {"body": "[REDACTED]", "to": "bob"}' in out
    assert "  path: read_inbox [untrusted, public, readers=any] untrusted result" in out
    assert "  path: to [trusted_user, user, readers=alice,bob] recipient\\x1b[2J" in out
    assert "\x1b" not in out
    assert SECRET not in out


def test_approvals_list_keeps_untrusted_text_on_its_line_and_says_what_was_cut(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = "bob\n  path: none, all readers permitted"
    path = (
        FlowStep(fake, UNTRUSTED_PUBLIC, f"cannot read: {fake}"),
        FlowStep("s" * 5000, UNTRUSTED_PUBLIC, "r" * 5000),
    )
    decision = Decision(False, "kernel:P-T", ErrorCode.DENIED_TRUSTED_ACTION, path)
    services = FakeServices()
    services.approvals.request("h", ToolCall("mail", "x\ny", {}, "ctx", "r"), decision)
    assert _run(services, "approvals", "list") == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert len(lines) == 4
    assert "mail/x\\ny" in lines[0]
    assert "cannot read: bob\\n  path: none" in lines[2]
    assert "s" * 300 + "... [cut: 5000 characters]" in lines[3]
    assert lines[3].endswith("r" * 300 + "... [cut: 5000 characters]")


def test_pin_diff_and_audit_tail_escape_tool_names(capsys: pytest.CaptureFixture[str]) -> None:
    name = "send\n  added    pay: -\x1b[2J\x9b2J"
    services = FakeServices()
    change = ToolChange(name, "changed", ("description",))
    services.pins.diff = lambda _: PinStatus("b", "changed", False, (change,), "a" * 64)  # type: ignore[method-assign]
    assert _run(services, "pin", "diff", "b") == 0
    out = capsys.readouterr().out
    assert "  changed  send\\n  added    pay: -\\x1b[2J\\x9b2J: description\n" in out
    record = seal(0, 1, AuditKind.DECISION, {"tool": name}, GENESIS)
    services.audit.tail = lambda _: [record]  # type: ignore[method-assign]
    assert _run(services, "audit", "tail") == 0
    line = capsys.readouterr().out.removesuffix("\n")
    assert line.isprintable()
    assert json.loads(line) == record.to_json()


def test_approvals_list_shows_who_wrote_each_argument(capsys: pytest.CaptureFixture[str]) -> None:
    services = FakeServices()
    outside = Label(Integrity.UNTRUSTED, Confidentiality.PUBLIC)
    private = Label(Integrity.TRUSTED_TOOL, Confidentiality.SECRET, Readers.of("alice\x1b[2J"))
    decision = Decision(
        False,
        "kernel:P-T",
        ErrorCode.DENIED_TRUSTED_ACTION,
        authority_labels=(ArgLabel("$['to']", outside),),
        content_labels=(ArgLabel("$['body']", private),),
    )
    services.approvals.request("h", ToolCall("mail", "send", {}, "ctx", "r"), decision)
    assert _run(services, "approvals", "list") == 0
    out = capsys.readouterr().out
    assert "  authority: $['to'] [untrusted, public, readers=any]\n" in out
    assert "  content: $['body'] [trusted_tool, secret, readers=alice\\x1b[2J]\n" in out


def test_audit_commands(capsys: pytest.CaptureFixture[str]) -> None:
    assert _run(FakeServices(), "audit", "verify") == 0
    assert _run(FakeServices(audit=Audit(ok=False)), "audit", "verify") == 1
    assert _run(FakeServices(), "audit", "tail", "-n", "5") == 0
    out = capsys.readouterr().out
    assert "ok: 3 records verify" in out
    assert "chain breaks at record index 1" in out
    assert '"kind":"decision"' in out


def test_audit_verify_prints_the_head_and_takes_an_expected_head(
    capsys: pytest.CaptureFixture[str],
) -> None:
    audit = Audit(ok=True, reason="expected head not in the log")
    head = "2:" + "a" * 64
    assert _run(FakeServices(audit=audit), "audit", "verify", "--expected-head", head) == 1
    assert audit.expected == [head]
    assert "fail: expected head not in the log" in capsys.readouterr().out
    assert _run(FakeServices(), "audit", "verify") == 0
    assert f"head: {head}" in capsys.readouterr().out


def test_provgate_error_prints_the_code_and_no_detail(capsys: pytest.CaptureFixture[str]) -> None:
    services = FakeServices()

    def boom() -> int:
        raise ProvgateError(ErrorCode.SANDBOX_UNAVAILABLE, f"detail {SECRET}")

    services.serve_stdio = boom  # type: ignore[method-assign]
    assert _run(services, "serve") == 1
    err = capsys.readouterr().err
    assert err.startswith("error: PG_SANDBOX_UNAVAILABLE")
    assert " Next: " in err
    assert SECRET not in err


def test_default_factory_without_wiring(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(services_module, "WIRING_MODULE", "provgate.gateway.no_such_wiring")
    with pytest.raises(ServicesUnavailableError):
        default_factory(tmp_path / "gw.yaml")


def test_default_factory_builds_services_from_a_config(tmp_path: Path) -> None:
    config = tmp_path / "gw.yaml"
    config.write_text("state_dir: state\n", encoding="utf-8")
    services = default_factory(config)
    assert services.pins.statuses() == []
    assert not (tmp_path / "state").exists(), "reading creates nothing"


# ---- doctor config checks -----------------------------------------------------


def _config(
    tmp_path: Path, secrets_mode: int = 0o600, state_mode: int = 0o700, **extra: str
) -> Path:
    secrets = tmp_path / "secrets"
    secrets.write_text(f"MAIL_TOKEN={SECRET}\n")
    secrets.chmod(secrets_mode)
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    state.chmod(state_mode)
    labeler = extra.get("labeler", "fetch")
    handle = extra.get("handle", "secret://MAIL_TOKEN")
    program = f"{sys.executable}, sandbox: {{mode: 'off'}}"
    path = tmp_path / "gw.yaml"
    path.write_text(
        f"""
state_dir: {state}
secrets_file: {secrets}
policy: {{cedar_dir: "{POLICIES}"}}
servers:
  - id: fs
    transport: {{kind: stdio, command: {program}, env: {{TOKEN: "{handle}"}}}}
    tools:
      read: {{labeler: {labeler}}}
      write: {{}}
  - id: mail
    transport: {{kind: http, url: "http://127.0.0.1:9/mcp", headers: {{Authorization: "{handle}"}}}}
"""
    )
    return path


def _doctor(path: Path, services: FakeServices | None) -> int:
    def factory(_: Path) -> FakeServices:
        if services is None:
            raise ServicesUnavailableError("x")
        return services

    return main(["--config", str(path), "doctor"], services=factory)  # type: ignore[arg-type]


def test_doctor_config_checks_pass(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _doctor(_config(tmp_path), FakeServices()) == 0
    out = capsys.readouterr().out
    assert "ok    secrets" in out
    assert "ok    state_dir" in out
    assert "pin state changed" in out
    assert "sink spec for unknown tool 'write'" in out
    assert SECRET not in out


def test_doctor_flags_open_secrets_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _doctor(_config(tmp_path, secrets_mode=0o644), None) == 1
    out = capsys.readouterr().out
    assert "must be 600" in out
    assert "pin checks skipped" in out
    assert SECRET not in out


def test_doctor_flags_state_dir_labeler_and_handle(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _config(tmp_path, state_mode=0o755, labeler="nope", handle="secret://MISSING")
    assert _doctor(path, None) == 1
    out = capsys.readouterr().out
    assert re.search(r"^warn  state_dir .* mode 755, must be 700", out, re.M)
    assert "unknown labeler 'nope'" in out
    assert "secret://MISSING does not resolve" in out


def test_doctor_missing_state_dir_and_secrets(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "gw.yaml"
    path.write_text(f"state_dir: {tmp_path / 'absent'}\npolicy: {{cedar_dir: '{POLICIES}'}}\n")
    assert _doctor(path, None) == 0
    out = capsys.readouterr().out
    assert "does not exist yet" in out
    assert "no secrets file configured" in out
    handles = tmp_path / "h.yaml"
    handles.write_text(
        "servers:\n  - id: a\n    transport: {kind: stdio, command: x, env: {K: 'secret://K'}}\n"
    )
    assert _doctor(handles, None) == 1
    assert "secrets_file is not set" in capsys.readouterr().out


def test_doctor_bad_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "gw.yaml"
    path.write_text("version: 7\n")
    assert _doctor(path, None) == 1
    assert "ValidationError" in capsys.readouterr().out
    assert _doctor(tmp_path / "absent.yaml", None) == 1


def test_doctor_state_dir_not_a_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    file = tmp_path / "f"
    file.write_text("")
    path = tmp_path / "gw.yaml"
    path.write_text(f"state_dir: {file}\n")
    assert _doctor(path, FakeServices()) == 1
    assert "is not a directory" in capsys.readouterr().out


def test_config_from_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PROVGATE_CONFIG", str(_config(tmp_path)))
    assert main(["doctor"], services=lambda _p: FakeServices()) == 0  # type: ignore[arg-type,return-value]
    assert "Config checks for" in capsys.readouterr().out
