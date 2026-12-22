"""A configured server that cannot start is reported in words an operator can act on.

Whether the gateway goes on without that server is not decided here: the tests
read what it printed, both when it serves and when it exits.
"""

import re
import sys
from collections.abc import Callable
from typing import Any

import pytest
from acceptance_kit import Gateway, Service, answers, free_port, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

NEXT_STEP = re.compile(r"\b(check|start|install|fix|run|correct|see)\b", re.IGNORECASE)


def _stdio(*argv: str) -> dict[str, Any]:
    return {
        "kind": "stdio",
        "command": argv[0],
        "args": list(argv[1:]),
        "sandbox": {"mode": "off"},
    }


@pytest.mark.parametrize("mode", ["http", "stdio"])
@pytest.mark.parametrize("kind", ["missing-command", "exits-at-once", "nothing-listens"])
def test_a_server_that_cannot_start_is_one_sentence_with_a_next_step(
    new_gateway: Callable[..., Gateway], kind: str, mode: str
) -> None:
    gateway = new_gateway("B", start=False)
    transport = {
        "missing-command": _stdio("/nonexistent/calendar-server"),
        "exits-at-once": _stdio(sys.executable, "-c", "raise SystemExit(3)"),
        "nothing-listens": {"kind": "http", "url": f"http://127.0.0.1:{free_port()}/mcp"},
    }[kind]
    gateway.config["servers"].append({"id": "calendar", "transport": transport})
    process = _serve(gateway, mode)
    wait_until(lambda: "calendar" in process.output(), "a message that names the server", 90)
    wait_until(
        # On stdio its input is empty, so it exits whether the server is there or not.
        lambda: process.process.poll() is not None or (mode == "http" and answers(gateway.port)),
        "the gateway to serve or to exit",
        90,
    )
    output = process.output()
    assert "Traceback" not in output
    named = [line for line in output.splitlines() if "calendar" in line]
    assert len(named) == 1, output
    assert NEXT_STEP.search(named[0]), named[0]
    assert not re.search(r"\b\w+(Error|Exception|Group)\b", named[0]), named[0]


def _serve(gateway: Gateway, mode: str) -> Service:
    """Start without waiting for the port, which a gateway that exits never opens."""
    gateway.write_config()
    argv = [sys.executable, "-m", "provgate.cli", "--config", str(gateway.config_path), "serve"]
    argv += ["--http", f"127.0.0.1:{gateway.port}"] if mode == "http" else []
    gateway.services.append(Service(argv, gateway.root / "gateway.log"))
    return gateway.process
