"""Provider catalogue, free-tier limits, prices, quota days and configured key names.

Responsibility: load ``configs/providers.toml`` and ``configs/quotas.toml`` into
typed values, compute the quota day of an instant under a provider's reset
rule, and learn which key NAMES have a non-empty value in the env file. It must
not return, log or keep any key value, and it must not perform network I/O.
"""

from __future__ import annotations

import math
import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from provgate.canonical import JsonObject
from provgate_agent.llm.routes import SchemaSubset, wire_for
from provgate_agent.llm.wires import Effort, ModelSettings, Wire, WireName
from pydantic import BaseModel, ConfigDict, ValidationError

ROOT = Path(__file__).resolve().parents[4]
CONFIGS = ROOT / "configs"
PROVIDERS_TOML = CONFIGS / "providers.toml"
QUOTAS_TOML = CONFIGS / "quotas.toml"
ENV_FILE_VAR = "PROVGATE_ENV_FILE"
DEFAULT_ENV_FILE = "~/.config/provgate/env"
"""Used by the command-line entry points when the variable is unset (``command_line_env``)."""
OLLAMA_URL_VAR = "OLLAMA_BASE_URL"
ANY_MODEL = "*"

ModelKind = Literal["scripted", "cloud", "local"]


class ConfigError(ValueError):
    """A configuration file is missing, malformed or inconsistent."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


Role = Literal["planner", "parser", "agent"]


class ModelConfig(_Frozen):
    """Fixed settings of one model, used by every row of its column (ADR 0066, 0067).

    ``think``: thinking on or off per role; a role not named gets the model's
    default. ``num_ctx``: the context window the local model is loaded with.
    """

    think: dict[Role, bool] = {}
    num_ctx: int | None = None
    note: str = ""

    def settings(self) -> ModelSettings:
        return ModelSettings(think=dict(self.think), context_tokens=self.num_ctx)


class Provider(_Frozen):
    name: str = ""
    kind: Literal["cloud", "local"]
    base_url: str
    key_env: str
    reset: str
    models: tuple[str, ...]
    use: Literal["dev", "smoke", "none"]
    api: WireName = "openai"
    effort_off: Effort = "none"
    """What thinking off is called on the OpenAI format."""
    schema_subset: SchemaSubset = "full"
    """The JSON Schema keywords the provider takes on the OpenAI format."""
    seed: bool = True
    """Whether the provider takes a seed on the OpenAI format."""
    describe_uncallable: bool = False
    """Whether tools under ``tool_choice: "none"`` go as text on the OpenAI format."""
    model_settings: dict[str, ModelConfig] = {}
    project: str = ""
    """The provider project the key belongs to; the ledger counts per provider and project."""
    note: str = ""

    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.reset)

    def needs_key(self) -> bool:
        return bool(self.key_env)

    def settings(self, model: str) -> ModelSettings:
        config = self.model_settings.get(model)
        settings = config.settings() if config else ModelSettings()
        return replace(settings, route=self.api) if self.api == "gemini-native" else settings

    def settings_json(self, model: str) -> JsonObject:
        """``model_settings`` for a lane's configuration; empty when the model has none. It
        names the effort that thinking off stands for: some models can only think less."""
        settings = self.settings(model)
        if settings == ModelSettings() and self.seed and not self.describe_uncallable:
            return {}
        described = settings.to_json()
        if self.api == "openai" and False in settings.think.values():
            described["thinking_off"] = self.effort_off
        if self.api == "openai" and not self.seed:
            described["seed"] = "not sent"
        if self.api == "openai" and self.describe_uncallable:
            described["uncallable_tools"] = "as text"
        return {"model_settings": described}

    def wire(self) -> Wire:
        return wire_for(
            self.api,
            self.effort_off,
            self.schema_subset,
            seed=self.seed,
            describe_uncallable=self.describe_uncallable,
        )


class Limits(_Frozen):
    """Published limits; None means no published limit (not enforced)."""

    rpm: int | None = None
    rpd: int | None = None
    tpm: int | None = None
    tpd: int | None = None

    def scaled(self, margin: float) -> Limits:
        """The limits the ledger enforces: ``floor(limit * margin)``."""
        return Limits(
            rpm=_scale(self.rpm, margin),
            rpd=_scale(self.rpd, margin),
            tpm=_scale(self.tpm, margin),
            tpd=_scale(self.tpd, margin),
        )


def _scale(value: int | None, margin: float) -> int | None:
    return None if value is None else math.floor(value * margin)


class Price(_Frozen):
    provider: str
    model: str
    input_per_mtok: float
    output_per_mtok: float
    source: str
    retrieved: str
    note: str = ""


class _ProvidersFile(_Frozen):
    providers: dict[str, Provider]
    prices: tuple[Price, ...] = ()


class _QuotasFile(_Frozen):
    margin: float
    limits: dict[str, dict[str, Limits]]


@dataclass(frozen=True, slots=True)
class Catalog:
    """Providers, their limits and the paid prices, as configured."""

    providers: tuple[Provider, ...]
    limits: Mapping[str, Mapping[str, Limits]]
    margin: float
    prices: tuple[Price, ...]

    def provider(self, name: str) -> Provider:
        for provider in self.providers:
            if provider.name == name:
                return provider
        raise ConfigError(f"unknown provider {name!r}")

    def has_provider(self, name: str) -> bool:
        return any(p.name == name for p in self.providers)

    def published_limits(self, provider: str, model: str) -> Limits:
        per_model = self.limits.get(provider, {})
        return per_model.get(model) or per_model.get(ANY_MODEL) or Limits()

    def enforced_limits(self, provider: str, model: str) -> Limits:
        return self.published_limits(provider, model).scaled(self.margin)

    def project(self, provider: str) -> str:
        """The configured project name; empty when none is set or the provider is unknown."""
        return self.provider(provider).project if self.has_provider(provider) else ""

    def zone(self, provider: str) -> ZoneInfo:
        if self.has_provider(provider):
            return self.provider(provider).zone()
        return ZoneInfo("UTC")


def load_catalog(providers_path: Path = PROVIDERS_TOML, quotas_path: Path = QUOTAS_TOML) -> Catalog:
    """Parse both files. Raises ConfigError on any problem."""
    try:
        providers = _ProvidersFile.model_validate(_read_toml(providers_path))
        quotas = _QuotasFile.model_validate(_read_toml(quotas_path))
    except ValidationError as exc:
        raise ConfigError(f"invalid benchmark configuration: {exc.error_count()} errors") from exc
    if not 0 < quotas.margin <= 1:
        raise ConfigError("quota margin must be in (0, 1]")
    named = tuple(p.model_copy(update={"name": n}) for n, p in sorted(providers.providers.items()))
    for provider in named:
        provider.zone()
    return Catalog(named, quotas.limits, quotas.margin, providers.prices)


def _read_toml(path: Path) -> dict[str, object]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot read {path.name}") from exc


# ---- quota days ------------------------------------------------------------------


def quota_day(ts: float, zone: ZoneInfo) -> str:
    """ISO date of the quota day that contains ``ts`` (midnight in ``zone`` starts a day)."""
    return datetime.fromtimestamp(ts, tz=zone).date().isoformat()


def next_reset(ts: float, zone: ZoneInfo) -> float:
    """Epoch seconds of the next midnight in ``zone`` after ``ts``."""
    local = datetime.fromtimestamp(ts, tz=zone)
    tomorrow = (local + timedelta(days=1)).date()
    midnight = datetime(tomorrow.year, tomorrow.month, tomorrow.day, tzinfo=zone)
    return midnight.timestamp()


def format_instant(ts: float, zone: ZoneInfo) -> str:
    local = datetime.fromtimestamp(ts, tz=zone)
    return f"{local:%Y-%m-%d %H:%M} {zone.key}"


def utc_date(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).date().isoformat()


# ---- configured key names --------------------------------------------------------


ASSIGNMENT = re.compile(
    r"(?P<prefix>\ufeff?\s*(?:export\s+)?)(?P<name>[^\s=#][^\s=]*)\s*=(?P<value>.*)", re.S
)
"""One dotenv line. A byte order mark may precede the line at the top of the file."""


def command_line_env() -> dict[str, str]:
    """The process environment, naming the default env file when none is set.

    For ``main`` functions only: every other function takes the environment it is
    given, so code run with an empty one never opens the default file."""
    env = dict(os.environ)
    env[ENV_FILE_VAR] = env.get(ENV_FILE_VAR) or DEFAULT_ENV_FILE
    return env


def assigned_value(raw: str) -> str:
    """The value of an assignment without surrounding space and quotes."""
    return raw.strip().strip("\"'")


def configured_key_names(env_text: str) -> frozenset[str]:
    """Names assigned a non-empty value in dotenv-style text. Values are dropped at once."""
    names: set[str] = set()
    for line in env_text.splitlines():
        found = ASSIGNMENT.match(line)
        if found and assigned_value(found["value"]):
            names.add(found["name"])
    return frozenset(names)


def read_configured_names(env: Mapping[str, str]) -> frozenset[str]:
    """Configured key names from the file named by PROVGATE_ENV_FILE; empty when unset or absent."""
    location = env.get(ENV_FILE_VAR, "")
    if not location:
        return frozenset()
    try:
        text = Path(location).expanduser().read_text(encoding="utf-8")
    except OSError:
        return frozenset()
    return configured_key_names(text)


def ollama_base_url(catalog: Catalog, env: Mapping[str, str]) -> str:
    configured = catalog.provider("ollama").base_url if catalog.has_provider("ollama") else ""
    return (env.get(OLLAMA_URL_VAR) or configured or "http://127.0.0.1:11434").rstrip("/")
