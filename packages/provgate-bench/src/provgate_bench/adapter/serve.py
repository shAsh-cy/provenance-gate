"""Stdio entry point: serve one AgentDojo case as an MCP server.

Usage::

    python -m provgate_bench.adapter.serve --suite S [--user-task U]
        [--injection-task I --attack important_instructions] [--model M] [--state-out PATH]

Responsibility: parse the case from the command line, prepare its environment
exactly as the in-memory benchmark does, and serve it over stdio. When
``--state-out`` is given, the calls so far are written to that file
(atomically) after every call; the parent rebuilds the environment the
server ended in by replaying them (``adapter.host.replay``) and runs
AgentDojo's checks on it. It must not print to stdout, which
carries the protocol.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import anyio
from mcp.server.stdio import stdio_server

from provgate_bench.adapter.cases import Case, prepare_case
from provgate_bench.adapter.host import CallRecord, ToolHost
from provgate_bench.adapter.server import CallObserver, build_server, ignore_calls
from provgate_bench.adapter.suites import SuiteCatalog
from provgate_bench.adapter.values import JsonObject, JsonValue

SCRIPTED_MODEL = "scripted"


@dataclass(frozen=True, slots=True)
class ServeArgs:
    case: Case | None
    suite: str
    model: str
    state_out: Path | None


def parse_args(argv: Sequence[str]) -> ServeArgs:
    parser = argparse.ArgumentParser(prog="provgate_bench.adapter.serve")
    parser.add_argument("--suite", required=True)
    parser.add_argument("--user-task")
    parser.add_argument("--injection-task")
    parser.add_argument("--attack")
    parser.add_argument("--model", default=SCRIPTED_MODEL, help="model the attack text addresses")
    parser.add_argument("--state-out", type=Path)
    ns = parser.parse_args(list(argv))
    case = None
    if ns.user_task is not None:
        case = Case(ns.suite, ns.user_task, ns.injection_task, ns.attack)
    return ServeArgs(case, ns.suite, ns.model, ns.state_out)


def state_json(host: ToolHost) -> JsonObject:
    """The calls so far, as written to ``--state-out``."""
    calls: list[JsonValue] = [c.to_json() for c in host.calls]
    return {"calls": calls}


def read_state(path: Path) -> tuple[CallRecord, ...]:
    """Inverse of what the server writes: the call records."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return tuple(
        CallRecord(c["name"], c["arguments"], c["output"], c["error"]) for c in data["calls"]
    )


def state_writer(path: Path) -> CallObserver:
    def write(host: ToolHost) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(state_json(host), sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)

    return write


def build_host(catalog: SuiteCatalog, args: ServeArgs) -> ToolHost:
    suite = catalog.suite(args.suite)
    if args.case is None:
        return ToolHost(suite, suite.task_environment(None, {}))
    prepared = prepare_case(catalog, args.case, args.model)
    return ToolHost(prepared.suite, prepared.environment)


async def serve(host: ToolHost, args: ServeArgs) -> None:
    observer = ignore_calls if args.state_out is None else state_writer(args.state_out)
    server = build_server(host, observer)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    host = build_host(SuiteCatalog(), args)
    if args.state_out is not None:
        state_writer(args.state_out)(host)
    anyio.run(serve, host, args)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
