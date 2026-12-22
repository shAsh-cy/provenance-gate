"""Check docs/TEST_MATRIX.md against the repository: ``python scripts/check_test_matrix.py``.

Responsibility: fail when the matrix no longer describes the code. The file
has two tables. ``Tests`` has one row per component with the columns of
``COLUMNS``; ``Modules`` lists, for the same components, every source file by
its path. A file is never matched by a pattern, so a new module or view that
nobody added to a row fails the check, as does a row naming a file that is
gone. In a test cell, every backticked ``path::name`` must exist: a Python
test function, or the title of a vitest or Playwright test. A test in the
property column must be a Hypothesis property, and one in the end to end
column must carry the ``e2e`` marker or live in ``web/e2e``. A cell without a
test needs ``none:`` and a reason; ``in progress`` counts as a reason only
with ``--allow-in-progress``. It must not run a test or judge whether a test
covers what its row says: a person reads the tests for that.
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MATRIX = "docs/TEST_MATRIX.md"
TEST_COLUMNS = ("Unit", "Property", "Integration", "End to end", "Failure injected")
COLUMNS = ("Component", *TEST_COLUMNS, "Command")
MODULE_COLUMNS = ("Component", "Modules")
PYTHON_SOURCES = (
    "packages/*/src/**/*.py",
    "packages/*/baselines/*/*.py",
    "scripts/*.py",
    "mutants/*.py",
)
WEB_SOURCES = ("web/src/**/*.tsx",)
IN_PROGRESS = "in progress"
_REASON = re.compile(r"none: \S.*\S")
_CODE = re.compile(r"`([^`]+)`")
_MAKE = re.compile(r"\bmake ([a-z][a-z0-9-]*)")
_TITLE = re.compile(r"""\b(?:it|test)(?:\.each\(.*\))?\(\s*(["'`])(.*?)(?<!\\)\1""")
MIN_REASON = 12
"""Shortest accepted reason, so ``none: n/a`` does not pass."""


@dataclass(frozen=True, slots=True)
class Row:
    component: str
    cells: dict[str, str]


@dataclass(frozen=True, slots=True)
class TestKind:
    is_property: bool
    is_e2e: bool


# ---- the matrix ---------------------------------------------------------------------


def _split(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def table(text: str, columns: Sequence[str]) -> list[Row]:
    """Rows of the tables whose header is exactly ``columns``, in file order."""
    rows: list[Row] = []
    inside = False
    for line in text.splitlines():
        if not line.startswith("|"):
            inside = False
            continue
        cells = _split(line)
        if cells == list(columns):
            inside = True
        elif inside and not set(line) <= set("|-: "):
            if len(cells) != len(columns):
                raise ValueError(f"row {cells[0]!r} has {len(cells)} cells, not {len(columns)}")
            rows.append(Row(cells[0], dict(zip(columns, cells, strict=True))))
    return rows


# ---- the repository -----------------------------------------------------------------


def _is_code(path: Path) -> bool:
    """False for a package marker: a docstring, imports and ``__all__`` only."""
    if path.suffix != ".py" or path.name != "__init__.py":
        return True
    body = ast.parse(path.read_text(encoding="utf-8")).body
    return any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) for n in body)


def sources(root: Path) -> set[str]:
    """Every file that needs a row, relative to ``root``."""
    found = {p for pattern in (*PYTHON_SOURCES, *WEB_SOURCES) for p in root.glob(pattern)}
    return {
        path.relative_to(root).as_posix()
        for path in found
        if ".venv" not in path.parts
        and "node_modules" not in path.parts
        and ".test." not in path.name
        and _is_code(path)
    }


def _names(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} | {
        n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)
    }


@cache
def python_tests(path: Path) -> dict[str, TestKind]:
    """Test functions of a file, by name (``Class::name`` inside a class)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    marks = [n for n in tree.body if isinstance(n, ast.Assign) and "pytestmark" in _names(n)]
    whole_file = any("e2e" in _names(mark) for mark in marks)
    found: dict[str, TestKind] = {}
    for prefix, body in _scopes(tree):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                decorators = [_names(d) for d in node.decorator_list]
                e2e = whole_file or any("e2e" in names for names in decorators)
                given = any("given" in names for names in decorators)
                found[prefix + node.name] = TestKind(given, e2e)
    return {name: test for name, test in found.items() if "test" in name}


def _scopes(tree: ast.Module) -> Iterator[tuple[str, list[ast.stmt]]]:
    yield "", tree.body
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            yield f"{node.name}::", node.body


@cache
def web_tests(path: Path) -> frozenset[str]:
    """Titles of the tests of a vitest or Playwright file."""
    return frozenset(m.group(2) for m in _TITLE.finditer(path.read_text(encoding="utf-8")))


# ---- the checks ---------------------------------------------------------------------


def _check_test(root: Path, reference: str, column: str) -> str | None:
    """What is wrong with one named test, or None."""
    name, _, test = reference.partition("::")
    path = root / name
    if not path.is_file():
        return f"no such file: {reference}"
    if path.suffix != ".py":
        found = _web_test(name, test, web_tests(path))
    else:
        found = python_tests(path).get(test)
    if found is None:
        return f"no such test: {reference}"
    if column == "Property" and not found.is_property:
        return f"not a Hypothesis property: {reference}"
    if column == "End to end" and not found.is_e2e:
        return f"not marked e2e: {reference}"
    return None


def _web_test(name: str, title: str, titles: frozenset[str]) -> TestKind | None:
    return TestKind(False, name.startswith("web/e2e/")) if title in titles else None


def _check_cell(root: Path, column: str, cell: str, allow_in_progress: bool) -> list[str]:
    if cell.startswith(IN_PROGRESS):
        return [] if allow_in_progress else ["is still in progress"]
    if _REASON.fullmatch(cell) and len(cell) >= MIN_REASON:
        return []
    references = _CODE.findall(cell)
    if references:
        problems = [_check_test(root, r, column) if "::" in r else r for r in references]
        return [p if "::" in p else f"names no test: {p}" for p in problems if p]
    return ["has neither a test nor a reason (`none: ...`)"]


def _check_command(root: Path, cell: str, targets: frozenset[str]) -> list[str]:
    if cell.startswith(IN_PROGRESS) or not _CODE.findall(cell):
        return ["names no command"]
    return [f"no such make target: {t}" for t in _MAKE.findall(cell) if t not in targets]


def _make_targets(root: Path) -> frozenset[str]:
    text = (root / "Makefile").read_text(encoding="utf-8")
    return frozenset(re.findall(r"^([a-z][a-z0-9-]*):(?!=)", text, re.MULTILINE))


def _check_tests(root: Path, rows: list[Row], allow_in_progress: bool) -> list[str]:
    targets = _make_targets(root)
    problems: list[str] = []
    for row in rows:
        for column in TEST_COLUMNS:
            found = _check_cell(root, column, row.cells[column], allow_in_progress)
            problems += [f"{row.component}, {column}: {problem}" for problem in found]
        for problem in _check_command(root, row.cells["Command"], targets):
            problems.append(f"{row.component}, Command: {problem}")
    return problems


def _check_modules(
    root: Path, modules: list[Row], components: set[str], allow_in_progress: bool
) -> list[str]:
    known = sources(root)
    listed: set[str] = set()
    problems: list[str] = []
    for row in modules:
        cell = row.cells["Modules"]
        paths = _CODE.findall(cell)
        listed.update(paths)
        if row.component not in components:
            problems.append(f"{row.component}: has modules but no row of tests")
        if not paths and not (allow_in_progress and cell.startswith(IN_PROGRESS)):
            problems.append(f"{row.component}: lists no module")
    problems += [f"{path}: no row in {MATRIX}" for path in sorted(known - listed)]
    problems += [f"{path}: listed but not a source file" for path in sorted(listed - known)]
    missing = components - {row.component for row in modules}
    problems += [f"{name}: no row in the table of modules" for name in sorted(missing)]
    return problems


def _repeated(rows: list[Row]) -> list[str]:
    names = [row.component for row in rows]
    repeated = sorted({name for name in names if names.count(name) > 1})
    return [f"{name}: more than one row" for name in repeated]


def check(root: Path, allow_in_progress: bool = False) -> list[str]:
    """Every problem of the matrix under ``root``; empty when it is correct."""
    path = root / MATRIX
    if not path.is_file():
        return [f"{MATRIX} is missing"]
    text = path.read_text(encoding="utf-8")
    try:
        tests, modules = table(text, COLUMNS), table(text, MODULE_COLUMNS)
    except ValueError as exc:
        return [str(exc)]
    if not tests or not modules:
        return [f"{MATRIX} needs a table of tests and a table of modules"]
    components = {row.component for row in tests}
    return [
        *_repeated(tests),
        *_repeated(modules),
        *_check_tests(root, tests, allow_in_progress),
        *_check_modules(root, modules, components, allow_in_progress),
    ]


def main(argv: Sequence[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description="check docs/TEST_MATRIX.md")
    parser.add_argument(
        "--allow-in-progress",
        action="store_true",
        help="accept cells of parts that are still being built",
    )
    args = parser.parse_args(argv)
    problems = check(root, args.allow_in_progress)
    for problem in problems:
        print(problem)
    print(f"test matrix: {len(problems)} problems" if problems else "test matrix: ok")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
