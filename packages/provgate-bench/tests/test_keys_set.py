"""keys-set writes one provider's key from a hidden prompt and shows nothing but "saved".

Every test uses a temporary env file; none reads the real one.
"""

import getpass
import stat
import warnings
from pathlib import Path

import pytest
from provgate_bench import keys_set
from provgate_bench.integration.runners import key_reader
from provgate_bench.keys_set import main
from provgate_bench.providers import ENV_FILE_VAR, load_catalog

KEY = "new-key-" + "0123456789" * 3
WITH_KEY = [p for p in load_catalog().providers if p.needs_key()]


class Typed:
    """A hidden prompt that answers with ``text`` and counts how often it was asked."""

    def __init__(self, text: str = KEY) -> None:
        self.text = text
        self.asked = 0

    def __call__(self, prompt: str) -> str:
        self.asked += 1
        return self.text


@pytest.fixture
def env_file(tmp_path: Path) -> Path:
    return tmp_path / "conf" / "env"


def run(env_file: Path, provider: str = "gemini", typed: Typed | None = None) -> int:
    return main([provider], {ENV_FILE_VAR: str(env_file)}, typed or Typed())


@pytest.mark.parametrize("provider", WITH_KEY, ids=lambda p: p.name)
def test_every_provider_with_a_key_can_be_set_and_read_back(provider, env_file, capfd):
    others = "".join(f"{p.key_env}=other-{p.name}\n" for p in WITH_KEY if p != provider)
    env_file.parent.mkdir()
    env_file.write_text(f"# keys\n{provider.key_env}=old\n{others}")
    env_file.chmod(0o644)
    assert run(env_file, provider.name) == 0
    assert capfd.readouterr() == ("saved\n", "")
    assert env_file.read_text() == f"# keys\n{provider.key_env}={KEY}\n{others}"
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    assert key_reader(provider, {ENV_FILE_VAR: str(env_file)})() == KEY
    assert [p.name for p in env_file.parent.iterdir()] == ["env"]


def test_a_missing_file_is_created_private(env_file):
    assert run(env_file) == 0
    assert env_file.read_text() == f"GEMINI_API_KEY={KEY}\n"
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(env_file.parent.stat().st_mode) == 0o700


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (b"A=1", b"A=1\nGEMINI_API_KEY=%s\n"),
        (b"A=1\r\n\n  B = 2 \r\n", b"A=1\r\n\n  B = 2 \r\nGEMINI_API_KEY=%s\n"),
        (b"export GEMINI_API_KEY='old'\nA=1\n", b"export GEMINI_API_KEY=%s\nA=1\n"),
        (b"GEMINI_API_KEY=old\nA=1\nGEMINI_API_KEY=older\n", b"GEMINI_API_KEY=%s\nA=1\n"),
        (
            b"#GEMINI_API_KEY=\nMY_GEMINI_API_KEY=x\nGEMINI_API_KEY_2=y\n",
            b"#GEMINI_API_KEY=\nMY_GEMINI_API_KEY=x\nGEMINI_API_KEY_2=y\nGEMINI_API_KEY=%s\n",
        ),
    ],
)
def test_other_lines_are_left_alone(env_file, before, after):
    env_file.parent.mkdir()
    env_file.write_bytes(before)
    assert run(env_file) == 0
    assert env_file.read_bytes() == after % KEY.encode()


def test_a_link_to_the_env_file_stays_a_link(env_file, tmp_path):
    env_file.parent.mkdir()
    env_file.write_text("A=1\n")
    link = tmp_path / "link"
    link.symlink_to(env_file)
    assert run(link) == 0
    assert link.is_symlink()
    assert KEY in env_file.read_text()


@pytest.mark.parametrize(
    "typed", ["", "  ", "\n", f"{KEY}\n", f"{KEY}\r", f"{KEY}\nB=1", f"{KEY} x", f"{KEY}'", "k\0y"]
)
def test_bad_input_is_refused_in_one_sentence_and_nothing_is_written(typed, env_file, capfd):
    env_file.parent.mkdir()
    env_file.write_text("GEMINI_API_KEY=old\n")
    assert run(env_file, typed=Typed(typed)) == 1
    out, err = capfd.readouterr()
    assert out == ""
    assert err.count("\n") == 1
    assert err.endswith(".\n")
    assert KEY not in err
    assert env_file.read_text() == "GEMINI_API_KEY=old\n"


@pytest.mark.parametrize("argv", [["nobody"], ["ollama"], [""], [], ["gemini", KEY], [KEY]])
def test_an_unknown_provider_is_refused_before_the_prompt(argv, env_file, capfd):
    typed = Typed()
    assert main(argv, {ENV_FILE_VAR: str(env_file)}, typed) == 1
    assert typed.asked == 0
    assert not env_file.exists()
    assert capfd.readouterr() == (
        "",
        "PROVIDER must be one of: cerebras, gemini, groq, openrouter.\n",
    )


def test_a_prompt_that_would_echo_is_refused(env_file, capfd):
    def echoing(prompt: str) -> str:
        warnings.warn("echo", getpass.GetPassWarning, stacklevel=1)
        return KEY

    def closed(prompt: str) -> str:
        raise EOFError

    for reader in (echoing, closed):
        assert main(["gemini"], {ENV_FILE_VAR: str(env_file)}, reader) == 1
        assert "terminal" in capfd.readouterr().err
    assert not env_file.exists()


def test_an_unreadable_file_is_kept_and_its_content_not_shown(env_file, capfd):
    env_file.parent.mkdir()
    env_file.write_bytes(b"GEMINI_API_KEY=old\xff\n")
    assert run(env_file) == 1
    assert capfd.readouterr() == ("", "The env file could not be read or written.\n")
    assert env_file.read_bytes() == b"GEMINI_API_KEY=old\xff\n"


def test_the_default_file_is_used_when_the_variable_is_unset(tmp_path, monkeypatch):
    monkeypatch.setattr(keys_set, "DEFAULT_ENV_FILE", str(tmp_path / "default"))
    assert main(["groq"], {}, Typed()) == 0
    assert (tmp_path / "default").read_text() == f"GROQ_API_KEY={KEY}\n"
