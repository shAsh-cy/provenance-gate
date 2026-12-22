"""Secrets file handling and redaction (I9), including values split across blocks."""

import base64
import itertools
import json
import logging
import os
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from mcp_relay.types import JsonObject, ToolResult
from provgate.secrets.redactor import MARKER, Redactor, encoded_forms
from provgate.secrets.store import SecretError, SecretStore, check_private_file

SECRET = "sk-live-4f9a7c21d3e8b6a0"
OTHER = "ghp_Zx81Qa0"


def _write(tmp_path: Path, text: str, mode: int = 0o600) -> Path:
    path = tmp_path / "secrets"
    path.write_text(text)
    path.chmod(mode)
    return path


def test_store_parses_and_resolves(tmp_path: Path) -> None:
    path = _write(tmp_path, f"# comment\n\nAPI_KEY = {SECRET}\nGH={OTHER}\n")
    store = SecretStore(path)
    assert store.names() == ("API_KEY", "GH")
    assert store.resolve("secret://API_KEY") == SECRET
    assert store.resolve_all({"A": "secret://GH", "B": "plain"}) == {"A": OTHER, "B": "plain"}
    assert set(store.values()) == {SECRET, OTHER}


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o660])
def test_store_refuses_open_mode(tmp_path: Path, mode: int) -> None:
    path = _write(tmp_path, f"K={SECRET}\n", mode)
    with pytest.raises(SecretError, match="must be 600") as info:
        SecretStore(path)
    assert SECRET not in str(info.value)


def test_store_refuses_symlink_and_missing(tmp_path: Path) -> None:
    target = _write(tmp_path, f"K={SECRET}\n")
    link = tmp_path / "link"
    link.symlink_to(target)
    with pytest.raises(SecretError, match="regular file"):
        SecretStore(link)
    with pytest.raises(SecretError, match="does not exist"):
        SecretStore(tmp_path / "absent")


def test_store_refuses_other_owner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _write(tmp_path, f"K={SECRET}\n")
    monkeypatch.setattr(os, "getuid", lambda: os.stat(path).st_uid + 1)
    with pytest.raises(SecretError, match="not owned"):
        check_private_file(path)


@pytest.mark.parametrize("text", ["novalue\n", "bad name=x\n", f"K={SECRET}\nK=again\n"])
def test_store_refuses_malformed(tmp_path: Path, text: str) -> None:
    with pytest.raises(SecretError) as info:
        SecretStore(_write(tmp_path, text))
    assert SECRET not in str(info.value)


def test_resolve_errors_do_not_leak(tmp_path: Path) -> None:
    store = SecretStore(_write(tmp_path, f"K={SECRET}\n"))
    with pytest.raises(SecretError):
        store.resolve("K")
    with pytest.raises(SecretError, match="secret://NOPE"):
        store.resolve("secret://NOPE")
    assert SECRET not in repr(store)


def _text_result(*texts: str) -> ToolResult:
    return ToolResult(content=[{"type": "text", "text": t} for t in texts])


def _joined(result: ToolResult) -> str:
    return "".join(str(b.get("text", "")) for b in result.content)


def test_redacts_within_one_block() -> None:
    redaction = Redactor([SECRET]).redact_result(_text_result("a", f"key {SECRET} end"))
    assert redaction.result.content[1]["text"] == f"key {MARKER} end"
    assert redaction.paths == (("content", 1),)


def test_redacts_value_split_across_two_blocks() -> None:
    cut = 7
    redaction = Redactor([SECRET]).redact_result(
        _text_result(f"head {SECRET[:cut]}", f"{SECRET[cut:]} tail")
    )
    texts = [b["text"] for b in redaction.result.content]
    assert texts == [f"head {MARKER}", f"{MARKER} tail"]
    assert set(redaction.paths) == {("content", 0), ("content", 1)}


def test_value_split_around_a_non_text_block_is_found() -> None:
    blocks: list[JsonObject] = [
        {"type": "text", "text": SECRET[:5]},
        {"type": "resource", "resource": {"uri": "x", "text": f"in {SECRET}"}},
        {"type": "image", "data": "AAAA", "mimeType": "image/png"},
        {"type": "text", "text": SECRET[5:]},
    ]
    redaction = Redactor([SECRET]).redact_result(ToolResult(content=blocks))
    assert redaction.result.content[1] == {
        "type": "resource",
        "resource": {"uri": "x", "text": f"in {MARKER}"},
    }
    assert redaction.result.content[0]["text"] == MARKER
    assert redaction.result.content[3]["text"] == MARKER
    assert set(redaction.paths) == {
        ("content", 0),
        ("content", 1, "resource", "text"),
        ("content", 3),
    }


def test_secret_used_as_a_key_is_redacted() -> None:
    result = ToolResult(
        content=[],
        structured_content={"tokens": {SECRET: "valid", f"x{SECRET}": 1}},
        meta={OTHER: True},
    )
    redaction = Redactor([SECRET, OTHER]).redact_result(result)
    assert SECRET not in repr(redaction.result.structured_content)
    assert redaction.result.structured_content == {"tokens": {MARKER: "valid", f"x{MARKER}": 1}}
    assert redaction.result.meta == {MARKER: True}
    assert set(redaction.paths) == {("structuredContent", "tokens"), ("_meta",)}
    collide = Redactor([SECRET]).redact_json({SECRET: 1, MARKER: 2})
    assert collide == {MARKER: 1, f"{MARKER}#2": 2}


@pytest.mark.parametrize("prefix", [b"", b"a", b"ab", b"abc"])
def test_base64_and_url_encoded_secrets_are_redacted(prefix: bytes) -> None:
    redactor = Redactor([SECRET, "p@ss word/1"])
    for encode in (base64.b64encode, base64.urlsafe_b64encode):
        blob = encode(prefix + SECRET.encode() + b" trailing").decode()
        assert MARKER in redactor.redact_text(blob)
    assert redactor.redact_text("pw=p%40ss%20word%2F1&x") == f"pw={MARKER}&x"
    assert redactor.redact_text("pw=p%40ss+word%2f1") == f"pw={MARKER}"


def test_short_encodings_are_not_matched() -> None:
    assert encoded_forms("ab") == {"ab"}
    assert Redactor(["ab"]).redact_text("YWJj") == "YWJj"


@pytest.mark.parametrize("scheme", ["Bearer", "token", "X-Custom"])
def test_the_credential_without_its_scheme_is_redacted(scheme: str) -> None:
    redactor = Redactor([f"{scheme} {SECRET}"])
    assert redactor.redact_text(f"got {scheme} {SECRET}.") == f"got {MARKER}."
    assert redactor.redact_text(f"got {SECRET}.") == f"got {MARKER}."
    assert MARKER in redactor.redact_text(base64.b64encode(SECRET.encode()).decode())


def test_a_short_credential_is_known_only_after_a_usual_scheme() -> None:
    assert Redactor(["Bearer pw1"]).redact_text("pw1") == MARKER
    assert Redactor(["open the"]).redact_text("the door") == "the door"
    assert Redactor(["three words here-and-there"]).redact_text("here-and-there") != MARKER


@pytest.mark.parametrize("ascii_only", [True, False])
@pytest.mark.parametrize("secret", ['pa"ss\\w\u00f6rd-1234', 'a"b', "line\nbreak-1234"])
def test_a_secret_inside_json_text_is_redacted(secret: str, ascii_only: bool) -> None:
    text = json.dumps({"k": secret}, ensure_ascii=ascii_only)
    assert Redactor([secret]).redact_text(text) == f'{{"k": "{MARKER}"}}'


def test_redacts_structured_content_and_meta() -> None:
    result = ToolResult(
        content=[],
        structured_content={"items": [{"token": SECRET}], "n": 1},
        meta={"note": f"x{OTHER}"},
    )
    redaction = Redactor([SECRET, OTHER]).redact_result(result)
    assert redaction.result.structured_content == {"items": [{"token": MARKER}], "n": 1}
    assert redaction.result.meta == {"note": f"x{MARKER}"}
    assert set(redaction.paths) == {
        ("structuredContent", "items", 0, "token"),
        ("_meta", "note"),
    }


def test_no_secrets_is_identity() -> None:
    result = _text_result(SECRET)
    redaction = Redactor(["", ""]).redact_result(result)
    assert redaction.result is result
    assert redaction.paths == ()
    assert Redactor([]).redact_json({"a": SECRET}) == {"a": SECRET}
    assert Redactor([]).redact_text(SECRET) == SECRET


def test_redact_json_and_text() -> None:
    redactor = Redactor([SECRET])
    assert redactor.redact_json({"a": [SECRET, 1, None]}) == {"a": [MARKER, 1, None]}
    assert redactor.redact_text(f"={SECRET}=") == f"={MARKER}="
    assert SECRET not in repr(redactor)


def test_longer_value_wins_over_its_prefix() -> None:
    redactor = Redactor([SECRET[:6], SECRET])
    assert redactor.redact_text(SECRET) == MARKER


_filler = st.text(alphabet="abc xyz.-", max_size=12)


@st.composite
def _split_texts(draw: st.DrawFn) -> list[str]:
    """A known secret in filler text, cut into 1 to 5 adjacent blocks at random points."""
    text = draw(_filler) + SECRET + draw(_filler) + OTHER + draw(_filler)
    cuts = sorted(draw(st.lists(st.integers(0, len(text)), max_size=4)))
    bounds = [0, *cuts, len(text)]
    return [text[a:b] for a, b in itertools.pairwise(bounds)]


def _blocks_holding(texts: list[str], value: str) -> set[int]:
    """Indices of the blocks that hold part of an occurrence of ``value``."""
    original = "".join(texts)
    spans, at = [], original.find(value)
    while at >= 0:
        spans.append((at, at + len(value)))
        at = original.find(value, at + len(value))
    held, offset = set(), 0
    for index, text in enumerate(texts):
        if any(a < offset + len(text) and b > offset for a, b in spans):
            held.add(index)
        offset += len(text)
    return held


@given(_split_texts())
def test_i9_no_secret_survives_any_split(texts: list[str]) -> None:
    redaction = Redactor([SECRET, OTHER]).redact_result(_text_result(*texts))
    joined = _joined(redaction.result)
    assert SECRET not in joined
    assert OTHER not in joined
    expected = _blocks_holding(texts, SECRET) | _blocks_holding(texts, OTHER)
    assert {p[1] for p in redaction.paths} == expected


@given(st.integers(1, len(SECRET) - 1), _filler, _filler)
def test_i9_two_block_split_labels_both_blocks(cut: int, head: str, tail: str) -> None:
    redaction = Redactor([SECRET]).redact_result(
        _text_result(head + SECRET[:cut], SECRET[cut:] + tail)
    )
    assert set(redaction.paths) == {("content", 0), ("content", 1)}
    assert SECRET[:cut] not in str(redaction.result.content[0]["text"])[len(head) :]


def test_secret_values_never_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    store = SecretStore(_write(tmp_path, f"K={SECRET}\n"))
    redactor = Redactor(store.values())
    redactor.redact_result(_text_result(SECRET[:4], SECRET[4:]))
    with pytest.raises(SecretError):
        store.resolve("secret://other")
    assert SECRET not in caplog.text
