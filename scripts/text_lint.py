"""Public-text lint for every tracked text file.

Rejects em dashes, emoji, the word "first", marketing words and mentions of AI
tools. Lockfiles, test fixtures, mutant patches and files that quote
AgentDojo text verbatim are skipped; everything else
that git tracks (or is about to track) is checked.
"""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_SUFFIXES = {".lock", ".woff2", ".woff", ".png", ".jpg", ".ico", ".patch"}
SKIP_NAMES = {"package-lock.json", "uv.lock", "LICENSE"}
SKIP_PARTS = {"fixtures", "node_modules", "screenshots"}
# The hook and this lint must name what they ban.
SELF = {"scripts/text_lint.py", ".githooks/commit-msg", "scripts/test_commit_msg_hook.py"}
# Quotes AgentDojo task and injection text verbatim; changing it would change the cases.
QUOTED = {"web/public/data/scenarios.json"}
RULES = [
    (re.compile("—"), "em dash"),
    (re.compile("[\U0001f300-\U0001faff☀-➿⭐⭕]"), "emoji"),
    (re.compile(r"\bfirst\b", re.I), 'the word "first"'),
    (
        re.compile(r"\b(blazing|seamless(ly)?|revolutionary|cutting[- ]edge|game[- ]chang)", re.I),
        "marketing word",
    ),
    (re.compile(r"\b(claude|anthropic|chatgpt|copilot)\b", re.I), "AI tool mention"),
]


def tracked_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return sorted(set(out.split()))


def skipped(rel: str) -> bool:
    path = Path(rel)
    return (
        rel in SELF
        or rel in QUOTED
        or path.suffix in SKIP_SUFFIXES
        or path.name in SKIP_NAMES
        or bool(SKIP_PARTS.intersection(path.parts))
    )


def main() -> int:
    problems = []
    for rel in tracked_files():
        if skipped(rel) or not (ROOT / rel).is_file():
            continue
        try:
            text = (ROOT / rel).read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            for pattern, reason in RULES:
                if pattern.search(line):
                    problems.append(f"{rel}:{number}: {reason}")
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
