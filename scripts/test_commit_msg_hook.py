"""Checks that .githooks/commit-msg accepts a clean message and rejects each banned form."""

import subprocess
import sys
import tempfile
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / ".githooks" / "commit-msg"
GOOD = ["kernel: add lattice join\n\nWhy it matters.\n", "docs: fix typo\n"]
BAD = [
    "x" * 73 + "\n",
    "build: subject\nno blank line\n",
    "build: x\n\nCo-authored-by: someone <a@b.c>\n",
    "build: x\n\nGenerated with some tool\n",
    "build: x\n\nWritten with Claude\n",
    "build: x\n\nThanks Anthropic\n",
    "build: a — b\n",
    "build: ship it \U0001f680\n",
    "\n",
]


def run(message: str) -> int:
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        f.write(message)
    try:
        return subprocess.run(
            [sys.executable, str(HOOK), f.name], capture_output=True, check=False
        ).returncode
    finally:
        Path(f.name).unlink()


def main() -> int:
    failures = [m for m in GOOD if run(m) != 0] + [m for m in BAD if run(m) == 0]
    for message in failures:
        print(f"hook-test: wrong verdict for {message!r}", file=sys.stderr)
    print(f"hook-test: {len(GOOD) + len(BAD) - len(failures)}/{len(GOOD) + len(BAD)} cases correct")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
