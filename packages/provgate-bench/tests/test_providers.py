"""Provider catalogue, quota days and key-name discovery."""

from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from provgate_agent.llm.wires import ModelSettings
from provgate_agent.ports import LLMRequest
from provgate_bench.providers import (
    ConfigError,
    Limits,
    configured_key_names,
    format_instant,
    load_catalog,
    next_reset,
    ollama_base_url,
    quota_day,
    read_configured_names,
)

LA = ZoneInfo("America/Los_Angeles")


def _ts(text: str) -> float:
    return datetime.fromisoformat(text).astimezone(UTC).timestamp()


def test_committed_catalog_loads_with_the_published_limits() -> None:
    catalog = load_catalog()
    assert [p.name for p in catalog.providers] == sorted(p.name for p in catalog.providers)
    assert catalog.provider("gemini").reset == "America/Los_Angeles"
    assert catalog.provider("cerebras").use == "none"
    groq = catalog.published_limits("groq", "openai/gpt-oss-120b")
    assert groq == Limits(rpm=30, rpd=1000, tpm=8000, tpd=200000)
    assert catalog.enforced_limits("gemini", "gemini-3.5-flash-lite").rpd == 450
    assert catalog.published_limits("gemini", "gemini-3.8-flash").rpd == 20
    assert catalog.published_limits("openrouter", "x:free") == Limits(rpm=20, rpd=50)
    assert catalog.published_limits("ollama", "qwen3:8b") == Limits()
    assert catalog.enforced_limits("openrouter", "x").rpd == 47
    assert all(price.source.startswith("https://") for price in catalog.prices)


def test_unknown_provider_is_a_config_error_and_defaults_to_utc() -> None:
    catalog = load_catalog()
    with pytest.raises(ConfigError):
        catalog.provider("nobody")
    assert catalog.zone("scripted").key == "UTC"


@pytest.mark.parametrize(
    ("providers", "quotas"),
    [
        ("[providers.x]\nkind = 'cloud'\n", "margin = 0.9\n[limits]\n"),
        ("not toml [", "margin = 0.9\n[limits]\n"),
        ("[providers]\n", "margin = 1.5\n[limits]\n"),
    ],
)
def test_bad_configuration_is_rejected(tmp_path: Path, providers: str, quotas: str) -> None:
    (tmp_path / "p.toml").write_text(providers)
    (tmp_path / "q.toml").write_text(quotas)
    with pytest.raises(ConfigError):
        load_catalog(tmp_path / "p.toml", tmp_path / "q.toml")


def test_missing_file_is_a_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_catalog(tmp_path / "absent.toml", tmp_path / "absent.toml")


def test_gemini_quota_day_turns_at_pacific_midnight() -> None:
    before = _ts("2026-12-04T23:59:00-08:00")
    after = _ts("2026-12-05T00:01:00-08:00")
    assert quota_day(before, LA) == "2026-12-04"
    assert quota_day(after, LA) == "2026-12-05"
    assert quota_day(before, ZoneInfo("UTC")) == "2026-12-05"
    assert next_reset(before, LA) == _ts("2026-12-05T00:00:00-08:00")
    assert format_instant(after, LA) == "2026-12-05 00:01 America/Los_Angeles"


def test_next_reset_across_a_daylight_saving_change() -> None:
    ts = _ts("2026-03-08T01:30:00-08:00")
    assert next_reset(ts, LA) == _ts("2026-03-09T00:00:00-07:00")


def test_configured_names_only_counts_non_empty_values() -> None:
    text = "\n".join(
        [
            "# comment",
            "GEMINI_API_KEY=",
            'GROQ_API_KEY=""',
            "export OPENROUTER_API_KEY=sk-not-a-real-value",
            "no equals sign",
            "",
        ]
    )
    assert configured_key_names(text) == frozenset({"OPENROUTER_API_KEY"})


def test_read_configured_names_from_env_file(tmp_path: Path) -> None:
    env_file = tmp_path / "env"
    env_file.write_text("GEMINI_API_KEY=abc\n")
    assert read_configured_names({"PROVGATE_ENV_FILE": str(env_file)}) == {"GEMINI_API_KEY"}
    assert read_configured_names({}) == frozenset()
    assert read_configured_names({"PROVGATE_ENV_FILE": str(tmp_path / "none")}) == frozenset()


def test_ollama_url_prefers_the_environment() -> None:
    catalog = load_catalog()
    assert ollama_base_url(catalog, {}) == "http://127.0.0.1:11434"
    assert ollama_base_url(catalog, {"OLLAMA_BASE_URL": "http://host:1/"}) == "http://host:1"


def test_gemini_gets_no_seed_on_the_openai_format_and_its_rows_say_so() -> None:
    request = LLMRequest(model="m", messages=(), purpose="planner", seed=7)
    gemini = load_catalog().provider("gemini")
    assert "seed" not in gemini.wire().body(request, ModelSettings())
    described = gemini.settings_json("gemini-3.5-flash-lite")["model_settings"]
    assert isinstance(described, dict)
    assert described["seed"] == "not sent"
    other = gemini.model_copy(update={"seed": True, "describe_uncallable": False})
    assert other.wire().body(request, ModelSettings())["seed"] == 7
    assert other.settings_json("no-settings") == {}


def test_the_committed_gemini_provider_asks_for_minimal_thinking_and_can_change_route() -> None:
    gemini = load_catalog().provider("gemini")
    assert gemini.effort_off == "minimal", "Gemini 3 refuses reasoning_effort none"
    assert gemini.settings("m").route is None
    native = gemini.model_copy(update={"api": "gemini-native"})
    assert native.wire().name == native.settings("m").route == "gemini-native"
