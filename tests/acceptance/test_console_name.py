"""The console answers only at the random name it prints (ADR 0078)."""

import re
import socket
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from acceptance_kit import fake_token, free_port
from console_kit import KEY_HEADER, Console, Tab, browser, error_of, has_ipv6_loopback

pytestmark = pytest.mark.e2e

SHORT = 4096
"""Bytes of a page that only says to open the printed link."""


def _name(console: Console) -> str:
    found = re.fullmatch(r"http://([a-z0-9]{20})\.localhost:(\d+)", console.origin)
    assert found is not None, f"not a random name: {console.origin}"
    assert int(found.group(2)) == console.port
    return found.group(1)


def _parts(response: httpx.Response, tab: Tab, *others: str) -> list[str]:
    """What a refused request learned."""
    seen = f"{response.headers}{response.text}"
    cookies = list(tab.http.cookies.values())
    return [part for part in (*others, tab.key, tab.csrf, *cookies) if part in seen]


def test_every_start_has_a_new_name(new_console: Callable[..., Console]) -> None:
    names = [_name(new_console()) for _ in range(3)]
    assert len(set(names)) == 3


@pytest.mark.parametrize(
    "host", ["127.0.0.1", "localhost", "[::1]", "other.localhost", "x.{name}.localhost"]
)
def test_any_other_host_gets_a_short_page_and_nothing_else(
    new_console: Callable[..., Console], host: str
) -> None:
    console = new_console()
    tab = console.log_in()
    console.press_enter()  # an unused link, so that the refusal is not about the code
    # The one name that holds the real one was sent by the client, not revealed to it.
    sent = host.format(name=_name(console))
    with browser(console.origin) as http:
        http.headers["Host"] = f"{sent}:{console.port}"
        http.headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in tab.http.cookies.items())
        http.headers[KEY_HEADER] = tab.key
        paths = ("/", "/index.html", "/api/session", "/api/approvals", "/data/evidence.json")
        for path in (*paths, console.login_path):
            response = http.get(path)
            assert response.status_code == 403, path
            assert "set-cookie" not in response.headers
            assert "location" not in response.headers
            assert len(response.content) < SHORT
            assert _parts(response, tab, _name(console)) == []


def test_the_name_of_an_earlier_start_is_refused(new_console: Callable[..., Console]) -> None:
    old, new = new_console(), new_console()
    with browser(new.origin) as http:
        http.headers["Host"] = f"{_name(old)}.localhost:{new.port}"
        response = http.get("/")
        assert response.status_code == 403
        assert _name(new) not in f"{response.headers}{response.text}"


def test_every_refused_host_gets_the_same_line(new_console: Callable[..., Console]) -> None:
    console = new_console()
    texts = set()
    with browser(console.origin) as http:
        right = http.headers["Host"]
        for host in ("127.0.0.1", f"localhost:{console.port}", right.split(":")[0], f"{right}1"):
            for method, path in (("GET", "/"), ("POST", "/api/approvals/x/approve")):
                response = http.request(method, path, headers={"Host": host})
                assert response.status_code == 403
                assert response.headers["content-type"].startswith("text/plain")
                texts.add(response.text)
    (line,) = texts
    assert len(line.strip().splitlines()) == 1


@pytest.mark.parametrize("address", ["127.0.0.1", "::1"])
def test_it_does_not_start_beside_a_program_that_holds_its_port(
    tmp_path: Path, address: str
) -> None:
    """A browser may try either address, so a program on one of them could get the link."""
    if address == "::1" and not has_ipv6_loopback():
        pytest.skip("this machine has no ::1")
    family = socket.AF_INET6 if address == "::1" else socket.AF_INET
    with socket.socket(family) as other:
        other.bind((address, 0))
        other.listen()
        port = int(other.getsockname()[1])
        gateway = f"http://127.0.0.1:{free_port()}"
        console = Console(tmp_path / "console", gateway, fake_token(), port=port)
        try:
            assert console.service.wait(60) != 0
            output = console.service.output()
            assert str(port) in output
            assert "/login?code=" not in output
            assert "Traceback" not in output
        finally:
            console.stop()


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "other.localhost"])
def test_an_origin_with_another_name_may_not_post(
    new_console: Callable[..., Console], host: str
) -> None:
    console = new_console()
    _name(console)
    tab = console.log_in()
    refused = tab.resolve("0" * 32, Origin=f"http://{host}:{console.port}")
    assert error_of(refused) == "bad_origin"


def test_the_plain_address_is_opt_in_and_keeps_every_other_check(
    new_console: Callable[..., Console],
) -> None:
    token = fake_token()
    consoles = [new_console(None, token, "--plain-address") for _ in range(3)]
    for console in consoles:
        assert console.origin == f"http://127.0.0.1:{console.port}"
        assert re.search(r"weaker|less (safe|secure)", console.service.output(), re.IGNORECASE)
    assert len({console.port for console in consoles}) == 3
    console = consoles[0]
    tab = console.log_in()
    with console.anonymous() as thief:
        thief.headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in tab.http.cookies.items())
        assert error_of(thief.get("/api/session")) == "no_session"
    for host in ("localhost", "[::1]", "x.localhost"):
        response = tab.http.get("/api/session", headers={"Host": f"{host}:{console.port}"})
        assert response.status_code == 403
        assert _parts(response, tab) == []
    assert error_of(tab.resolve("0" * 32, Origin="http://localhost")) == "bad_origin"
