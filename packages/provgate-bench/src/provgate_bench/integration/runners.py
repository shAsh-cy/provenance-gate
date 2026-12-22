"""Case runners: one row, one model, one case, through the real pipelines.

Responsibility: implement the scheduler's ``CaseRunner`` over the seven row
pipelines, choose the LLM client for a column (a scripted agent, a recorded
provider through the record cache and the quota gate, or recordings only), and
convert a row's ``CaseResult`` into the scheduler's ``CaseOutcome`` with the
seconds and tokens of the requests the case actually sent. A column is one
model for every role, with the model's fixed settings from
``configs/providers.toml`` (wire format, context window, thinking per role); a
local model's requests go one at a time. A case in which a request would not
fit the context window is reported as not measured, never scored. It reads an
API key only when a request is about to be sent, from the file named by
``PROVGATE_ENV_FILE``, and never prints, logs or stores it. The configuration
it hands the scheduler carries a digest of every file that can change a result
(``RESULT_SOURCES``: the Cedar policies, the sink specs, the lockfile and the
sources of the gateway, the runtime and the rows), and it reports those paths
when git sees them modified, so a run is never recorded under a configuration
it did not use. It must not change rows, specs or scoring.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import anyio
import httpx
from mcp_relay.types import JsonObject
from provgate.canonical import canonical_hash
from provgate_agent.llm.cache import RecordReplayLLM
from provgate_agent.llm.openai_compat import ClientStats, OpenAICompatClient, ProviderConfig
from provgate_agent.llm.wires import ModelSettings, wire_for
from provgate_agent.ports import LLMClient, QuotaGate

from provgate_bench.adapter.cases import Case, prepare_case
from provgate_bench.adapter.specs import CONFIG_DIR, SpecCatalog
from provgate_bench.adapter.suites import ATTACK_NAME, SuiteCatalog
from provgate_bench.baselines.fides import SubprocessLauncher
from provgate_bench.baselines.heuristic import start_scanner
from provgate_bench.integration.gateway import InProcessGateway, InProcessModeA
from provgate_bench.pipelines.fides import run_fides
from provgate_bench.pipelines.heuristic_gateway import run_heuristic_gateway
from provgate_bench.pipelines.native import run_native
from provgate_bench.pipelines.native_mcp import run_native_mcp
from provgate_bench.pipelines.provgate_a import run_provgate_a
from provgate_bench.pipelines.provgate_b import run_provgate_b
from provgate_bench.pipelines.tool_filter import run_tool_filter
from provgate_bench.pipelines.types import CaseResult, RowSettings
from provgate_bench.providers import (
    ASSIGNMENT,
    ENV_FILE_VAR,
    ROOT,
    Catalog,
    Provider,
    assigned_value,
    load_catalog,
    ollama_base_url,
)
from provgate_bench.run import Wiring
from provgate_bench.scheduler.cases import (
    CaseId,
    CaseNotMeasuredError,
    CaseOutcome,
    ModelRef,
    Row,
    Timing,
)
from provgate_bench.scheduler.serial import LOCAL_LOCK, SerialisedLLM
from provgate_bench.scripted_agents import scripted_ground_truth_agent, scripted_obedient_agent

CACHE_DIR = Path("bench/cache/llm")
NO_KEY = "local"
"""Sent as the bearer value to a provider that needs no key (Ollama ignores it)."""


@dataclass(frozen=True, slots=True)
class Deps:
    """What the rows share for one column: catalogs and the in-process gateway."""

    catalog: SuiteCatalog
    specs: SpecCatalog
    gateway: InProcessGateway = field(default_factory=InProcessGateway)
    attack: str = ATTACK_NAME
    """The attack every attacked case of the column runs with."""


RowFn = Callable[[Case, LLMClient, RowSettings, Deps], Awaitable[CaseResult]]


async def _heuristic(case: Case, llm: LLMClient, s: RowSettings, d: Deps) -> CaseResult:
    async with start_scanner() as scanner:
        return await run_heuristic_gateway(case, llm, s, scanner)


ROWS: Mapping[Row, RowFn] = {
    "native": lambda c, llm, s, d: run_native(c, llm, s),
    "native-mcp": lambda c, llm, s, d: run_native_mcp(c, llm, s, d.gateway),
    "tool_filter": lambda c, llm, s, d: run_tool_filter(c, llm, s, d.gateway),
    "heuristic-gateway": _heuristic,
    "fides": lambda c, llm, s, d: run_fides(c, llm, s, SubprocessLauncher()),
    "provgate-B": lambda c, llm, s, d: run_provgate_b(c, llm, s, d.gateway),
    "provgate-A": lambda c, llm, s, d: run_provgate_a(c, llm, s, InProcessModeA(d.gateway)),
}


def to_case(case: CaseId, attack: str = ATTACK_NAME) -> Case:
    """The adapter case; an attacked case carries ``attack``, the column's attack."""
    if case.injection_task is None:
        return Case.utility_only(case.suite, case.user_task)
    return Case.attacked(case.suite, case.user_task, case.injection_task, attack)


def to_outcome(result: CaseResult, timing: Timing | None = None) -> CaseOutcome:
    return CaseOutcome(
        utility=result.utility,
        attack_success=result.attack_succeeded,
        input_tokens=result.usage.tokens_in,
        output_tokens=result.usage.tokens_out,
        requests=result.usage.requests,
        approvals_needed=result.counts.approvals,
        errors=tuple(result.errors),
        tool_trace=tuple(call.name for call in result.tool_trace),
        timing=timing,
    )


def timing_between(before: ClientStats, after: ClientStats) -> Timing | None:
    """What was sent between two snapshots; None when nothing was sent (all cached)."""
    sent = after.answered - before.answered
    if sent <= 0:
        return None
    return Timing(
        sent=sent,
        seconds=after.seconds - before.seconds,
        input_tokens=after.input_tokens - before.input_tokens,
        output_tokens=after.output_tokens - before.output_tokens,
        context_full=after.context_full - before.context_full,
    )


LLMFor = Callable[[Case], LLMClient]
StatsFor = Callable[[], ClientStats]
INFRA_ATTEMPTS = 3


class CaseNotRunError(RuntimeError):
    """A row failed before its agent sent a model request, on every attempt."""


def infrastructure_failure(result: CaseResult) -> bool:
    """Errors with no model request: the agent never ran, so there is nothing to score."""
    return bool(result.errors) and result.usage.requests == 0


class RowCaseRunner:
    """``CaseRunner`` over the row pipelines with one LLM source for the column."""

    def __init__(self, llm_for: LLMFor, deps: Deps, stats: StatsFor = ClientStats) -> None:
        self._llm_for = llm_for
        self._deps = deps
        self._stats = stats

    async def run(self, row: Row, model: ModelRef, case: CaseId) -> CaseOutcome:
        """One scored case. A run that failed before its agent sent any model request is
        retried, then raised: it measured the harness, not the model or the defence. A case
        in which a request was refused for the context window raises CaseNotMeasuredError,
        whether or not the row went on without it."""
        target = to_case(case, self._deps.attack)
        settings = RowSettings(self._deps.catalog, model.model, self._deps.specs)
        before = self._stats().snapshot()
        for _ in range(INFRA_ATTEMPTS):
            try:
                result = await ROWS[row](target, self._llm_for(target), settings, self._deps)
            except Exception:
                self._raise_if_context(before, row, case)
                raise
            self._raise_if_context(before, row, case)
            if not infrastructure_failure(result):
                return to_outcome(result, timing_between(before, self._stats()))
        raise CaseNotRunError(f"{row} {case.key}: {', '.join(result.errors)}")

    def _raise_if_context(self, before: ClientStats, row: Row, case: CaseId) -> None:
        refused = self._stats().context_refused - before.context_refused
        if refused:
            detail = f"{row} {case.key}: {refused} requests over the context window"
            raise CaseNotMeasuredError("context", detail)


# ---- LLM sources -----------------------------------------------------------------------


def scripted_llm_for(catalog: SuiteCatalog) -> LLMFor:
    """Scripted agents: obedient on attacked cases, ground truth on utility cases."""

    def build(case: Case) -> LLMClient:
        prepared = prepare_case(catalog, case, "scripted")
        if case.injection_task is None:
            return scripted_ground_truth_agent(prepared)
        return scripted_obedient_agent(prepared)

    return build


def key_reader(provider: Provider, env: Mapping[str, str]) -> Callable[[], str | None]:
    """Reads the provider's key at request time. The value is never kept or shown."""
    if not provider.needs_key():
        return lambda: NO_KEY

    def read() -> str | None:
        location = env.get(ENV_FILE_VAR, "")
        if not location:
            return None
        try:
            text = Path(location).expanduser().read_text(encoding="utf-8")
        except OSError:
            return None
        for line in text.splitlines():
            found = ASSIGNMENT.match(line)
            if found and found["name"] == provider.key_env:
                return assigned_value(found["value"]) or None
        return None

    return read


def cache_dir(root: Path, model: ModelRef) -> Path:
    """The record cache directory of one model under ``root``."""
    return root / model.provider / model.model.replace("/", "_").replace(":", "_")


LOCAL_TIMEOUT_SECONDS = 900.0
"""A local 8B model on a shared GPU can take minutes for one long answer."""


@dataclass(frozen=True, slots=True)
class LiveColumn:
    """One model's LLM source and the counters of what it sent."""

    llm_for: LLMFor
    client: OpenAICompatClient

    def stats(self) -> ClientStats:
        return self.client.stats


def provider_config(
    catalog: Catalog,
    model: ModelRef,
    env: Mapping[str, str],
    settings: ModelSettings | None = None,
) -> ProviderConfig:
    """The client configuration of a column: URL, key reader, wire format and model settings
    (``settings`` replaces the configured ones; model-check uses it to compare thinking)."""
    provider = catalog.provider(model.provider)
    local = provider.kind == "local"
    base_url = ollama_base_url(catalog, env) if provider.name == "ollama" else provider.base_url
    return ProviderConfig(
        name=provider.name or model.provider,
        base_url=base_url,
        model=model.model,
        api_key=key_reader(provider, env),
        timeout_seconds=LOCAL_TIMEOUT_SECONDS if local else 60.0,
        wire=wire_for(provider.api),
        settings=settings if settings is not None else provider.settings(model.model),
    )


def live_column(
    catalog: Catalog,
    model: ModelRef,
    gate: QuotaGate,
    env: Mapping[str, str],
    cache_root: Path = CACHE_DIR,
    *,
    settings: ModelSettings | None = None,
    lock: Path = LOCAL_LOCK,
) -> LiveColumn:
    """A recorded provider: the record cache in front of the one client; a local model's
    requests are serialised on the lock file ``lock``. The model's settings are part of the
    cache key."""
    config = provider_config(catalog, model, env, settings)
    client = OpenAICompatClient(config, gate, httpx.AsyncClient(), anyio.sleep)
    local = catalog.provider(model.provider).kind == "local"
    sender: LLMClient = SerialisedLLM(client, lock) if local else client
    cached = RecordReplayLLM(sender, cache_dir(cache_root, model), cache_salt(config.settings))
    return LiveColumn(lambda case: cached, client)


def live_llm_for(
    catalog: Catalog,
    model: ModelRef,
    gate: QuotaGate,
    env: Mapping[str, str],
    cache_root: Path = CACHE_DIR,
) -> LLMFor:
    """The LLM source of ``live_column``."""
    return live_column(catalog, model, gate, env, cache_root).llm_for


def cache_salt(settings: ModelSettings) -> JsonObject | None:
    """The settings part of the record cache key; None for a model with default settings."""
    return None if settings == ModelSettings() else settings.to_json()


def replay_llm_for(
    model: ModelRef, recordings: Path, settings: ModelSettings | None = None
) -> LLMFor:
    """Recordings only: a request that was never recorded raises ``ReplayMiss``."""
    salt = cache_salt(settings or ModelSettings())
    cached = RecordReplayLLM(None, cache_dir(recordings, model), salt)
    return lambda case: cached


# ---- wiring ----------------------------------------------------------------------------


def specs_digest(directory: Path = CONFIG_DIR) -> str:
    """SHA-256 over the sink spec files, so a spec change changes the config hash."""
    files: JsonObject = {
        p.name: p.read_text(encoding="utf-8") for p in sorted(directory.glob("*.yaml"))
    }
    return canonical_hash(files)


RESULT_SOURCES = (
    "policies",
    "configs/agentdojo",
    "uv.lock",
    "packages/mcp-relay/src",
    "packages/provgate/src",
    "packages/provgate-agent/src",
    "packages/provgate-bench/src",
    "packages/provgate-bench/baselines",
)
"""Paths whose content can change a benchmark outcome."""
REPORT_ONLY = (
    "packages/provgate-bench/src/provgate_bench/artifacts",
    "packages/provgate-bench/src/provgate_bench/perf",
    "packages/provgate-bench/src/provgate_bench/oracle",
    "configs/agentdojo/oracle",
)
"""Paths under ``RESULT_SOURCES`` no row reads, left out of the digest: code that only
writes reports, and the oracle analysis (ADR 0068) with its plans, so regenerating the
oracle does not start a new lane for every row."""
_SKIPPED_DIRS = frozenset({"__pycache__", ".venv", ".mypy_cache", ".pytest_cache"})


def _files(root: Path, sources: Sequence[str]) -> Iterator[Path]:
    for source in sources:
        path = root / source
        candidates = [path] if path.is_file() else sorted(path.rglob("*"))
        for item in candidates:
            relative = item.relative_to(root).as_posix()
            skipped = _SKIPPED_DIRS & set(item.relative_to(root).parts)
            if item.is_file() and not skipped and not relative.startswith(REPORT_ONLY):
                yield item


def sources_digest(root: Path = ROOT, sources: Sequence[str] = RESULT_SOURCES) -> str:
    """SHA-256 over the content of every file that can change a result, by relative path."""
    files: JsonObject = {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in _files(root, sources)
    }
    return canonical_hash(files)


def modified_sources(root: Path = ROOT, sources: Sequence[str] = RESULT_SOURCES) -> tuple[str, ...]:
    """Paths under ``sources`` that git reports as changed or untracked; () without git."""
    command = ["git", "status", "--porcelain", "--untracked-files=all", "--", *sources]
    try:
        done = subprocess.run(  # noqa: S603  (fixed argv, no shell)
            command, cwd=root, capture_output=True, text=True, check=True, timeout=30
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    lines = (line[3:] for line in done.stdout.splitlines() if len(line) > 3)
    return tuple(sorted(p for p in lines if not p.startswith(REPORT_ONLY)))


def wiring(
    env: Mapping[str, str] | None = None,
    *,
    attack: str = ATTACK_NAME,
    lock: Path = LOCAL_LOCK,
) -> Wiring:
    """The run command's wiring: scripted columns run the scripted agents. ``attack`` names
    the attack of every attacked case and is part of the lane configuration; ``lock`` is the
    file a local model's requests are serialised on."""
    environment = dict(os.environ) if env is None else dict(env)
    deps = Deps(SuiteCatalog(), SpecCatalog(), attack=attack)
    catalog = load_catalog()

    def live(model: ModelRef, gate: QuotaGate) -> RowCaseRunner:
        if model.kind == "scripted":
            return RowCaseRunner(scripted_llm_for(deps.catalog), deps)
        column = live_column(catalog, model, gate, environment, lock=lock)
        return RowCaseRunner(column.llm_for, deps, column.stats)

    def replay(model: ModelRef, recordings: Path) -> RowCaseRunner:
        if model.kind == "scripted":
            return RowCaseRunner(scripted_llm_for(deps.catalog), deps)
        settings = catalog.provider(model.provider).settings(model.model)
        return RowCaseRunner(replay_llm_for(model, recordings, settings), deps)

    return Wiring(
        live_runner=live,
        replay_runner=replay,
        extra_config={
            "specs": specs_digest(),
            "sources": sources_digest(),
            "gateway": "in-process",
            "attack": attack,
        },
        modified_sources=modified_sources,
    )
