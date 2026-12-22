"""Tests of scripts/secret_scan.py and the pre-commit hook in temporary git repositories.

Every key-shaped value is built at runtime, so this file holds none.
"""

import contextlib
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location("secret_scan", ROOT / "scripts" / "secret_scan.py")
assert _SPEC is not None
assert _SPEC.loader is not None
secret_scan = importlib.util.module_from_spec(_SPEC)
sys.modules["secret_scan"] = secret_scan  # dataclasses look their module up
_SPEC.loader.exec_module(secret_scan)

BODY = "Zz9_-" * 8
FAKES = {
    "google-key": ["AQ" + "." + BODY, "AI" + "za" + BODY],
    "groq-key": ["gs" + "k_" + BODY],
    "openrouter-key": ["sk" + "-or-" + "v1-" + BODY],
    "private-key-header": [
        "-----BEGIN " + kind + "PRIVATE " + "KEY-----"
        for kind in ("", "RSA ", "EC ", "OPENSSH ", "ENCRYPTED ")
    ],
}
CASES = [(shape, value) for shape, values in FAKES.items() for value in values]
IDS = [f"{shape}-{n}" for n, (shape, _) in enumerate(CASES)]
KEY_VALUE = FAKES["google-key"][0]


class Repo:
    """A temporary repository; ``scan`` runs the scanner with it as the current directory."""

    def __init__(self, path: Path, capfd: pytest.CaptureFixture[str]) -> None:
        self.path = path
        self.capfd = capfd
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")

    def run(self, *command: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(command, cwd=self.path, capture_output=True, text=True, check=False)

    def git(self, *args: str) -> str:
        done = self.run("git", *args)
        assert done.returncode == 0, done.stderr
        return done.stdout

    def write(self, name: str, text: str) -> None:
        path = self.path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, message: str = "test: x") -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def scan(self, mode: str) -> tuple[int, str]:
        self.capfd.readouterr()
        with contextlib.chdir(self.path):
            code = secret_scan.main([mode])
        return code, "".join(self.capfd.readouterr())


@pytest.fixture
def repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> Repo:
    for name in [n for n in os.environ if n.startswith("GIT_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    return Repo(tmp_path, capfd)


@pytest.fixture
def hooked(repo: Repo) -> Repo:
    repo.git("config", "core.hooksPath", str(ROOT / ".githooks"))
    return repo


@pytest.mark.parametrize(("shape", "value"), CASES, ids=IDS)
def test_each_shape_is_found_in_every_mode_and_never_printed(repo: Repo, shape, value):
    repo.write("dir/a file.txt", f"one\ntwo\nkey = '{value}'\n")
    repo.git("add", "-A")
    for mode in ("staged", "tree"):
        code, out = repo.scan(mode)
        assert code == 1
        assert f"dir/a file.txt:3: {shape}" in out
        assert value not in out
        assert BODY not in out
    repo.commit()
    code, out = repo.scan("history")
    assert code == 1
    assert f" dir/a file.txt:3: {shape}" in out
    assert value not in out
    assert BODY not in out


def test_near_misses_are_clean(repo: Repo):
    texts = [
        "AQ" + "." + "a" * 29,
        "AI" + "za" + "a" * 29,
        "prefix gs" + "k_ and sk" + "-or- alone",
        "ta" + "sk-or-" + "something-with-a-long-slug-name",
        "-----BEGIN " + "PUBLIC " + "KEY-----",
        "GEMINI_API_KEY=",
    ]
    repo.write("a.txt", "\n".join(texts))
    repo.commit()
    assert repo.scan("tree") == (0, "secret-scan: tree: 1 files scanned, 0 findings\n")
    assert repo.scan("history") == (0, "secret-scan: history: 2 objects scanned, 0 findings\n")


@pytest.mark.parametrize(("shape", "value"), CASES, ids=IDS)
def test_a_key_after_a_json_escape_or_in_utf16_is_found(repo: Repo, shape, value):
    repo.write("a.json", '{"log": "line\\n' + value + '"}')
    (repo.path / "b.txt").write_bytes(f"x\n{value}".encode("utf-16"))
    code, out = repo.scan("tree")
    assert code == 1
    assert f"a.json:1: {shape}" in out
    assert f"b.txt:2: {shape}" in out


def test_staged_reads_the_index_and_not_the_working_file(repo: Repo):
    repo.write("a.txt", KEY_VALUE)
    repo.git("add", "a.txt")
    repo.write("a.txt", "clean")
    assert repo.scan("staged")[0] == 1
    assert repo.scan("tree")[0] == 0
    repo.git("add", "a.txt")
    repo.write("a.txt", KEY_VALUE)
    assert repo.scan("staged")[0] == 0
    assert repo.scan("tree")[0] == 1


def test_staged_covers_changes_and_renames_and_skips_deletions(repo: Repo):
    repo.write("old.txt", "a\nb\nc\nd\n")
    repo.write("gone.txt", KEY_VALUE)
    repo.commit()
    repo.git("mv", "old.txt", "new.txt")
    repo.write("new.txt", f"a\nb\nc\nd\n{KEY_VALUE}\n")
    repo.git("rm", "-q", "-f", "gone.txt")
    repo.git("add", "-A")
    code, out = repo.scan("staged")
    assert code == 1
    assert "new.txt:5: google-key" in out
    assert "gone.txt" not in out


def test_tree_covers_untracked_files_and_leaves_ignored_ones_out(repo: Repo):
    repo.write(".gitignore", "ignored.txt\n")
    repo.write("ignored.txt", KEY_VALUE)
    assert repo.scan("tree")[0] == 0
    repo.write("new.txt", KEY_VALUE)
    code, out = repo.scan("tree")
    assert code == 1
    assert "new.txt:1: google-key" in out
    assert "ignored.txt" not in out


def test_history_covers_deleted_files_other_branches_and_messages(repo: Repo):
    repo.write("keep.txt", "x")
    repo.commit()
    repo.git("checkout", "-q", "-b", "side")
    repo.write("side.txt", KEY_VALUE)
    repo.commit()
    repo.git("rm", "-q", "side.txt")
    repo.git("commit", "-q", "-m", "test: remove " + FAKES["groq-key"][0])
    repo.git("checkout", "-q", "-")
    repo.git("tag", "-a", "v1", "-m", FAKES["openrouter-key"][0])
    assert repo.scan("tree")[0] == 0
    code, out = repo.scan("history")
    assert code == 1
    assert " side.txt:1: google-key" in out
    assert "groq-key" in out
    assert "openrouter-key" in out
    assert "3 findings" in out
    assert BODY not in out


def test_a_key_in_a_path_is_not_printed(repo: Repo):
    repo.write(f"{KEY_VALUE}.txt", KEY_VALUE)
    code, out = repo.scan("tree")
    assert code == 1
    assert "[removed].txt:1: google-key" in out
    assert KEY_VALUE not in out


def test_a_scan_that_cannot_run_does_not_pass(tmp_path: Path, repo: Repo):
    repo.write("a.txt", "x")
    repo.commit()
    repo.git("clone", "-q", "--depth", "1", tmp_path.as_uri(), "shallow")
    shallow = Repo(tmp_path / "shallow", repo.capfd)
    code, out = shallow.scan("history")
    assert code == 2
    assert "shallow" in out
    blob = repo.git("rev-parse", "HEAD:a.txt").strip()
    (repo.path / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
    assert repo.scan("history")[0] == 2


def test_the_hook_refuses_staged_keys_and_accepts_clean_content(hooked: Repo):
    hooked.write("a.txt", KEY_VALUE)
    hooked.git("add", "a.txt")
    hooked.write("a.txt", "clean")
    refused = hooked.run("git", "commit", "-m", "test: x")
    assert refused.returncode != 0
    assert "a.txt:1: google-key" in refused.stderr
    assert KEY_VALUE not in refused.stdout + refused.stderr
    assert hooked.run("git", "rev-parse", "--verify", "HEAD").returncode != 0
    hooked.git("add", "a.txt")
    hooked.write("a.txt", KEY_VALUE)
    hooked.git("commit", "-q", "-m", "test: x")
    assert hooked.git("show", "HEAD:a.txt") == "clean"
    assert hooked.run("git", "commit", "-am", "test: y").returncode != 0
