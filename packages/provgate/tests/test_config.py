"""Configuration models."""

from pathlib import Path

import pytest
from provgate.canonical import canonical_hash, canonical_json
from provgate.config import (
    ArgRole,
    GatewayConfig,
    HttpConfig,
    LabelSpec,
    RecipientArg,
    ToolSpec,
)
from provgate.labels import Confidentiality, Integrity, Readers
from pydantic import ValidationError

EXAMPLE = """
version: 1
mode: A
servers:
  - id: mail
    transport: {kind: stdio, command: python, args: [-m, mail_server]}
    tools:
      send_email:
        consequential: true
        recipient_args: [{path: "$.to"}]
      read_inbox:
        consequential: false
        result: {integrity: untrusted, confidentiality: user, readers: [alice]}
  - id: web
    transport: {kind: http, url: "http://127.0.0.1:9000/mcp"}
"""


def test_load_example(tmp_path: Path) -> None:
    path = tmp_path / "gw.yaml"
    path.write_text(EXAMPLE)
    cfg = GatewayConfig.load(path)
    mail = cfg.server("mail")
    assert mail.spec_for("send_email").recipient_args[0].path == "$.to"
    assert mail.spec_for("unknown").consequential is True
    label = mail.spec_for("read_inbox").result.to_label()
    assert label.integrity == Integrity.UNTRUSTED
    assert label.confidentiality == Confidentiality.USER
    assert label.readers == Readers.of("alice")
    assert cfg.server("web").transport.kind == "http"
    with pytest.raises(KeyError):
        cfg.server("nope")


def test_unlisted_tool_is_open_world_and_consequential(tmp_path: Path) -> None:
    path = tmp_path / "gw.yaml"
    path.write_text(EXAMPLE)
    mail = GatewayConfig.load(path).server("mail")
    unlisted = mail.spec_for("unknown")
    assert (unlisted.open_world, unlisted.consequential) == (True, True)
    assert mail.spec_for("send_email").open_world is False


def test_rejects_bad_values() -> None:
    with pytest.raises(ValidationError):
        RecipientArg(path="$[*]")
    with pytest.raises(ValidationError):
        ToolSpec(required_integrity="kind of")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        GatewayConfig.model_validate(
            {"servers": [{"id": "Bad Id", "transport": {"kind": "http", "url": "x"}}]}
        )


def test_label_spec_defaults_to_untrusted_public_any() -> None:
    assert LabelSpec().to_label().readers.is_any


def test_canonical_json_is_stable() -> None:
    assert canonical_json({"b": 1, "a": [1, "é"]}) == '{"a":[1,"é"],"b":1}'
    assert canonical_hash({"a": 1}) == canonical_hash({"a": 1})
    with pytest.raises(ValueError, match="JSON compliant"):
        canonical_json(float("nan"))


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.2", "::1", "[::1]", "localhost"])
def test_http_host_accepts_loopback(host: str) -> None:
    assert HttpConfig(host=host).host == host


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.4", "example.com", ""])
def test_http_host_refuses_anything_off_loopback(host: str) -> None:
    with pytest.raises(ValidationError, match="loopback"):
        HttpConfig(host=host)
    with pytest.raises(ValidationError):
        GatewayConfig.model_validate({"servers": [], "http": {"host": host}})


def test_an_argument_with_no_declared_role_is_authority() -> None:
    spec = ToolSpec(recipient_args=(RecipientArg(path="$.to"),), arg_roles={"body": "content"})
    assert spec.role_of("body") == "content"
    assert spec.role_of("anything_else") == "authority"
    assert ToolSpec().role_of("body") == "authority"


@pytest.mark.parametrize("path", ["$.to", "$.to[0]", "$"])
def test_a_recipient_argument_cannot_be_content(path: str) -> None:
    with pytest.raises(ValidationError, match="cannot have role content"):
        ToolSpec(recipient_args=(RecipientArg(path=path),), arg_roles={"to": "content"})


def test_content_needs_an_audience_the_flow_rule_can_check() -> None:
    """P-T skips content, so a consequential tool must say who reads it (ADR 0076)."""
    roles: dict[str, ArgRole] = {"text": "content"}
    with pytest.raises(ValidationError, match="argument text cannot have role content, because"):
        ToolSpec(arg_roles=roles)
    ToolSpec(arg_roles=roles, recipient_args=(RecipientArg(path="$.to"),))
    ToolSpec(arg_roles=roles, open_world=True)
    ToolSpec(arg_roles=roles, consequential=False)
    ToolSpec(arg_roles={"text": "authority"})


def test_an_unknown_role_is_refused() -> None:
    with pytest.raises(ValidationError):
        ToolSpec.model_validate({"arg_roles": {"body": "contents"}})


@pytest.mark.parametrize(
    "path",
    ["$.to", "$.cc", "$.recipients", "$.participants", "$.user_email", "$.channel_id", "$.userIds",
     "$.msg.to[0]", "$.channel", "$.bcc", "$.to_email", "$.shareTo", "$.send_to_channel",
     "$.recipientEmails", "$.message.recipients", "$.cc_recipients", "$.bcc_recipients",
     "$.cc_emails", "$.to_address", "$.email_address", "$.invitees", "$.receiver", "$.receivers"],
)  # fmt: skip
def test_a_name_that_says_who_receives_data_is_an_audience(path: str) -> None:
    ToolSpec(arg_roles={"text": "content"}, recipient_args=(RecipientArg(path=path),))


@pytest.mark.parametrize("open_world", [True, False])
@pytest.mark.parametrize(
    "path",
    ["$.file_id", "$.id", "$.email_id", "$.user_file_id", "$.path", "$.filename", "$.to_file",
     "$.user.file_id", "$.x", "$.save_to", "$.move_to", "$.upload_to", "$.moveTo", "$.in_reply_to",
     "$.reply_to", "$.date_to", "$.valid_to", "$.assigned_to", "$.notify_user", "$.created_by_user",
     "$.previous_channel", "$.draft_email", "$.send_email", "$.email_user", "$.move.to",
     "$.range.to", "$['\u4fdd\u5b58_to']", "$.to_folder", "$.address", "$.save_to_address",
     "$.cc_file", "$.file_address"],
)  # fmt: skip
def test_an_object_id_is_no_audience_unless_the_operator_says_so(
    path: str, open_world: bool
) -> None:
    """A typed file id would be endorsed as a recipient, and private text would go to a file
    whose readers nobody checked (ADR 0076, rule d)."""
    roles: dict[str, ArgRole] = {"text": "content"}
    with pytest.raises(ValidationError, match="does not look like a person or a place"):
        ToolSpec(arg_roles=roles, open_world=open_world, recipient_args=(RecipientArg(path=path),))
    ToolSpec(arg_roles=roles, recipient_args=(RecipientArg(path=path, audience=True),))
    ToolSpec(recipient_args=(RecipientArg(path=path),))
