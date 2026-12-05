"""Fixtures shared by the relay tests: a scripted fake upstream and port helpers."""

from __future__ import annotations

import datetime
import socket
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from mcp_relay.types import JsonObject, ToolDef, ToolResult
from mcp_relay.upstream import UpstreamIdentity


class FakeUpstream:
    """An upstream whose tools answer from a table; records every call."""

    def __init__(self, server_id: str, answers: dict[str, ToolResult | Exception]) -> None:
        self.server_id = server_id
        self.answers = answers
        self.calls: list[tuple[str, JsonObject, JsonObject]] = []
        self.closed = False
        self.list_error: Exception | None = None

    def identity(self) -> UpstreamIdentity:
        return UpstreamIdentity(kind="memory")

    async def list_tools(self) -> list[ToolDef]:
        if self.list_error is not None:
            raise self.list_error
        return [
            ToolDef(name=n, description=f"{n} tool", input_schema={"type": "object"})
            for n in self.answers
        ]

    async def call_tool(self, name: str, arguments: JsonObject, meta: JsonObject) -> ToolResult:
        self.calls.append((name, arguments, meta))
        answer = self.answers[name]
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def aclose(self) -> None:
        self.closed = True


def text_result(text: str, meta: JsonObject | None = None) -> ToolResult:
    return ToolResult(content=[{"type": "text", "text": text}], meta=meta or {})


@pytest.fixture
def fake() -> Callable[..., FakeUpstream]:
    def make(server_id: str, **answers: ToolResult | Exception) -> FakeUpstream:
        return FakeUpstream(server_id, dict(answers))

    return make


@pytest.fixture
def text() -> Callable[..., ToolResult]:
    return text_result


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_for_port(port: int, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return
        except OSError:
            time.sleep(0.05)
    raise TimeoutError(f"port {port} did not open")


@pytest.fixture
def port() -> int:
    return free_port()


@pytest.fixture
def await_port() -> Callable[[int], None]:
    return wait_for_port


@pytest.fixture
def new_port() -> Callable[[], int]:
    return free_port


type CertFiles = tuple[x509.Certificate, Path, Path]


def make_self_signed(directory: Path, name: str = "cert") -> CertFiles:
    """A self-signed certificate for ``localhost`` and its key, written as PEM files."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), False)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = directory / f"{name}.pem", directory / f"{name}.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert, cert_path, key_path


@pytest.fixture
def self_signed() -> Callable[..., CertFiles]:
    return make_self_signed
