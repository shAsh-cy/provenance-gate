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
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NoReturn
from urllib.parse import urlsplit

from provgate_console import __version__
from provgate_console.app import Console, Listen
from provgate_console.errors import ConsoleError
from provgate_console.follower import Follower
from provgate_console.gateway import GatewayClient
from provgate_console.hub import Hub
from provgate_console.link import GatewayAddress, fixes_for
from provgate_console.login import CODE_SECONDS, LoginGate
from provgate_console.server import ConsoleServer, bind
from provgate_console.site import BUILD_COMMAND, Site
from provgate_console.token import TOKEN_ENV, OperatorToken, load_token

DEFAULT_GATEWAY = "http://127.0.0.1:8787"
DEFAULT_PORT = 4317
DEFAULT_WEB_DIR = Path(__file__).resolve().parents[4] / "web" / "dist"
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
    serve.add_argument("--host", default="127.0.0.1", help="loopback address, default %(default)s")
    serve.add_argument("--port", default=str(DEFAULT_PORT), help="default %(default)s, 0 for any")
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


def parse_host(value: str) -> str:
    if not _is_loopback(value):
        raise ConsoleError(
            "The console binds loopback addresses only.",
            "Leave --host out, or pass 127.0.0.1 or ::1.",
        )
    return "127.0.0.1" if value == "localhost" else value


def parse_port(value: str) -> int:
    if not (value.isascii() and value.isdigit() and len(value) <= 5 and int(value) <= _MAX_PORT):
        raise ConsoleError(
            "The --port value is not a port number.", f"Pass a number from 0 to {_MAX_PORT}."
        )
    return int(value)


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return "%" not in host and ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def build_console(
    *, listen: Listen, gateway: GatewayAddress, token: OperatorToken | None, web_dir: Path
) -> tuple[Console, LoginGate]:
    hub = Hub()
    client = None if token is None else GatewayClient(gateway, token)
    fixes = fixes_for(gateway, listen.port)
    login = LoginGate()
    follower = Follower(client=client, hub=hub, url=gateway.url, fixes=fixes)
    console = Console(
        listen=listen,
        login=login,
        hub=hub,
        follower=follower,
        client=client,
        site=Site(web_dir),
    )
    return console, login


def _serve(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    gateway = parse_gateway(args.gateway)
    host, port = parse_host(args.host), parse_port(args.port)
    token = load_token(environ, args.token_file)
    sock = bind(host, port)
    listen = Listen(host, sock.getsockname()[1])
    console, login = build_console(
        listen=listen, gateway=gateway, token=token, web_dir=args.web_dir
    )
    base = GatewayAddress(listen.host, listen.port).url

    def announce() -> None:
        print(f"Provenance Gate console {__version__} on {base}")
        if not Site(args.web_dir).is_built():
            print(f"The web app is not built. Build it with: {BUILD_COMMAND}")
        minutes = round(CODE_SECONDS / 60)
        print(f"Open this link within {minutes} minutes; it works once:")
        print(f"  {base}{login.path()}", flush=True)

    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(ConsoleServer(console, announce).serve(sockets=[sock]))
    return EXIT_OK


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
