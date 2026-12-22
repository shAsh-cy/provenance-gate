"""Wiring without processes or sockets: paths, secrets, sandbox specs, CLI services."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest
from mcp_relay.transports import HttpUpstream, StdioUpstream
from mcp_relay.transports.http import ApprovedPin
from mcp_relay.types import ToolDef
from mcp_relay.upstream import UpstreamIdentity
from provgate.cli import main
from provgate.cli.services import ServicesUnavailableError
from provgate.config import StdioTransport
from provgate.gateway.wiring import (
    OperatorClient,
    _approval,
    build_services,
    build_stack,
    build_upstream,
    load,
    sandbox_spec,
    startup_problem,
)
from provgate.labels import Integrity
from provgate.pins.store import PinError, PinStoreImpl
from provgate.policy.cedar import CedarLoadError
from provgate.storage import FileStore


def _config(tmp: Path, extra: dict[str, object] | None = None) -> Path:
    secrets = tmp / "secrets"
    secrets.write_text("tok=s3cret-value\n", encoding="utf-8")
    secrets.chmod(0o600)
    data: dict[str, object] = {
        "state_dir": "state",
        "secrets_file": "secrets",
        "servers": [
            {
                "id": "files",
                "transport": {
                    "kind": "stdio",
                    "command": sys.executable,
                    "cwd": "work",
                    "env": {"TOKEN": "secret://tok", "PLAIN": "x"},
                    "sandbox": {"read_only": ["ro", "/usr"], "read_write": ["rw"]},
                },
            },
            {
                "id": "web",
                "transport": {
                    "kind": "http",
                    "url": "http://127.0.0.1:9/mcp",
                    "headers": {"Authorization": "secret://tok"},
                },
            },
        ],
        **(extra or {}),
    }
    path = tmp / "gateway.yaml"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_relative_paths_resolve_against_the_config_file(tmp_path: Path) -> None:
    loaded = load(_config(tmp_path))
    assert loaded.root == tmp_path.resolve()
    assert loaded.state_dir == tmp_path.resolve() / "state"
    assert loaded.state_dir.stat().st_mode & 0o077 == 0
    assert loaded.path("/abs") == Path("/abs")


def test_stdio_upstream_gets_resolved_env_only_inside_the_sandbox_spec(tmp_path: Path) -> None:
    loaded = load(_config(tmp_path))
    server = loaded.config.server("files")
    upstream = build_upstream(loaded, server)
    assert isinstance(upstream, StdioUpstream)
    assert isinstance(server.transport, StdioTransport)
    spec = sandbox_spec(loaded, server.transport)
    assert dict(spec.env) == {"TOKEN": "s3cret-value", "PLAIN": "x"}
    assert spec.read_only == (str(tmp_path.resolve() / "ro"), "/usr")
    assert spec.read_write == (str(tmp_path.resolve() / "rw"),)
    identity = upstream.identity().to_json()
    assert "s3cret-value" not in json.dumps(identity)


def test_http_upstream_resolves_header_handles(tmp_path: Path) -> None:
    loaded = load(_config(tmp_path))
    upstream = build_upstream(loaded, loaded.config.server("web"))
    assert isinstance(upstream, HttpUpstream)
    assert "s3cret-value" not in json.dumps(upstream.identity().to_json())


def test_http_upstream_checks_connections_against_the_approved_pin(tmp_path: Path) -> None:
    loaded = load(_config(tmp_path))
    upstream = build_upstream(loaded, loaded.config.server("web"))
    assert isinstance(upstream, HttpUpstream)
    assert upstream._approved() is None
    pins = PinStoreImpl(FileStore(loaded.state_dir / "pins"))
    identity = UpstreamIdentity("http", url="https://x/mcp", tls_fingerprint_sha256="ab" * 32)
    pins.approve("web", pins.observe("web", identity, []).manifest_sha256 or "")
    assert upstream._approved() == ApprovedPin("ab" * 32)


def test_handle_without_secrets_file_is_refused(tmp_path: Path) -> None:
    loaded = load(_config(tmp_path, {"secrets_file": None}))
    with pytest.raises(ServicesUnavailableError):
        build_upstream(loaded, loaded.config.server("files"))


def test_services_pins_clients_and_audit_work_from_files(tmp_path: Path) -> None:
    services = build_services(_config(tmp_path))
    assert services.pins.statuses() == []
    token = services.clients.add("ops", "operator")
    assert len(token) >= 43
    assert services.clients.remove("ops")
    verified = services.audit.verify()
    assert verified.ok
    assert services.audit.tail(5) == []


def test_production_audit_log_is_anchored_with_the_server_key(tmp_path: Path) -> None:
    repo_policies = str(Path(__file__).resolve().parents[3] / "policies")
    path = _config(tmp_path, {"policy": {"cedar_dir": repo_policies}})
    stack = build_stack(load(path))
    for i in range(3):
        stack.audit.append("decision", {"i": i})
    stack.close()
    services = build_services(path)
    verified = services.audit.verify()
    assert verified.ok
    assert verified.head is not None
    assert services.audit.verify(verified.head).ok
    audit_dir = tmp_path / "state" / "audit"
    (audit_dir / "head.json").unlink()
    assert services.audit.verify().reason == "head anchor missing"


def test_operator_client_needs_a_token() -> None:
    client = OperatorClient("127.0.0.1", 9, None)
    with pytest.raises(ServicesUnavailableError):
        client.pending()


def test_operator_client_reports_an_unreachable_gateway() -> None:
    client = OperatorClient("127.0.0.1", 9, "token")
    with pytest.raises(ServicesUnavailableError):
        client.reset("ctx")


def test_approval_json_is_read_defensively() -> None:
    parsed = _approval(
        {
            "approval_id": "a1",
            "server": "mail",
            "tool": "send_email",
            "arguments": {"to": "x"},
            "rule": "kernel:P-T",
            "expires_at": 12.5,
            "status": "pending",
            "batched": 2,
        }
    )
    assert (parsed.approval_id, parsed.server_id, parsed.tool) == ("a1", "mail", "send_email")
    assert (parsed.expires_at, parsed.status, parsed.batched) == (12.5, "pending", 2)
    odd = _approval({"status": "made-up", "expires_at": True, "arguments": []})
    assert (odd.status, odd.expires_at, odd.arguments) == ("denied", 0.0, {})


def test_approval_flow_path_is_read_and_malformed_steps_skipped() -> None:
    parsed = _approval(
        {
            "approval_id": "a1",
            "path": [
                {
                    "source": "read_inbox",
                    "label": {
                        "integrity": "untrusted",
                        "confidentiality": "public",
                        "readers": None,
                    },
                    "reason": "untrusted result",
                },
                {"source": "x", "label": {"integrity": "bogus"}},
                "not a step",
            ],
        }
    )
    assert [(s.source, s.reason) for s in parsed.decision.path] == [
        ("read_inbox", "untrusted result")
    ]
    assert _approval({"path": "nope"}).decision.path == ()


POLICIES = Path(__file__).resolve().parents[3] / "policies"


def test_startup_refuses_an_old_policy_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    old = tmp_path / "policies"
    old.mkdir()
    schema = (POLICIES / "schema.cedarschema").read_text(encoding="utf-8")
    kept = [x for x in schema.splitlines() if not x.strip().startswith("authority_integrity:")]
    (old / "schema.cedarschema").write_text("\n".join(kept), encoding="utf-8")
    (old / "own.cedar").write_text(
        '@id("all")\npermit (principal, action, resource);\n', encoding="utf-8"
    )
    path = _config(tmp_path, {"policy": {"cedar_dir": str(old)}})
    loaded = load(path)
    problem = startup_problem(loaded)
    assert problem is not None
    assert "context.authority_integrity" in problem
    assert str(old / "schema.cedarschema") in problem
    with pytest.raises(CedarLoadError, match=re.escape(problem)):
        build_stack(loaded)
    assert not (tmp_path / "state" / "audit").exists(), "refused before a log is opened"
    assert main(["--config", str(path), "serve"]) == 1
    assert problem in capsys.readouterr().err


def _mail(tmp_path: Path, role: str) -> Path:
    tool = {"recipient_args": [{"path": "$.to"}], "arg_roles": {role: "content"}}
    mail = {
        "id": "mail",
        "transport": {"kind": "stdio", "command": sys.executable},
        "tools": {"send": tool},
    }
    return _config(tmp_path, {"servers": [mail], "policy": {"cedar_dir": str(POLICIES)}})


SEND = ToolDef("send", "d", {"type": "object", "properties": {"to": {}, "body": {}}})


@pytest.mark.parametrize("role", ["bdoy", "Body", "msg.body", "$['msg']['body']"])
def test_a_role_for_an_argument_the_tool_does_not_have_is_refused(
    tmp_path: Path, role: str, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _mail(tmp_path, role)
    pins = PinStoreImpl(FileStore(load(path).state_dir / "pins"))
    seen = pins.observe("mail", UpstreamIdentity("stdio", argv=("x",)), [SEND])
    assert seen.manifest_sha256 is not None
    with pytest.raises(PinError, match="no such argument"):
        build_services(path).pins.approve("mail", seen.manifest_sha256)
    assert pins.approved_tools("mail") == []
    assert startup_problem(load(path)) is None, "nothing approved, nothing to compare"
    pins.approve("mail", seen.manifest_sha256)
    problem = startup_problem(load(path))
    assert problem is not None
    assert "arg_roles of send" in problem
    assert "body, to" in problem
    assert main(["--config", str(path), "serve"]) == 1
    assert problem in capsys.readouterr().err


def test_a_role_the_tool_has_is_accepted_and_no_schema_says_nothing(tmp_path: Path) -> None:
    path = _mail(tmp_path, "body")
    pins = PinStoreImpl(FileStore(load(path).state_dir / "pins"))
    for tool in (SEND, ToolDef("send", "d", {"type": "object"}), ToolDef("other", "d", {})):
        seen = pins.observe("mail", UpstreamIdentity("stdio", argv=("x",)), [tool])
        build_services(path).pins.approve("mail", seen.manifest_sha256 or "")
        assert startup_problem(load(path)) is None


def test_the_labels_of_content_arguments_are_read_from_an_approval() -> None:
    label = {"integrity": "untrusted", "confidentiality": "user", "readers": ["ann"]}
    items = [{"arg": "body", "label": label, "origin": "outside"}, {"arg": "x"}, 3]
    (found,) = _approval({"content_labels": items}).decision.content_labels
    assert found.path == "$['body']"
    assert found.label.integrity == Integrity.UNTRUSTED
    assert _approval({"content_labels": "nope"}).decision.content_labels == ()
    sent = _approval({"authority_labels": [{**items[0], "arg": "to"}], "decision_id": "d1"})
    assert [a.path for a in sent.decision.authority_labels] == ["$['to']"]
    assert sent.decision.decision_id == "d1"
    assert _approval({}).decision.decision_id == ""


def test_a_recipient_path_the_tool_does_not_have_is_refused(tmp_path: Path) -> None:
    path = _mail(tmp_path, "body")
    tool = ToolDef("send", "d", {"type": "object", "properties": {"recipient": {}, "body": {}}})
    pins = PinStoreImpl(FileStore(load(path).state_dir / "pins"))
    seen = pins.observe("mail", UpstreamIdentity("stdio", argv=("x",)), [tool])
    with pytest.raises(PinError, match="recipient_args of send names 'to'"):
        build_services(path).pins.approve("mail", seen.manifest_sha256 or "")
