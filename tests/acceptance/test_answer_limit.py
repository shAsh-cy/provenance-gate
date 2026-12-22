"""One answer of an upstream server may have at most 32 MiB, on stdio and on HTTP.

A larger one fails its own call and nothing else. The upstream server stops in
the middle of its answer until the test lets it go on, so the calls made
"during" it really fall into that time.

Waiting for: the robustness branch. Today a stdio server is lost after an
answer above the limit (defect D4), and an HTTP answer has no limit.
"""

import asyncio
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from acceptance_kit import Gateway, Outcome, call, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

RELAY_ERROR = "io.github.shash-cy.provgate/relay-error"
"""Where a relay error carries its code (docs/INTEROP.md)."""
LIMIT_MIB = 32
MEMORY_MIB = 4 * LIMIT_MIB
"""What one answer may add to the gateway: the bytes, their text and room to grow.
The largest answer here has more bytes than that, so keeping it whole fails."""
BESIDE = 5

both_transports = pytest.mark.parametrize(
    ("server", "other"), [("bench", "web"), ("web", "bench")], ids=["stdio", "http"]
)


def _build(with_web: Callable[..., Any]) -> Gateway:
    # No new listing in the middle of an answer: what that does is defect D14, in
    # ``test_open_defects.py``.
    gateway: Gateway = with_web(timeout_seconds=600, pin_ttl_seconds=600).gateway
    return gateway


def _memory_mib(gateway: Gateway, field: str) -> float:
    """``VmRSS`` (now) or ``VmHWM`` (the peak) of the gateway process."""
    status = Path(f"/proc/{gateway.process.process.pid}/status").read_text(encoding="ascii")
    found = re.search(rf"^{field}:\s+(\d+) kB$", status, re.MULTILINE)
    assert found is not None
    return int(found.group(1)) / 1024


def _forget_peak(gateway: Gateway) -> None:
    Path(f"/proc/{gateway.process.process.pid}/clear_refs").write_text("5", encoding="ascii")


async def _bulk(gateway: Gateway, token: str, server: str, arguments: dict[str, Any]) -> Outcome:
    async with gateway.client(token, timeout=600) as client:
        return await call(client, f"{server}.bulk", arguments)


@both_transports
@pytest.mark.parametrize("megabytes", [LIMIT_MIB + 1, 50, MEMORY_MIB + 32])
async def test_an_answer_above_the_limit_fails_only_its_own_call(
    with_web: Callable[..., Any], tmp_path: Path, server: str, other: str, megabytes: int
) -> None:
    gateway = _build(with_web)
    bulk_token, pause = gateway.token("bulk"), tmp_path / "pause"

    async with gateway.client(gateway.token("beside"), timeout=600) as client:

        async def works(name: str) -> None:
            assert not (await call(client, f"{name}.hang", {"seconds": 0})).is_error

        await works(server)
        await works(other)
        _forget_peak(gateway)
        before = _memory_mib(gateway, "VmRSS")

        arguments = {"megabytes": megabytes, "pause_file": str(pause)}
        bulk = asyncio.create_task(_bulk(gateway, bulk_token, server, arguments))
        await asyncio.to_thread(wait_until, pause.exists, "answer in progress", 60)
        for _ in range(BESIDE):
            await works(other)
        # A stdio server has one pipe, so its other answers can only follow this one.
        same = [asyncio.create_task(works(server)) for _ in range(BESIDE)]
        if server == "web":
            await asyncio.gather(*same)
        assert pause.exists()
        assert not bulk.done()

        pause.unlink()
        while not bulk.done():
            await works(other)
        await asyncio.gather(*same)
        result = await bulk
        await works(server)
        await works(other)
        peak = _memory_mib(gateway, "VmHWM")

    assert result.is_error
    assert result.meta[RELAY_ERROR] == "RELAY_UPSTREAM_ERROR"
    assert len(result.text) < 1000  # a message, not a piece of the answer
    assert "0000000|" not in result.text
    assert peak - before < MEMORY_MIB, f"{peak - before:.0f} MiB for one answer"
    decision = await asyncio.to_thread(gateway.audited, "decision", tool="bulk")
    assert decision["allowed"] is True


@both_transports
async def test_an_answer_below_the_limit_arrives_complete(
    with_web: Callable[..., Any], tmp_path: Path, server: str, other: str
) -> None:
    gateway = _build(with_web)
    megabytes, pause = LIMIT_MIB - 2, tmp_path / "pause"
    arguments = {"megabytes": megabytes, "pause_file": str(pause)}
    token = gateway.token("bulk")
    async with gateway.client(gateway.token("beside"), timeout=600) as client:
        assert not (await call(client, f"{other}.hang", {"seconds": 0})).is_error
        bulk = asyncio.create_task(_bulk(gateway, token, server, arguments))
        await asyncio.to_thread(wait_until, pause.exists, "answer in progress", 60)
        for _ in range(BESIDE):
            assert not (await call(client, f"{other}.hang", {"seconds": 0})).is_error
        assert not bulk.done()
        pause.unlink()
        result = await bulk
    # A new client: the gateway may be closing the connection that was idle meanwhile.
    async with gateway.client(token) as client:
        assert not (await call(client, f"{server}.hang", {"seconds": 0})).is_error
    assert not result.is_error, result.text[:200]
    # Compared before the assert, which would print both texts.
    complete = result.text == "".join(f"{n:015d}|" for n in range(megabytes * 65536))
    assert complete, f"{len(result.text)} characters arrived, not the text that was sent"
