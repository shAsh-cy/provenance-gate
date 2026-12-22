"""Command line of the console.

Responsibility: check the options, read the token, assemble the service and
run it. Every error a person can cause ends in one plain sentence, a next step
and a non-zero exit. An option's value is never repeated in an error, because
someone may paste the token there. It must not hold request handling.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import ipaddress
import logging
import os
import socket
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NoReturn
from urllib.parse import urlsplit

from provgate_console import __version__
from provgate_console.app import PLAIN_NAME, RESTART, Console, Listen
from provgate_console.errors import ConsoleError
from provgate_console.follower import Follower
from provgate_console.gateway import GatewayClient
from provgate_console.hub import Hub
from provgate_console.link import GatewayAddress, Launch, fixes_for
from provgate_console.login import CODE_SECONDS, LoginGate
from provgate_console.server import ConsoleServer, bind
from provgate_console.site import BUILD_COMMAND, Site
from provgate_console.terminal import EnterKey, terminal_of
from provgate_console.token import TOKEN_ENV, load_token

DEFAULT_GATEWAY = "http://127.0.0.1:8787"
DEFAULT_PORT = 4317
CONFIG_ENV = "PROVGATE_CONFIG"
PRESS_ENTER = "Press Enter in the terminal of provgate-console for a new link."
DEFAULT_WEB_DIR = Path(__file__).resolve().parents[4] / "web" / "dist"
PLAIN_FLAG = "--plain-address"
WEAKER = (
    "This address is weaker: other programs on this machine share its cookies and can sign you "
    "out, and one that used the port before may still control pages at it and approve refused "
    "calls."
)
EXIT_OK, EXIT_USAGE = 0, 2
_MAX_PORT = 65535
_HELP = "Run `uv run provgate-console serve --help` to see the options."


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:  # argparse quotes the arguments in it
        raise ConsoleError("The command line has an unknown or incomplete option.", _HELP)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="provgate-console",
        description="The local web console of Provenance Gate.",
        allow_abbrev=False,
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    serve = sub.add_parser(
        "serve",
        help="serve the web app and the console API on this machine",
        epilog=f"The operator token is read from {TOKEN_ENV} or from --token-file.",
        allow_abbrev=False,
    )
    serve.add_argument("--gateway", default=DEFAULT_GATEWAY, help="default %(default)s")
    serve.add_argument("--port", help=f"default {DEFAULT_PORT}, 0 for any")
    serve.add_argument(
        PLAIN_FLAG,
        action="store_true",
        help="for a browser that cannot open the usual address: serve on http://127.0.0.1 "
        f"with a random port. {WEAKER}",
    )
    serve.add_argument("--token-file", type=Path, help="file of mode 600 with the operator token")
    serve.add_argument(
        "--web-dir", type=Path, default=DEFAULT_WEB_DIR, help="the built web app, default web/dist"
    )
    return parser


def parse_gateway(value: str) -> GatewayAddress:
    """The address in a plain loopback ``http`` URL. The token is sent there in clear."""
    try:
        url = urlsplit(value)
        host, port = url.hostname, url.port
    except ValueError:
        host, port, url = None, None, urlsplit("")
    plain = url.scheme == "http" and "@" not in url.netloc and url.path in ("", "/")
    if host is None or port is None or not plain or url.query or url.fragment:
        raise ConsoleError(
            "The --gateway value is not a URL of the form http://HOST:PORT.",
            f"Pass for example --gateway {DEFAULT_GATEWAY}.",
        )
    if not _is_loopback(host):
        raise ConsoleError(
            "The gateway must be on this machine, because the token is sent to it in clear.",
            f"Pass a loopback address, for example --gateway {DEFAULT_GATEWAY}.",
        )
    return GatewayAddress(host, port)


def parse_port(value: str | None, plain: bool) -> int:
    if value is None:
        return 0 if plain else DEFAULT_PORT
    if not (value.isascii() and value.isdigit() and len(value) <= 5 and int(value) <= _MAX_PORT):
        raise ConsoleError(
            "The --port value is not a port number.", f"Pass a number from 0 to {_MAX_PORT}."
        )
    if plain and int(value) != 0:
        raise ConsoleError(f"With {PLAIN_FLAG} the port is always random.", "Leave --port out.")
    return int(value)


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return "%" not in host and ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def launch_of(
    args: argparse.Namespace, gateway: GatewayAddress, port: int, environ: Mapping[str, str]
) -> Launch:
    """The options a restart needs. The port is the bound one."""
    arguments = ["--gateway", gateway.url]
    arguments += [PLAIN_FLAG] if args.plain_address else ["--port", str(port)]
    if args.web_dir != DEFAULT_WEB_DIR:
        arguments += ["--web-dir", str(args.web_dir)]
    token_file = None if args.token_file is None else str(args.token_file)
    return Launch(tuple(arguments), token_file, bool(environ.get(CONFIG_ENV)))


def check_web_dir(site: Site, token_file: Path | None) -> None:
    if token_file is not None and site.holds(token_file):
        raise ConsoleError(
            "The token file is inside the --web-dir directory, which the console serves.",
            "Move the token file, or pass the directory of the built web app.",
        )


class TerminalSide:
    """The terminal's side of a running console: the banner and the login links."""

    def __init__(self, listen: Listen, site: Site, login: LoginGate, terminal: int | None) -> None:
        self._listen = listen
        self._site = site
        self._login = login
        self._terminal = terminal
        self._enter: EnterKey | None = None

    def announce(self) -> None:
        print(f"Provenance Gate console {__version__} on {self._listen.origin}")
        if self._listen.name == PLAIN_NAME:
            print(WEAKER)
        else:
            print(f"If your browser cannot open this address, start again with {PLAIN_FLAG}.")
        if not self._site.is_built():
            print(f"The web app is not built. Build it with: {BUILD_COMMAND}")
        self._print_link()
        if self._terminal is None:
            print("There is no terminal to ask for a new link: that needs a restart.", flush=True)
            return
        print("Press Enter here for a new link.", flush=True)
        self._enter = EnterKey(self._terminal, self._print_link)
        self._enter.start()

    def close(self) -> None:
        if self._enter is not None:
            self._enter.stop()

    def _print_link(self) -> None:
        minutes = round(CODE_SECONDS / 60)
        print(f"Open this link within {minutes} minutes; it works once:")
        print(f"  {self._listen.origin}{self._login.new_path()}", flush=True)


def _serve(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    gateway = parse_gateway(args.gateway)
    plain = bool(args.plain_address)
    port = parse_port(args.port, plain)
    token = load_token(environ, args.token_file)
    site = Site(args.web_dir)
    check_web_dir(site, args.token_file)
    sockets = bind(port, both=not plain)
    port = sockets[0].getsockname()[1]
    listen = Listen(PLAIN_NAME, port) if plain else Listen.fresh(port)
    login, hub, terminal = LoginGate(), Hub(), terminal_of(sys.stdin)
    client = None if token is None else GatewayClient(gateway, token)
    launch = launch_of(args, gateway, listen.port, environ)
    console = Console(
        listen=listen,
        login=login,
        hub=hub,
        follower=Follower(
            client=client, hub=hub, url=gateway.url, fixes=fixes_for(gateway, launch)
        ),
        client=client,
        site=site,
        new_link=RESTART if terminal is None else PRESS_ENTER,
    )
    side = TerminalSide(listen, site, login, terminal)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_run(console, side, sockets))
    return EXIT_OK


async def _run(console: Console, side: TerminalSide, sockets: list[socket.socket]) -> None:
    try:
        await ConsoleServer(console, side.announce).serve(sockets=sockets)
    finally:
        side.close()


def _log_to_stderr() -> None:
    logging.basicConfig(level=logging.WARNING, format="%(message)s", stream=sys.stderr)
    logging.getLogger("provgate_console").setLevel(logging.INFO)


def main(argv: Sequence[str] | None = None) -> int:
    _log_to_stderr()
    try:
        return _serve(build_parser().parse_args(argv), os.environ)
    except ConsoleError as error:
        print(error, file=sys.stderr)
        return EXIT_USAGE
