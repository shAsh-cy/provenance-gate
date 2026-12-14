"""The WSL to Windows Ollama bridge (scripts/ollama_bridge.py), with a fake curl executable."""

import importlib.util
import json
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

pytestmark = pytest.mark.slow  # runs a fake curl executable per request

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("ollama_bridge", ROOT / "scripts/ollama_bridge.py")
assert _spec is not None
assert _spec.loader is not None
bridge = importlib.util.module_from_spec(_spec)
sys.modules["ollama_bridge"] = bridge
_spec.loader.exec_module(bridge)

FAKE_CURL = """#!{python}
import json, sys
from pathlib import Path
here = Path(__file__).parent
(here / "calls.jsonl").open("a").write(
    json.dumps({{"argv": sys.argv[1:], "stdin": sys.stdin.buffer.read().decode()}}) + "\\n"
)
reply = json.loads((here / "reply.json").read_text())
sys.stdout.write(reply["body"])
sys.stderr.write(reply["write_out"])
sys.exit(reply.get("exit", 0))
"""


@pytest.fixture
def fake_curl(tmp_path: Path) -> Path:
    path = tmp_path / "curl.exe"
    path.write_text(FAKE_CURL.format(python=sys.executable))
    path.chmod(0o755)
    set_reply(tmp_path, '{"models": []}', "200 application/json; charset=utf-8")
    return path


def set_reply(directory: Path, body: str, write_out: str, code: int = 0) -> None:
    reply = {"body": body, "write_out": write_out, "exit": code}
    (directory / "reply.json").write_text(json.dumps(reply))


def calls(directory: Path) -> list[dict]:
    path = directory / "calls.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.fixture
def server(fake_curl: Path) -> Iterator[str]:
    httpd = bridge.serve(0, bridge.Forwarder(str(fake_curl), pause=0))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def test_get_is_forwarded_to_the_windows_loopback_only(server: str, fake_curl: Path) -> None:
    reply = httpx.get(f"{server}/api/tags")
    assert reply.status_code == 200
    assert reply.json() == {"models": []}
    assert reply.headers["content-type"].startswith("application/json")
    (call,) = calls(fake_curl.parent)
    argv = call["argv"]
    assert argv[0] == "-q"
    assert argv[-1] == "http://127.0.0.1:11434/api/tags"
    assert "--globoff" in argv
    assert argv[argv.index("--noproxy") + 1] == "*"
    assert "--data-binary" not in argv


def test_post_body_goes_through_stdin_and_status_comes_back(server: str, fake_curl: Path) -> None:
    set_reply(fake_curl.parent, '{"error": "busy"}', "503 application/json")
    body = {"model": "qwen3:8b", "messages": [], "stream": False}
    reply = httpx.post(
        f"{server}/v1/chat/completions",
        json=body,
        headers={"Authorization": "Bearer sk-never-forwarded", "X-Other": "x"},
    )
    assert reply.status_code == 503
    (call,) = calls(fake_curl.parent)
    assert json.loads(call["stdin"]) == body
    joined = " ".join(call["argv"])
    assert "Content-Type: application/json" in joined
    assert "sk-never-forwarded" not in joined
    assert "X-Other" not in joined


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/metrics",
        "/api/../etc/passwd",
        "/api/x@evil.example",
        "/v1/http://evil.example/",
        "/api/{a,b}",
        "/api/[1-2]",
        "/api/tags%0d%0aHost:x",
        "/v1\\x",
    ],
)
def test_paths_outside_the_api_or_that_change_the_target_are_refused(
    server: str, fake_curl: Path, path: str
) -> None:
    reply = httpx.get(server + path)
    assert reply.status_code in {400, 403}
    assert calls(fake_curl.parent) == []


def test_streaming_requests_are_refused(server: str, fake_curl: Path) -> None:
    reply = httpx.post(f"{server}/api/chat", json={"model": "m", "stream": True})
    assert reply.status_code == 400
    assert "streaming" in reply.json()["error"]
    assert calls(fake_curl.parent) == []


def test_unanswered_host_is_a_bad_gateway(server: str, fake_curl: Path) -> None:
    set_reply(fake_curl.parent, "", "000 ", code=7)
    assert httpx.get(f"{server}/api/ps").status_code == 502


def test_only_unanswered_requests_without_side_effects_are_sent_again(fake_curl: Path) -> None:
    forwarder = bridge.Forwarder(str(fake_curl), retries=2, pause=0)
    set_reply(fake_curl.parent, "", "000 ", code=7)
    with pytest.raises(bridge.BridgeError):
        forwarder.forward("GET", "/api/ps", None, b"")
    assert len(calls(fake_curl.parent)) == 3
    (fake_curl.parent / "calls.jsonl").unlink()
    set_reply(fake_curl.parent, "", "000 ", code=1)  # no reply: a chat may be sent again
    with pytest.raises(bridge.BridgeError):
        forwarder.forward("POST", "/api/chat", "application/json", b"{}")
    assert len(calls(fake_curl.parent)) == 3
    (fake_curl.parent / "calls.jsonl").unlink()
    with pytest.raises(bridge.BridgeError) as refused:  # a pull changes the host: never sent
        forwarder.forward("POST", "/api/pull", "application/json", b"{}")
    assert refused.value.status == 403
    assert calls(fake_curl.parent) == []
    set_reply(fake_curl.parent, "{}", "500 application/json", code=0)  # an answer is final
    assert forwarder.forward("POST", "/api/chat", "application/json", b"{}").status == 500
    assert len(calls(fake_curl.parent)) == 1


def test_put_is_not_forwarded(server: str, fake_curl: Path) -> None:
    assert httpx.put(f"{server}/api/x", content=b"{}").status_code == 405
    assert calls(fake_curl.parent) == []


def test_head_shape_and_delete_is_not_forwarded(server: str, fake_curl: Path) -> None:
    assert httpx.head(f"{server}/api/version").status_code == 200
    reply = httpx.request("DELETE", f"{server}/api/delete", content=b'{"model": "m"}')
    assert reply.status_code == 405
    (head,) = calls(fake_curl.parent)
    assert "--head" in head["argv"]
    assert "--data-binary" not in head["argv"]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/pull"),
        ("POST", "/api/push"),
        ("POST", "/api/create"),
        ("POST", "/api/copy"),
        ("POST", "/api/embed"),
        ("POST", "/api/tags"),
        ("GET", "/api/chat"),
        ("GET", "/api/blobs/sha256-0"),
        ("POST", "/v1/models"),
        ("POST", "/v1/embeddings"),
    ],
)
def test_endpoints_outside_the_allowlist_are_refused(
    server: str, fake_curl: Path, method: str, path: str
) -> None:
    reply = httpx.request(method, server + path, content=b"{}")
    assert reply.status_code == 403
    assert calls(fake_curl.parent) == []


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/tags"),
        ("GET", "/api/ps"),
        ("GET", "/api/version"),
        ("GET", "/v1/models"),
        ("POST", "/api/chat"),
        ("POST", "/api/generate"),
        ("POST", "/api/show"),
        ("POST", "/v1/chat/completions"),
    ],
)
def test_allowlisted_endpoints_are_forwarded(
    server: str, fake_curl: Path, method: str, path: str
) -> None:
    assert httpx.request(method, server + path, content=b"{}").status_code == 200
    assert calls(fake_curl.parent)[0]["argv"][-1] == "http://127.0.0.1:11434" + path


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Host": "evil.example:11434"},
        {"Host": "127.0.0.1.evil.example"},
    ],
)
def test_browser_requests_are_refused(server: str, fake_curl: Path, headers: dict) -> None:
    reply = httpx.post(f"{server}/api/chat", json={"model": "m"}, headers=headers)
    assert reply.status_code == 403
    assert calls(fake_curl.parent) == []


def test_loopback_host_names_are_accepted() -> None:
    for host in ("127.0.0.1:11434", "localhost:11434", "[::1]:11434", "localhost", "[::1]"):
        bridge.check_origin(host, None)


def test_missing_curl_is_a_bad_gateway(tmp_path: Path) -> None:
    forwarder = bridge.Forwarder(str(tmp_path / "absent.exe"), pause=0)
    with pytest.raises(bridge.BridgeError) as info:
        forwarder.forward("GET", "/api/tags", None, b"")
    assert info.value.status == 502


def test_body_checks() -> None:
    bridge.check_body(b"not json")
    bridge.check_body(b"[1]")
    with pytest.raises(bridge.BridgeError):
        bridge.check_body(b"x" * (bridge.MAX_BODY_BYTES + 1))
    assert bridge.parse_status(b"warning\n200 text/plain") == (200, "text/plain")
    with pytest.raises(bridge.BridgeError):
        bridge.parse_status(b"")
