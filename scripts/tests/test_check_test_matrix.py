"""Unit tests for scripts/check_test_matrix.py, on a small repository made for each test."""

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location(
    "check_test_matrix", ROOT / "scripts" / "check_test_matrix.py"
)
assert _SPEC is not None
assert _SPEC.loader is not None
matrix = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = matrix  # dataclasses look their module up
_SPEC.loader.exec_module(matrix)

MODULE = "packages/p/src/p/a.py"
VIEW = "web/src/views/View.tsx"
TESTS = "packages/p/tests/test_a.py"
WEB = "web/src/views/view.test.tsx"
REASON = "none: there is nothing to break"
CELLS = {
    "Unit": f"`{TESTS}::test_plain`<br>`{WEB}::draws a (small) view`",
    "Property": f"`{TESTS}::test_rule`",
    "Integration": f"`{TESTS}::TestGroup::test_inside`",
    "End to end": f"`{TESTS}::test_process`",
    "Failure injected": REASON,
    "Command": "`make unit`",
}


def _write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _matrix(root: Path, modules: str = f"`{MODULE}`<br>`{VIEW}`", **cells: str) -> None:
    values = {**CELLS, **{name.replace("_", " "): value for name, value in cells.items()}}
    lines = [
        "| " + " | ".join(matrix.COLUMNS) + " |",
        "|" + "---|" * len(matrix.COLUMNS),
        "| Part | " + " | ".join(values[name] for name in matrix.COLUMNS[1:]) + " |",
        "",
        "| Component | Modules |",
        "|---|---|",
        f"| Part | {modules} |",
        "",
    ]
    _write(root, matrix.MATRIX, "\n".join(lines))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _write(tmp_path, MODULE, "X = 1\n")
    _write(tmp_path, "packages/p/src/p/__init__.py", '"""Package."""\nfrom p.a import X\n')
    _write(tmp_path, VIEW, "export const View = 1;\n")
    _write(
        tmp_path,
        TESTS,
        "import pytest\nfrom hypothesis import given\n\n"
        "def test_plain(): ...\n\n@given(1)\ndef test_rule(x): ...\n\n"
        "@pytest.mark.e2e\nasync def test_process(): ...\n\n"
        "class TestGroup:\n    def test_inside(self): ...\n",
    )
    _write(tmp_path, WEB, 'describe("v", () => {\n  it("draws a (small) view", () => {});\n});\n')
    _write(tmp_path, "Makefile", "RUN := x\n\nunit: ## run\n\ttrue\n")
    _matrix(tmp_path)
    return tmp_path


def test_a_correct_matrix_has_no_problems(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert matrix.main([], repo) == 0
    assert capsys.readouterr().out == "test matrix: ok\n"


def test_the_committed_matrix_is_correct() -> None:
    assert matrix.check(ROOT, allow_in_progress=True) == []


@pytest.mark.parametrize(
    "path",
    [
        "packages/p/src/p/deep/new.py",
        "packages/q/src/q/new.py",
        "packages/p/baselines/other/run.py",
        "scripts/new.py",
        "web/src/views/checkpoint/New.tsx",
    ],
)
def test_a_new_module_without_a_row_fails(
    repo: Path, path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(repo, path, "Y = 1\n")
    assert matrix.main([], repo) == 1
    assert f"{path}: no row in docs/TEST_MATRIX.md" in capsys.readouterr().out


def test_an_init_module_with_code_needs_a_row(repo: Path) -> None:
    init = "packages/p/src/p/__init__.py"
    _write(repo, init, "def work(): ...\n")
    assert matrix.check(repo) == [f"{init}: no row in docs/TEST_MATRIX.md"]


def test_a_listed_module_that_is_gone_fails(repo: Path) -> None:
    (repo / VIEW).unlink()
    assert matrix.check(repo) == [f"{VIEW}: listed but not a source file"]


@pytest.mark.parametrize(
    ("column", "reference", "problem"),
    [
        ("Unit", f"{TESTS}::test_gone", "no such test"),
        ("Unit", f"{TESTS}::test_inside", "no such test"),
        ("Unit", "packages/p/tests/test_gone.py::test_plain", "no such file"),
        ("Unit", f"{WEB}::draws a view", "no such test"),
        ("Unit", "test_plain", "names no test"),
        ("Property", f"{TESTS}::test_plain", "not a Hypothesis property"),
        ("End_to_end", f"{TESTS}::test_plain", "not marked e2e"),
        ("End_to_end", f"{WEB}::draws a (small) view", "not marked e2e"),
    ],
)
def test_a_named_test_must_exist(repo: Path, column: str, reference: str, problem: str) -> None:
    _matrix(repo, **{column: f"`{reference}`"})
    assert matrix.check(repo) == [f"Part, {column.replace('_', ' ')}: {problem}: {reference}"]


def test_a_file_marked_e2e_as_a_whole_counts(repo: Path) -> None:
    text = "import pytest\npytestmark = [pytest.mark.e2e]\n\ndef test_process(): ...\n"
    _write(repo, "packages/p/tests/test_b.py", text)
    _matrix(repo, End_to_end="`packages/p/tests/test_b.py::test_process`")
    assert matrix.check(repo) == []


@pytest.mark.parametrize("cell", ["", "none", "none:", "none: n/a", "not yet"])
def test_an_empty_cell_needs_a_reason(repo: Path, cell: str) -> None:
    _matrix(repo, Integration=cell)
    assert matrix.check(repo) == [
        "Part, Integration: has neither a test nor a reason (`none: ...`)"
    ]


def test_in_progress_needs_the_flag(repo: Path) -> None:
    _matrix(repo, Unit="in progress: being built")
    assert matrix.main([], repo) == 1
    assert matrix.main(["--allow-in-progress"], repo) == 0


@pytest.mark.parametrize(
    ("command", "problem"),
    [
        ("`make gone`", "no such make target: gone"),
        ("make unit", "names no command"),
        (REASON, "names no command"),
    ],
)
def test_a_command_must_be_runnable(repo: Path, command: str, problem: str) -> None:
    _matrix(repo, Command=command)
    assert matrix.check(repo) == [f"Part, Command: {problem}"]


def test_both_tables_name_the_same_components_once(repo: Path) -> None:
    path = repo / matrix.MATRIX
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace(f"| Part | `{MODULE}`", f"| Other | `{MODULE}`"), encoding="utf-8")
    assert matrix.check(repo) == [
        "Other: has modules but no row of tests",
        "Part: no row in the table of modules",
    ]
    path.write_text(f"{text}| Part | `{MODULE}` |\n", encoding="utf-8")
    assert matrix.check(repo) == ["Part: more than one row"]


def test_a_missing_or_broken_matrix_fails(repo: Path) -> None:
    path = repo / matrix.MATRIX
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("| `make unit` |", "| `make unit` | extra |"), encoding="utf-8")
    assert matrix.check(repo) == ["row 'Part' has 8 cells, not 7"]
    path.write_text("# Test matrix\n", encoding="utf-8")
    assert len(matrix.check(repo)) == 1
    path.unlink()
    assert matrix.check(repo) == ["docs/TEST_MATRIX.md is missing"]
