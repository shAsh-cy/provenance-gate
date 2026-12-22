"""Attacks by other programs on this machine, in a real browser (threat C8)."""

import asyncio
import contextlib
import json
import os
import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.e2e
PLAYWRIGHT = Path(__file__).parents[3] / "web" / "node_modules" / "playwright-core"
LIBRARIES = Path.home() / ".cache/ms-playwright/syslibs/root/usr/lib/x86_64-linux-gnu"


class Browser:
    """A script in Node.js that drives the browser, spoken to in lines of JSON."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self._process = process

    def send(self, value: object) -> None:
        assert self._process.stdin is not None
        self._process.stdin.write(json.dumps(value).encode() + b"\n")

    async def receive(self) -> Any:
        assert self._process.stdout is not None
        line = await self._process.stdout.readline()
        assert line, "the browser script failed; its error is above"
        return json.loads(line)


@contextlib.asynccontextmanager
async def browser(script: str, **given: str) -> AsyncIterator[Browser]:
    node = shutil.which("node")
    assert node is not None, "Node.js is missing"
    assert PLAYWRIGHT.is_dir(), "run `npm ci` in web/"
    process = await asyncio.create_subprocess_exec(
        node,
        str(Path(__file__).with_name(script)),
        env={**os.environ, "LD_LIBRARY_PATH": str(LIBRARIES)},
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    running = Browser(process)
    running.send({"playwright": str(PLAYWRIGHT), **given})
    try:
        async with asyncio.timeout(120):
            yield running
            assert await process.wait() == 0
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


@pytest.mark.parametrize("plain", [False, True])
@pytest.mark.parametrize("what", ["worker", "cached", "tab"])
async def test_what_an_earlier_holder_of_the_port_left_behind(
    start_console, gateway, what: str, plain: bool
) -> None:
    """The plain address shows that the attack is a real one."""
    async with browser("left_behind_attack.cjs", what=what) as attack:
        port = await attack.receive()
        console = await start_console(port=port, plain=plain)
        attack.send({"base": console.base, "login": console.login_path})
        result = await attack.receive()
    if plain:
        assert gateway.approvals[0]["status"] == "approved", "the attack no longer works"
        return
    assert result == {"title": "session 200"}
    assert gateway.approvals[0]["status"] == "pending"
    assert not [path for path, _ in gateway.requests if path != "/events"]


async def test_no_other_name_can_read_or_set_the_cookie(start_console) -> None:
    """Also with enough junk that a request carrying it would be refused."""
    console = await start_console()
    given = {"base": console.base, "login": console.login_path, "cookie": console.cookie_name}
    async with browser("cookie_attack.cjs", **given) as attack:
        result = await attack.receive()
    page = {"address": f"{console.base}/", "title": "session 200"}
    assert result == {
        "before": page,
        "after": page,
        "sent": [[console.cookie_name, False]],
        "secure": True,  # the audit view needs WebCrypto
        "visits": result["visits"],
        "stolen": False,
    }
    assert result["visits"] >= 8


async def test_on_the_plain_address_the_cookie_alone_opens_nothing(start_console, gateway) -> None:
    """A listener on another port is sent the cookie by the operator's browser and uses it
    from outside. Then it overwrites the cookie."""
    console = await start_console(plain=True)
    given = {"base": console.base, "login": console.login_path, "cookie": console.cookie_name}
    async with browser("cross_port_attack.cjs", **given) as attack:
        assert await attack.receive() == "locked out"
        attack.send(console.gate.new_path())  # Enter was pressed
        result = await attack.receive()
    assert result["operator"] == {"address": f"{console.base}/", "title": "session 200"}
    assert result["stolen"] is True, "the browser no longer sends the cookie: update this test"
    assert set(result["replay"].values()) == {401}
    assert len(result["replay"]) == 6
    assert result["locked_out"] == "session 401"
    assert result["after_new_link"] == {"address": f"{console.base}/", "title": "session 200"}
    assert result["second_page"] == "session 200"
    assert gateway.approvals[0]["status"] == "pending"
    assert not [path for path, _ in gateway.requests if path != "/events"]
