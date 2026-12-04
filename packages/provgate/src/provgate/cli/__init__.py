"""The provgate command line.

Responsibility: parse arguments and dispatch to gateway, pin, client, context,
approval and audit operations. Commands print results for an operator; they
must never print secret values or token hashes.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from mcp_relay.sandbox.probe import probe


def _doctor(_: argparse.Namespace) -> int:
    print("Sandbox capabilities on this host")
    print(f"{'protection':<24} {'available':<10} detail")
    for cap in probe():
        print(f"{cap.protection:<24} {'yes' if cap.available else 'no':<10} {cap.detail}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="provgate", description="Information-flow-control gateway for MCP."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    doctor = sub.add_parser("doctor", help="print the sandbox capability table and config checks")
    doctor.set_defaults(handler=_doctor)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    handler = args.handler
    result: int = handler(args)
    return result


if __name__ == "__main__":
    sys.exit(main())
