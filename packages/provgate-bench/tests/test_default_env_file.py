"""The default env file is used by the command-line entry points and by nothing else.

HOME points at a temporary directory with a planted env file, so the real one
is never opened, whatever the code under test does.
"""

from pathlib import Path

import httpx
import pytest
from provgate.clock import ManualClock
from provgate_bench import adaptive, keys_check, keys_set, run
from provgate_bench.integration.runners import key_reader, provider_config
from provgate_bench.model_check import __main__ as model_check
from provgate_bench.providers import (
    DEFAULT_ENV_FILE,
    ENV_FILE_VAR,
    command_line_env,
    load_catalog,
    read_configured_names,
)
from provgate_bench.scheduler import ModelRef

PLANTED = "planted-value-0123456789"
GEMINI = ModelRef("gemini", "gemini-3.5-flash-lite", "cloud")


@pytest.fixture(autouse=True)
def default_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv(ENV_FILE_VAR, raising=False)
    path = tmp_path / ".config" / "provgate" / "env"
    path.parent.mkdir(parents=True)
    path.write_text(f"GEMINI_API_KEY={PLANTED}\n")
    assert Path(DEFAULT_ENV_FILE).expanduser() == path
    return path


@pytest.mark.parametrize("env", [{}, {ENV_FILE_VAR: ""}], ids=["unset", "empty"])
def test_the_library_never_opens_the_default_file(env, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(self: Path, *args: object, **kwargs: object) -> str:
        raise AssertionError(f"opened {self.name}")

    catalog = load_catalog()
    monkeypatch.setattr(Path, "read_text", refuse)
    monkeypatch.setattr(Path, "read_bytes", refuse)
    assert read_configured_names(env) == frozenset()
    assert key_reader(catalog.provider("gemini"), env)() is None
    assert provider_config(catalog, GEMINI, env).api_key() is None


def test_the_command_line_environment_names_the_default_file(monkeypatch) -> None:
    assert command_line_env()[ENV_FILE_VAR] == DEFAULT_ENV_FILE
    monkeypatch.setenv(ENV_FILE_VAR, "")
    assert command_line_env()[ENV_FILE_VAR] == DEFAULT_ENV_FILE
    monkeypatch.setenv(ENV_FILE_VAR, "/elsewhere")
    assert command_line_env()[ENV_FILE_VAR] == "/elsewhere"


def refuse_http(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


def check_keys(tmp_path: Path, env: dict[str, str] | None) -> int:
    http = httpx.Client(transport=httpx.MockTransport(refuse_http))
    argv = ["--ledger", str(tmp_path / "ledger.json")]
    return keys_check.main(argv, env=env, http=http, clock=ManualClock())


def test_keys_check_uses_it_from_the_command_line_only(tmp_path: Path, capsys) -> None:
    assert check_keys(tmp_path, None) == 0
    out = capsys.readouterr().out
    assert f"{ENV_FILE_VAR}: not set, using {DEFAULT_ENV_FILE}" in out
    assert PLANTED not in out
    [line] = [x for x in out.splitlines() if x.startswith("  gemini ")]
    assert "not configured" not in line
    assert check_keys(tmp_path, {}) == 0
    [line] = [x for x in capsys.readouterr().out.splitlines() if x.startswith("  gemini ")]
    assert "not configured" in line


def test_keys_set_and_keys_check_agree(default_file: Path) -> None:
    assert keys_set.main(["groq"], None, lambda prompt: "typed-value") == 0
    assert read_configured_names(command_line_env()) == {"GEMINI_API_KEY", "GROQ_API_KEY"}
    assert default_file.read_text().startswith(f"GEMINI_API_KEY={PLANTED}\n")


def test_the_bench_commands_use_it_when_no_environment_is_given(monkeypatch) -> None:
    seen: list[str | None] = []

    async def record_run(ctx: run.Context, tier: str) -> int:
        seen.append(ctx.env.get(ENV_FILE_VAR))
        return 0

    async def record_check(args: object, env: dict[str, str], clock: object) -> int:
        seen.append(env.get(ENV_FILE_VAR))
        return 0

    def wiring_for(env: dict[str, str], lock: Path) -> run.Wiring:
        seen.append(env.get(ENV_FILE_VAR))
        return run.Wiring()

    monkeypatch.setattr(run, "run_tier", record_run)
    monkeypatch.setattr(model_check, "check", record_check)
    for env in (None, {}):
        assert run.main(["--tier", "smoke"], env=env) == 0
        assert model_check.main(["--model", "gemini:x"], env) == 0
        assert (
            adaptive.main(
                ["--model", "gemini:gemini-3.5-flash-lite"], wiring_for=wiring_for, env=env
            )
            == 0
        )
    assert seen == [DEFAULT_ENV_FILE] * 3 + [None] * 3
