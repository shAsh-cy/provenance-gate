"""Fixtures of the acceptance tests: gateways in both modes, stopped after use.

The directory is put on ``sys.path`` because the tests share ``acceptance_kit``
and pytest runs with ``--import-mode=importlib``, which adds no path.
"""

import asyncio
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from acceptance_kit import (
    Gateway,
    Service,
    fake_token,
    free_port,
    http_server,
    make_gateway,
    start_http_server,
)
from console_kit import Console

UNKNOWN_TOKEN = fake_token()


def _started(gateway: Gateway) -> Gateway:
    """Start and pin. On its own thread, since an async test may call it with a loop running."""
    gateway.start()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(asyncio.run, gateway.approve_pins()).result()
    return gateway


def _stop(gateway: Gateway) -> None:
    for service in gateway.services:
        service.kill()


@pytest.fixture(scope="module")
def gateway_a(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Gateway]:
    """A mode A gateway shared by a module; each test uses its own token and texts."""
    gateway = make_gateway("A", tmp_path_factory.mktemp("mode-a"))
    try:
        yield _started(gateway)
    finally:
        _stop(gateway)


@pytest.fixture(scope="module")
def gateway_b(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Gateway]:
    gateway = make_gateway("B", tmp_path_factory.mktemp("mode-b"))
    try:
        yield _started(gateway)
    finally:
        _stop(gateway)


@pytest.fixture
def new_gateway(tmp_path: Path) -> Iterator[Callable[..., Gateway]]:
    """Build gateways a test may kill or reconfigure; every process is stopped after it."""
    made: list[Gateway] = []

    def build(mode: str = "B", *, start: bool = True, limits: str = "", **config: object):
        gateway = make_gateway(mode, tmp_path / f"gateway-{len(made)}", **config)
        gateway.limits = limits
        made.append(gateway)
        return _started(gateway) if start else gateway

    try:
        yield build
    finally:
        for gateway in made:
            _stop(gateway)


class WebPair:
    """A gateway in front of the stdio workbench (``bench``) and an HTTP one (``web``)."""

    def __init__(self, gateway: Gateway, port: int) -> None:
        self.gateway = gateway
        self._port = port
        self.server: Service | None = None

    def start_server(self) -> None:
        self.server = start_http_server(self.gateway.root, self._port)

    def kill_server(self) -> None:
        assert self.server is not None
        self.server.kill()


@pytest.fixture
def with_web(new_gateway: Callable[..., Gateway]) -> Iterator[Callable[..., WebPair]]:
    made: list[WebPair] = []

    def build(mode: str = "B", timeout_seconds: float = 30.0, **config: object) -> WebPair:
        gateway, port = new_gateway(mode, start=False), free_port()
        gateway.config.update(config)
        gateway.config["servers"].append(http_server(port, timeout_seconds))
        pair = WebPair(gateway, port)
        made.append(pair)
        pair.start_server()
        _started(gateway)
        return pair

    try:
        yield build
    finally:
        for pair in made:
            pair.kill_server()


@pytest.fixture
def new_console(tmp_path: Path) -> Iterator[Callable[..., Console]]:
    """Start consoles; by default on a port where no gateway listens."""
    made: list[Console] = []

    def build(
        gateway: str | None = None, token: str | None = UNKNOWN_TOKEN, *options: str
    ) -> Console:
        address = gateway or f"http://127.0.0.1:{free_port()}"
        made.append(Console(tmp_path / f"console-{len(made)}", address, token, *options))
        return made[-1].await_ready()

    try:
        yield build
    finally:
        for console in made:
            console.stop()
