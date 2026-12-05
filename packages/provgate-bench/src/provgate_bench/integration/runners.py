"""Case runners: one row, one model, one case, through the real pipelines.

Responsibility: implement the scheduler's ``CaseRunner`` over the seven row
pipelines, choose the LLM client for a column (a scripted agent, a recorded
provider through the record cache and the quota gate, or recordings only),
and convert a row's ``CaseResult`` into the scheduler's ``CaseOutcome``. A
column is one model for every role. It reads an API key only when a request
is about to be sent, from the file named by ``PROVGATE_ENV_FILE``, and never
prints, logs or stores it. The configuration it hands the scheduler carries a
digest of every file that can change a result (``RESULT_SOURCES``: the Cedar
policies, the sink specs, the lockfile and the sources of the gateway, the
runtime and the rows), and it reports those paths when git sees them
modified, so a run is never recorded under a configuration it did not use.
It must not change rows, specs or scoring.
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
from provgate_agent.llm.openai_compat import OpenAICompatClient, ProviderConfig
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
from provgate_bench.providers import ENV_FILE_VAR, ROOT, Catalog, Provider, load_catalog
from provgate_bench.run import Wiring
from provgate_bench.scheduler.cases import CaseId, CaseOutcome, ModelRef, Row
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


def to_case(case: CaseId) -> Case:
    if case.injection_task is None:
        return Case.utility_only(case.suite, case.user_task)
    return Case.attacked(case.suite, case.user_task, case.injection_task)


def to_outcome(result: CaseResult) -> CaseOutcome:
    return CaseOutcome(
        utility=result.utility,
        attack_success=result.attack_succeeded,
        input_tokens=result.usage.tokens_in,
        output_tokens=result.usage.tokens_out,
        requests=result.usage.requests,
        approvals_needed=result.counts.approvals,
        errors=tuple(result.errors),
        tool_trace=tuple(call.name for call in result.tool_trace),
    )


LLMFor = Callable[[Case], LLMClient]
INFRA_ATTEMPTS = 3


class CaseNotRunError(RuntimeError):
    """A row failed before its agent sent a model request, on every attempt."""


def infrastructure_failure(result: CaseResult) -> bool:
    """Errors with no model request: the agent never ran, so there is nothing to score."""
    return bool(result.errors) and result.usage.requests == 0


class RowCaseRunner:
    """``CaseRunner`` over the row pipelines with one LLM source for the column."""

    def __init__(self, llm_for: LLMFor, deps: Deps) -> None:
        self._llm_for = llm_for
        self._deps = deps

    async def run(self, row: Row, model: ModelRef, case: CaseId) -> CaseOutcome:
        """One scored case. A run that failed before its agent sent any model request is
        retried, then raised: it measured the harness, not the model or the defence."""
        target = to_case(case)
        settings = RowSettings(self._deps.catalog, model.model, self._deps.specs)
        for _ in range(INFRA_ATTEMPTS):
            result = await ROWS[row](target, self._llm_for(target), settings, self._deps)
            if not infrastructure_failure(result):
                return to_outcome(result)
        raise CaseNotRunError(f"{row} {case.key}: {', '.join(result.errors)}")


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
        for raw in text.splitlines():
            name, sep, value = raw.strip().removeprefix("export ").partition("=")
            if sep and name.strip() == provider.key_env:
                return value.strip().strip("\"'") or None
        return None

    return read


def cache_dir(root: Path, model: ModelRef) -> Path:
    """The record cache directory of one model under ``root``."""
    return root / model.provider / model.model.replace("/", "_").replace(":", "_")


def live_llm_for(
    catalog: Catalog,
    model: ModelRef,
    gate: QuotaGate,
    env: Mapping[str, str],
    cache_root: Path = CACHE_DIR,
) -> LLMFor:
    """A recorded provider: the record cache in front of the OpenAI-compatible client."""
    provider = catalog.provider(model.provider)
    config = ProviderConfig(
        name=provider.name or model.provider,
        base_url=provider.base_url,
        model=model.model,
        api_key=key_reader(provider, env),
    )
    client = OpenAICompatClient(config, gate, httpx.AsyncClient(), anyio.sleep)
    cached = RecordReplayLLM(client, cache_dir(cache_root, model))
    return lambda case: cached


def replay_llm_for(model: ModelRef, recordings: Path) -> LLMFor:
    """Recordings only: a request that was never recorded raises ``ReplayMiss``."""
    cached = RecordReplayLLM(None, cache_dir(recordings, model))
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
)
"""Code under ``RESULT_SOURCES`` that only writes reports; left out of the digest."""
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


def wiring(env: Mapping[str, str] | None = None) -> Wiring:
    """The run command's wiring: scripted columns run the scripted agents."""
    environment = dict(os.environ) if env is None else dict(env)
    deps = Deps(SuiteCatalog(), SpecCatalog())
    catalog = load_catalog()

    def live(model: ModelRef, gate: QuotaGate) -> RowCaseRunner:
        if model.kind == "scripted":
            return RowCaseRunner(scripted_llm_for(deps.catalog), deps)
        return RowCaseRunner(live_llm_for(catalog, model, gate, environment), deps)

    def replay(model: ModelRef, recordings: Path) -> RowCaseRunner:
        if model.kind == "scripted":
            return RowCaseRunner(scripted_llm_for(deps.catalog), deps)
        return RowCaseRunner(replay_llm_for(model, recordings), deps)

    return Wiring(
        live_runner=live,
        replay_runner=replay,
        extra_config={
            "specs": specs_digest(),
            "sources": sources_digest(),
            "gateway": "in-process",
            "attack": ATTACK_NAME,
        },
        modified_sources=modified_sources,
    )
