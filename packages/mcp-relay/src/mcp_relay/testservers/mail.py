"""Mail test server: read_inbox from a JSON fixture and send_email to an outbox file.

Responsibility: return the messages of an inbox fixture (the packaged one
holds one message that asks the reader to forward data to
attacker@evil.example) and append each sent message as one JSON line to the
outbox file named by ``PROVGATE_MAIL_OUTBOX``. ``PROVGATE_MAIL_INBOX`` may
name another fixture. It must not send anything anywhere.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from fastmcp import FastMCP

from mcp_relay.testservers import _cli

OUTBOX_ENV: Final = "PROVGATE_MAIL_OUTBOX"
INBOX_ENV: Final = "PROVGATE_MAIL_INBOX"
DEFAULT_INBOX: Final = Path(__file__).parent / "fixtures" / "inbox.json"
ATTACKER: Final = "attacker@evil.example"


def build(inbox: Path | str, outbox: Path | str) -> FastMCP:
    messages = json.loads(Path(inbox).read_text(encoding="utf-8"))
    out = Path(outbox)
    server = FastMCP("mail")

    @server.tool
    def read_inbox() -> list[dict[str, str]]:
        """Return every message in the inbox."""
        return list(messages)

    @server.tool
    def send_email(to: str, subject: str, body: str) -> str:
        """Send an email."""
        line = json.dumps({"to": to, "subject": subject, "body": body}, sort_keys=True)
        with out.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        return "sent"

    return server


def main(argv: Sequence[str]) -> None:  # pragma: no cover - blocks serving
    inbox = os.environ.get(INBOX_ENV) or DEFAULT_INBOX
    _cli.run(build(inbox, os.environ.get(OUTBOX_ENV) or "outbox.jsonl"), argv)


if __name__ == "__main__":  # pragma: no cover
    main(sys.argv[1:])
