"""List every Hypothesis property and its example count under each profile.

Responsibility: find every test function decorated with ``@given`` under
``packages/*/tests`` (by reading the source, not by running it), ask the root
``conftest.py`` how many examples it gets in the ``fast``, ``check`` and
``full`` profiles, and print a Markdown table for docs/STATUS.md. It must not
change a count: the root conftest decides them.
"""

from __future__ import annotations

import ast
import importlib.util
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parent.parent
PROFILES = ("fast", "check", "full")


def _conftest() -> ModuleType:
    spec = importlib.util.spec_from_file_location("root_conftest", ROOT / "conftest.py")
    if spec is None or spec.loader is None:
        raise SystemExit("cannot load the root conftest.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _decorator_name(node: ast.expr) -> str:
    target = node.func if isinstance(node, ast.Call) else node
    if isinstance(target, ast.Attribute):
        return target.attr
    return target.id if isinstance(target, ast.Name) else ""


def properties(source: str) -> Iterator[tuple[str, int | None]]:
    """Each ``@given`` test name in ``source`` and its ``@settings(max_examples=...)``."""
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        names = [_decorator_name(d) for d in node.decorator_list]
        if "given" not in names or not node.name.startswith("test"):
            continue
        override = None
        for decorator in node.decorator_list:
            if isinstance(decorator, ast.Call) and _decorator_name(decorator) == "settings":
                for keyword in decorator.keywords:
                    value = keyword.value
                    if keyword.arg == "max_examples" and isinstance(value, ast.Constant):
                        override = value.value if isinstance(value.value, int) else None
        yield node.name, override


def rows(examples_for: Callable[[str, str], int]) -> list[tuple[str, list[int]]]:
    found = []
    for path in sorted(ROOT.glob("packages/*/tests/**/test_*.py")):
        rel = path.relative_to(ROOT).as_posix()
        for name, override in properties(path.read_text(encoding="utf-8")):
            node_id = f"{rel}::{name}"
            counts = [override or examples_for(profile, node_id) for profile in PROFILES]
            found.append((node_id, counts))
    return found


def table(found: list[tuple[str, list[int]]]) -> str:
    lines = ["| Property | fast | check | full |", "|---|---|---|---|"]
    for node_id, counts in found:
        lines.append(f"| `{node_id}` | " + " | ".join(f"{c:,}" for c in counts) + " |")
    lines.append("")
    lines.append(f"{len(found)} properties.")
    return "\n".join(lines)


def main() -> int:
    conftest = _conftest()
    print(table(rows(conftest.examples_for)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
