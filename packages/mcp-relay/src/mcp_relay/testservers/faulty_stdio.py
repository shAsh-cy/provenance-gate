"""An MCP server over stdio that misbehaves on request, for the failure tests.

The name of the called tool says what goes wrong. ``FAULTY_JOURNAL`` names a
file that gets one line per start and per call, written before anything else
happens, so a test can prove that no call ran twice. ``FAULTY_DESCRIPTION``
optionally names a file whose text describes the tool ``ok``, so a test can
change a definition while the server is down. ``stuck`` stops in the middle of
its answer, and ``deaf`` before it, until the file ``FAULTY_RESUME`` exists;
neither reads its input meanwhile. ``orphan`` exits and leaves a child behind,
``parent`` starts one and goes on; both write its process id to the journal.
While ``FAULTY_FROZEN`` exists, a new process does nothing at all, and with
``FAULTY_STUBBORN`` it and its children ignore SIGTERM.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

TOOLS = (
    "ok",
    "exit",
    "answer_and_exit",
    "huge",
    "huge_id_last",
    "huge_no_id",
    "garbage",
    "close_stdin",
    "close_stdout",
    "orphan",
    "parent",
    "hang",
    "stuck",
    "deaf",
)
HUGE_BYTES = 40 * 1024 * 1024


def journal(line: str) -> None:
    with Path(os.environ["FAULTY_JOURNAL"]).open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def write(data: bytes) -> None:
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def reply(request_id: object, result: dict[str, object]) -> None:
    body = {"jsonrpc": "2.0", "id": request_id, "result": {"resultType": "complete", **result}}
    write(json.dumps(body).encode() + b"\n")


def tools() -> list[dict[str, object]]:
    path = os.environ.get("FAULTY_DESCRIPTION")
    text = "" if path is None else Path(path).read_text(encoding="utf-8")
    return [
        {"name": name, "description": text, "inputSchema": {"type": "object"}} for name in TOOLS
    ]


def huge(tool: str, request_id: object) -> None:
    text = b"x" * HUGE_BYTES
    encoded = json.dumps(request_id).encode()
    if tool == "huge":
        write(b'{"jsonrpc":"2.0","id":' + encoded + b',"result":{"a":"' + text + b'"}}\n')
    elif tool == "huge_id_last":
        write(b'{"result":{"a":"' + text + b'"},"id":' + encoded + b',"jsonrpc":"2.0"}\n')
    else:
        middle = b',"id":' + encoded + b',"b":"' + text + b'"}\n'
        write(b'{"result":{"a":"' + text + b'"}' + middle)


def call(tool: str, request_id: object) -> None:
    journal(tool)
    answer: dict[str, object] = {"content": [{"type": "text", "text": "fine"}]}
    if tool.startswith("huge"):
        huge(tool, request_id)
    elif tool == "exit":
        os._exit(3)
    elif tool == "close_stdin":
        os.close(0)
        time.sleep(3600)
    elif tool == "close_stdout":
        os.close(1)
        time.sleep(3600)
    elif tool == "orphan":
        start_child()
        os._exit(3)
    elif tool == "parent":
        start_child()
    elif tool == "garbage":
        write(b"\xff\xfe not json\n\n" + b"[" * 100000 + b"\n")
    elif tool == "stuck":
        write(b" ")
        wait_for(os.environ["FAULTY_RESUME"])
    elif tool == "deaf":
        wait_for(os.environ["FAULTY_RESUME"])
    if tool != "hang":
        reply(request_id, answer)
    if tool == "answer_and_exit":
        os._exit(3)


def start_child() -> None:
    child = subprocess.Popen(["/bin/sleep", "60"])  # an ignored signal stays ignored in it
    journal(f"child {child.pid}")


def wait_for(path: str, there: bool = True) -> None:
    while Path(path).exists() is not there:
        time.sleep(0.02)


def main() -> None:
    if "FAULTY_STUBBORN" in os.environ:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    journal("start")
    if "FAULTY_FROZEN" in os.environ:
        wait_for(os.environ["FAULTY_FROZEN"], there=False)
    info = {"capabilities": {"tools": {}}, "serverInfo": {"name": "f", "version": "1"}}
    while line := sys.stdin.buffer.readline():
        message = json.loads(line)
        method, request_id = message["method"], message.get("id")
        if request_id is None:
            continue
        if method == "initialize":
            reply(request_id, {"protocolVersion": "2025-06-18", **info})
        elif method == "tools/list":
            reply(request_id, {"tools": tools()})
        elif method == "tools/call":
            call(message["params"]["name"], request_id)
        else:
            error = {"code": -32601, "message": "no"}
            write(json.dumps({"jsonrpc": "2.0", "id": request_id, "error": error}).encode() + b"\n")


if __name__ == "__main__":
    main()
