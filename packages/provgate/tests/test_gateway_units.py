"""Small gateway pieces: context bounds, label JSON, recipients, ids, internal keys."""

from pathlib import Path

import pytest
import yaml
from mcp_relay.types import JsonObject, JsonValue, ToolCall
from provgate.clock import ManualClock
from provgate.config import GatewayConfig
from provgate.gateway.contexts import ContextStore
from provgate.gateway.fakes import build_harness
from provgate.gateway.labeljson import label_json, parse_label
from provgate.gateway.labelling import REDACTED_PATHS, SECRET, _secret_map
from provgate.gateway.recipients import UNREADABLE, RecipientTable
from provgate.gateway.seams import RandomIds
from provgate.labelers.registry import LabelerSettings, standard_labelers
from provgate.labels import ANY, BOTTOM, Confidentiality, Integrity, Label, Readers

UNTRUSTED = Label(Integrity.UNTRUSTED, Confidentiality.PUBLIC)


def test_context_store_lru_bound() -> None:
    store = ContextStore(2, 60.0, ManualClock())
    store.observe("a", UNTRUSTED)
    store.observe("b", UNTRUSTED)
    store.label("a")  # a is now most recent
    store.observe("c", UNTRUSTED)
    assert len(store) == 2
    assert store.context_ids() == ["a", "c"]
    # Eviction fails closed (ADR 0050): b keeps its label in a tombstone.
    assert store.label("b") == UNTRUSTED
    assert len(store) == 2


def test_context_store_idle_ttl() -> None:
    clock = ManualClock()
    store = ContextStore(4, 10.0, clock)
    store.observe("a", UNTRUSTED)
    clock.advance(10.0)
    assert store.label("a") == UNTRUSTED
    clock.advance(10.5)
    store.observe("b", UNTRUSTED)
    assert store.label("a") == UNTRUSTED
    assert store.context_ids() == ["a", "b"]
    # Expiry fails closed (ADR 0050): only a reset returns a context to BOTTOM.
    assert store.reset("a") is True
    assert store.label("a") == BOTTOM
    with pytest.raises(ValueError, match="at least 1"):
        ContextStore(0, 1.0, clock)


@pytest.mark.parametrize(
    "label",
    [
        BOTTOM,
        UNTRUSTED,
        Label(Integrity.TRUSTED_TOOL, Confidentiality.SECRET, Readers.of("b", "a")),
    ],
)
def test_label_json_round_trip(label: Label) -> None:
    assert parse_label(label_json(label)) == label


@pytest.mark.parametrize(
    "value",
    [
        "x",
        {"integrity": "high", "confidentiality": "public"},
        {"integrity": "trusted_tool", "confidentiality": 1},
        {"integrity": "trusted_tool", "confidentiality": "public", "readers": "a"},
        {"integrity": "trusted_tool", "confidentiality": "public", "readers": [1]},
    ],
)
def test_parse_label_rejects(value: JsonValue) -> None:
    with pytest.raises(ValueError):  # noqa: PT011 - one error type for every malformed label
        parse_label(value)


def test_parse_label_default_readers_any_only_on_public_data() -> None:
    assert parse_label({"integrity": "untrusted", "confidentiality": "public"}).readers == ANY
    private = parse_label({"integrity": "untrusted", "confidentiality": "user"})
    assert private.readers.principals == frozenset()


_TABLE = RecipientTable.compile(
    GatewayConfig.model_validate(
        {
            "servers": [
                {
                    "id": "s",
                    "transport": {"kind": "stdio", "command": "x"},
                    "tools": {
                        "send": {
                            "recipient_args": [
                                {"path": "$.to"},
                                {"path": "$.cc[0]", "extract": "email_domain"},
                                {"path": "$['url']", "extract": "url_host"},
                            ]
                        }
                    },
                    "default_tool": {"recipient_args": [{"path": "$.channel"}]},
                }
            ]
        }
    )
)


def _recipients(tool: str, arguments: JsonObject, server: str = "s") -> tuple[str, ...]:
    return _TABLE.recipients(ToolCall(server, tool, arguments, "c", "r"))


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ({}, (UNREADABLE,)),
        ({"to": "bob"}, ("bob",)),
        ({"to": ["bob", "al", "bob"]}, ("al", "bob")),
        ({"to": 3}, (UNREADABLE,)),
        ({"to": ["x", None]}, (UNREADABLE, "x")),
        ({"cc": ["Eve@Evil.Example"]}, ("evil.example",)),
        ({"cc": ["no-at-sign"]}, (UNREADABLE,)),
        ({"cc": "not-a-list"}, (UNREADABLE,)),
        ({"url": "https://Host.Example:8443/p?q"}, ("host.example",)),
        ({"url": "/relative"}, (UNREADABLE,)),
        ({"url": "http://[::1"}, (UNREADABLE,)),
    ],
)
def test_recipient_extraction(arguments: JsonObject, expected: tuple[str, ...]) -> None:
    assert _recipients("send", arguments) == expected


def test_recipients_default_spec_and_unknown_server() -> None:
    assert _recipients("other", {"channel": "#ops"}) == ("#ops",)
    assert _recipients("send", {"to": "bob"}, server="unknown") == ()


def test_random_ids_are_distinct_hex() -> None:
    ids = RandomIds()
    first_id, second_id = ids.new_id(), ids.new_id()
    assert first_id != second_id
    assert len(first_id) == 32
    int(first_id, 16)


@pytest.mark.parametrize(
    ("value", "root"),
    [
        (["$['content'][0]"], BOTTOM),
        (["$"], SECRET),
        ([3], SECRET),
        (["not a path"], SECRET),
    ],
)
def test_internal_redaction_paths(value: list[JsonValue], root: Label) -> None:
    found = _secret_map({REDACTED_PATHS: value})
    assert found is not None
    assert found.root == root
    assert _secret_map({REDACTED_PATHS: "x"}) is None


EXAMPLES = Path(__file__).parents[3] / "configs" / "examples"


@pytest.mark.parametrize("name", ["gateway-mode-a.yaml", "gateway-mode-b.yaml"])
def test_example_configs_compile(name: str) -> None:
    config = GatewayConfig.load(EXAMPLES / name)
    settings = LabelerSettings.model_validate(
        yaml.safe_load((EXAMPLES / "labelers.yaml").read_text(encoding="utf-8"))
    )
    labelers = standard_labelers(settings, config.principal)
    harness = build_harness(config, labelers=labelers)
    assert [s.id for s in config.servers] == ["files", "mail", "web"]
    assert harness.gateway.registry.server_ids() == ("files", "mail", "web")
    assert config.mode == name.split("-")[2][0].upper()
