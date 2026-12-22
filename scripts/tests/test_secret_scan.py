"""Tests of scripts/secret_scan.py and the pre-commit hook in temporary git repositories.

Every key-shaped value is built at runtime, so this file holds none.
"""

import contextlib
import importlib.util
import os
import shutil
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
        "-----BEGIN " + kind + "PRIVATE " + "KEY" + end
        for kind, end in (
            ("", "-----"),
            ("RSA ", "-----"),
            ("EC ", "-----"),
            ("OPENSSH ", "-----"),
            ("ENCRYPTED ", "-----"),
            ("PGP ", " BLOCK-----"),
        )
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

    def scan(self, mode: str, directory: str = ".") -> tuple[int, str]:
        self.capfd.readouterr()
        with contextlib.chdir(self.path / directory):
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
        "ri" + "sk-or-" + "reward-in-2024-markets",
        "ri" + "sk-or-" + "Reward-In-The-Markets-Of-Today",
        "ri" + "sk-or-" + "v1-" + "a" * 19,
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


def test_the_kept_provider_answers_are_scanned_though_ignored(repo: Repo):
    repo.write(".gitignore", "bench/state/*\n")
    repo.commit()
    assert repo.scan("tree")[0] == 0, "no such directory yet"
    repo.write("bench/state/provider-answers/p__m/1.json", KEY_VALUE)
    repo.write("bench/state/other.json", KEY_VALUE)
    for directory in (".", "bench"):
        code, out = repo.scan("tree", directory)
        assert code == 1
        assert "bench/state/provider-answers/p__m/1.json:1: google-key" in out
        assert "other.json" not in out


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


OPENROUTER = FAKES["openrouter-key"][0]
PREFIXES = {
    "JSON escape": "\\u003d",
    "percent escape": "%3d",
    "literal hex escape": "\\x3d",
    "NUL": "--token\0",
    "colour code": "\x1b[32m",
    "letter": "x",
}


@pytest.mark.parametrize("prefix", PREFIXES.values(), ids=PREFIXES)
@pytest.mark.parametrize(("shape", "value"), CASES, ids=IDS)
def test_a_key_is_found_whatever_comes_before_it(shape, value, prefix):
    found = secret_scan.scan_bytes("f", f"a\n{prefix}{value}\0next".encode())
    assert [(f.line, f.shape) for f in found] == [(2, shape)]


@pytest.mark.parametrize("prefix", PREFIXES.values(), ids=PREFIXES)
def test_the_hook_refuses_an_openrouter_key_after_any_prefix(hooked: Repo, prefix):
    (hooked.path / "a.bin").write_bytes(f"{prefix}{OPENROUTER}\0".encode())
    hooked.git("add", "a.bin")
    assert hooked.run("git", "commit", "-m", "test: x").returncode != 0


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"])
@pytest.mark.parametrize(("shape", "value"), CASES, ids=IDS)
def test_wide_encodings_are_read(shape, value, encoding):
    found = secret_scan.scan_bytes("f", f"a\n\u4e2d{value}\u4e2d".encode(encoding))
    assert [(f.line, f.shape) for f in found] == [(2, shape)]


@pytest.mark.parametrize(
    ("start", "length"),
    [("AQ" + ".", 30), ("AI" + "za", 30), ("gs" + "k_", 20), ("sk" + "-or-", 20)],
)
@pytest.mark.parametrize("encoding", ["ascii", "utf-16-le"])
def test_the_shortest_key_of_each_shape(start, length, encoding):
    for size, expected in ((length - 1, 0), (length, 1)):
        data = f"{start}{'a' * size}".encode(encoding)
        assert len(secret_scan.scan_bytes("f", data)) == expected


def test_a_pure_rename_with_a_small_change_is_scanned(hooked: Repo):
    hooked.write("old.txt", "line\n" * 200)
    hooked.write("z.txt", "z")
    hooked.commit()
    hooked.git("mv", "old.txt", "new.txt")
    with (hooked.path / "new.txt").open("a") as handle:
        handle.write(KEY_VALUE)
    hooked.write("z.txt", "zz")
    hooked.git("add", "-A")
    assert "R" in hooked.git("diff", "--cached", "--name-status")
    code, out = hooked.scan("staged")
    assert code == 1
    assert "new.txt:201: google-key" in out


def test_a_link_target_is_scanned(repo: Repo):
    (repo.path / "link").symlink_to(KEY_VALUE)
    code, out = repo.scan("tree")
    assert code == 1
    assert "link:1: google-key" in out
    assert KEY_VALUE not in out
    repo.git("add", "-A")
    assert repo.scan("staged")[0] == 1


def test_history_covers_refs_that_are_not_branches_or_tags(repo: Repo):
    repo.write("a.txt", "x")
    repo.commit()
    repo.write("b.txt", KEY_VALUE)
    repo.commit()
    repo.git("update-ref", "refs/custom/kept", "HEAD")
    repo.git("reset", "-q", "--hard", "HEAD~1")
    code, out = repo.scan("history")
    assert code == 1
    assert " b.txt:1: google-key" in out


def test_history_covers_every_stash(repo: Repo):
    repo.write("a.txt", "x")
    repo.commit()
    repo.write("a.txt", KEY_VALUE)
    repo.git("stash", "-q")
    repo.write("untracked.txt", FAKES["groq-key"][0])
    repo.git("stash", "push", "-q", "-u")
    repo.write("a.txt", "newest")
    repo.git("stash", "-q")
    code, out = repo.scan("history")
    assert code == 1
    assert " a.txt:1: google-key" in out
    assert " untracked.txt:1: groq-key" in out


@pytest.mark.parametrize("name", [f"{KEY_VALUE}.txt", f"{KEY_VALUE}/a.txt"], ids=["file", "dir"])
def test_a_key_in_a_name_is_reported_in_every_mode_and_not_printed(hooked: Repo, name):
    hooked.write("plain.txt", "same content")
    hooked.git("add", "-A")
    hooked.git("commit", "-q", "-m", "test: x")
    hooked.write(name, "same content")
    shown = name.replace(KEY_VALUE, "[removed]")
    hooked.git("add", "-A")
    for mode in ("staged", "tree"):
        code, out = hooked.scan(mode)
        assert code == 1
        assert f"{shown}: name: google-key" in out
        assert BODY not in out
    refused = hooked.run("git", "commit", "-m", "test: x")
    assert refused.returncode != 0
    assert BODY not in refused.stdout + refused.stderr
    hooked.git("commit", "-q", "--no-verify", "-m", "test: x")
    hooked.write("plain.txt", "changed, so the root tree is written again")
    hooked.git("add", "plain.txt")
    hooked.git("commit", "-q", "--no-verify", "-m", "test: x")
    code, out = hooked.scan("history")
    assert code == 1
    assert out.count(": name: google-key") == 1
    assert f"tree {shown.split('/')[0]}: name: google-key" in out
    assert BODY not in out


@pytest.mark.parametrize("before", ["test: x\n\nkey ", "test: ", "test: x\n\n# "])
def test_a_key_in_a_commit_message_is_refused_and_not_printed(hooked: Repo, before):
    hooked.write("a.txt", "clean")
    hooked.git("add", "a.txt")
    for shape, (value, *_) in FAKES.items():
        refused = hooked.run("git", "commit", "-m", before + value)
        assert refused.returncode != 0
        assert shape in refused.stderr
        assert value not in refused.stdout + refused.stderr
        assert BODY not in refused.stdout + refused.stderr


def test_the_diff_that_commit_verbose_adds_is_not_part_of_the_message(hooked: Repo):
    """Removing a key must be possible with ``git commit -v``."""
    hooked.write("a.txt", KEY_VALUE)
    hooked.git("add", "a.txt")
    hooked.git("commit", "-q", "--no-verify", "-m", "test: x")
    hooked.write("a.txt", "clean")
    hooked.git("config", "core.editor", "sed -i '1s/^/test: remove it/'")
    done = hooked.run("git", "commit", "-a", "-v")
    assert done.returncode == 0, done.stderr


def test_an_openrouter_key_after_a_letter_needs_twenty_characters():
    assert len(secret_scan.scan_bytes("f", f"x{'sk' + '-or-v1-'}{'a' * 20}".encode())) == 1


def test_staged_covers_the_whole_repository_from_a_subdirectory(repo: Repo):
    repo.write("a.txt", KEY_VALUE)
    repo.write("sub/b.txt", "clean")
    repo.git("add", "-A")
    repo.git("config", "diff.relative", "true")
    code, out = repo.scan("staged", "sub")
    assert code == 1
    assert "a.txt:1: google-key" in out


@pytest.mark.parametrize("mode", ["staged", "history"])
def test_a_failing_cat_file_fails_the_scan(repo: Repo, tmp_path_factory, monkeypatch, mode):
    """git answers every request and then exits with an error."""
    repo.write("a.txt", "x")
    repo.commit()
    repo.write("a.txt", "y")
    repo.git("add", "-A")
    assert repo.scan(mode)[0] == 0
    directory = tmp_path_factory.mktemp("bin")
    wrapper = directory / "git"
    wrapper.write_text(
        f'#!/bin/sh\n"{shutil.which("git")}" "$@" || exit\n[ "$1" != cat-file ] || exit 3\n'
    )
    wrapper.chmod(0o755)
    monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{os.environ['PATH']}")
    code, out = repo.scan(mode)
    assert code == 2
    assert "status 3" in out


MARKER = (
    "# ------------------------ >8 ------------------------\n"
    "# Do not modify or remove the line above.\n"
    "# Everything below it will be ignored.\n"
)
TRAILER = "Co-authored" + "-by: someone <a@b.invalid>"
HIDDEN = {
    "trailer": TRAILER,
    "key": KEY_VALUE,
    "trailer after a diff line": f"diff --git a/x b/x\n{TRAILER}",
    "key after a diff line": f"diff --git a/x b/x\n{KEY_VALUE}",
}


@pytest.mark.parametrize("hidden", HIDDEN.values(), ids=HIDDEN)
def test_a_faked_verbose_marker_hides_nothing(hooked: Repo, hidden):
    hooked.write("a.txt", "clean")
    hooked.git("add", "a.txt")
    text = f"test: x\n\n{MARKER}{hidden}\n"
    (hooked.path / ".git" / "text").write_text(text)
    from_file = ("-F", ".git/text")
    hooked.git("config", "core.editor", "true")
    for args in (("-m", text), from_file, ("-v", "-m", text), ("-e", "-m", text)):
        refused = hooked.run("git", "commit", *args)
        assert refused.returncode != 0, args
        assert BODY not in refused.stdout + refused.stderr
    hooked.git("commit", "-q", "--no-verify", *from_file)
    assert hooked.run("git", "commit", "--amend", "--no-edit").returncode != 0


def test_a_faked_marker_is_found_in_a_merge(hooked: Repo):
    hooked.write("a.txt", "a")
    hooked.commit()
    hooked.git("checkout", "-q", "-b", "side")
    hooked.write("b.txt", "b")
    hooked.commit()
    hooked.git("checkout", "-q", "-")
    text = f"test: x\n\n{MARKER}diff --git a/x b/x\n+{KEY_VALUE}\n"
    assert hooked.run("git", "merge", "--no-ff", "-m", text, "side").returncode != 0


def test_a_real_verbose_diff_may_hold_what_the_message_may_not(hooked: Repo):
    """Also with another comment character and when the commit is amended."""
    hooked.write("a.txt", f"{KEY_VALUE}\n{TRAILER}\n\nend\n")
    hooked.git("add", "a.txt")
    hooked.git("commit", "-q", "--no-verify", "-m", "test: x")
    hooked.write("a.txt", "end\n")
    hooked.git("config", "core.editor", "sed -i '1s/^$/test: remove it/'")
    for args in (("-a", "-v"), ("--amend", "-v")):
        done = hooked.run("git", "commit", *args)
        assert done.returncode == 0, done.stderr
