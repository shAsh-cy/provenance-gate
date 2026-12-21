"""Configuration models."""

from pathlib import Path

import pytest
from provgate.canonical import canonical_hash, canonical_json
from provgate.config import GatewayConfig, HttpConfig, LabelSpec, RecipientArg, ToolSpec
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
    spec = ToolSpec(arg_roles={"body": "content"})
    assert spec.role_of("body") == "content"
    assert spec.role_of("anything_else") == "authority"
    assert ToolSpec().role_of("body") == "authority"


@pytest.mark.parametrize("path", ["$.to", "$.to[0]", "$"])
def test_a_recipient_argument_cannot_be_content(path: str) -> None:
    with pytest.raises(ValidationError, match="cannot have role content"):
        ToolSpec(recipient_args=(RecipientArg(path=path),), arg_roles={"to": "content"})


def test_an_unknown_role_is_refused() -> None:
    with pytest.raises(ValidationError):
        ToolSpec.model_validate({"arg_roles": {"body": "contents"}})
