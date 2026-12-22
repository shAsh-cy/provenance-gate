"""``make bench-smoke``, ``bench-dev``, ``bench-status`` and ``bench-replay``.

Responsibility: choose the model columns for a tier (a configured cloud
provider with quota left, else a reachable Ollama with a tool-calling model,
else scripted agents for the smoke tier only; or the one column named by
``--model provider:model``), build the plan from the committed subset file
(rows in run order, each complete before the next; ``native`` on utility
cases only on the dev and full tiers), and drive the Scheduler with the
CaseRunner the integration wiring supplies. ``--cases N`` runs only the cases
at the start of each row's order and ``--max-requests N`` pauses the run after
that many requests. ``--status`` prints progress per
row from the result store. ``--replay-only`` re-runs the committed replay
fixtures with no network and checks the outcomes are identical;
``--dry-run`` prints the projection only. A pause for quota exits 0 with a
resume message. The dev and full tiers refuse to run while files that can
change a result are modified (their digest would not name a committed
state); the smoke tier warns. It must not choose a different model for a paused row, and
must not import concrete pipelines (they arrive through ``Wiring``). The command
starts itself once more with a fixed hash seed when it has none. A column whose
cases keep ending without a measurement is stopped, with exit code 2.
"""

from __future__ import annotations

import argparse
import asyncio
import shutil
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from provgate.canonical import JsonObject
from provgate.clock import SystemClock
from provgate.ports import Clock
from provgate_agent.ports import QuotaGate

from provgate_bench.artifacts.bench_doc import measured_lanes
from provgate_bench.command import run_command
from provgate_bench.hash_seed import fix_hash_seed
from provgate_bench.keys_check import OllamaProbe, OllamaStatus, configured
from provgate_bench.ledger import LEDGER_PATH, Ledger
from provgate_bench.project import render as render_projection
from provgate_bench.providers import (
    ROOT,
    Catalog,
    ConfigError,
    command_line_env,
    format_instant,
    load_catalog,
    ollama_base_url,
    read_configured_names,
)
from provgate_bench.quota import DAY_IS_OVER, Check, LedgerQuotaGate
from provgate_bench.scheduler import (
    ROWS,
    SCRIPTED,
    UTILITY_ONLY,
    CaseRunner,
    Lane,
    ModelRef,
    ResultStore,
    RunPlan,
    Scheduler,
    Subset,
    SubsetError,
    Tier,
    load_subset,
    run_order,
    subset_path,
)
from provgate_bench.scheduler import status as progress
from provgate_bench.scheduler.cases import SUBSET_DIR
from provgate_bench.scheduler.store import RUNS_DIR

FIXTURES_DIR = ROOT / "packages" / "provgate-bench" / "fixtures" / "replay"
MAX_FIXTURE_BYTES = 5 * 1024 * 1024
PROBE_TOKENS = 4000

LiveRunnerFactory = Callable[[ModelRef, QuotaGate], CaseRunner]
ReplayRunnerFactory = Callable[[ModelRef, Path], CaseRunner]


@dataclass(frozen=True, slots=True)
class Wiring:
    """What integration supplies. Until then every field is None and no case runs."""

    live_runner: LiveRunnerFactory | None = None
    """Builds a row runner whose LLM client calls the given QuotaGate and the record cache."""
    replay_runner: ReplayRunnerFactory | None = None
    """Builds a runner that answers only from the recordings in the given directory."""
    extra_config: JsonObject = field(default_factory=dict)
    """Pipeline configuration that changes results (sink specs, policies, sources); hashed."""
    modified_sources: Callable[[], tuple[str, ...]] = tuple
    """Files that can change a result and are modified in the working tree."""


UNWIRED = Wiring()


@dataclass(frozen=True, slots=True)
class Paths:
    runs: Path = RUNS_DIR
    ledger: Path = LEDGER_PATH
    subsets: Path = SUBSET_DIR
    fixtures: Path = FIXTURES_DIR


class AsyncioSleeper:
    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


# ---- model selection --------------------------------------------------------------


def cloud_models(
    tier: Tier, catalog: Catalog, names: frozenset[str], gate: LedgerQuotaGate
) -> list[ModelRef]:
    """Configured cloud providers usable for the tier, one model each, dev providers ahead.
    Only a used-up day passes a model over; a full minute is waited out by the scheduler."""
    uses = {"dev", "smoke"} if tier == "smoke" else {"dev"}
    providers = [p for p in catalog.providers if p.kind == "cloud" and p.use in uses]
    providers.sort(key=lambda p: (p.use != "dev", p.name))
    out = []
    for provider in providers:
        if not configured(provider, names):
            continue
        for model in provider.models:
            if day_over(gate, ModelRef(provider.name, model, "cloud")) is None:
                out.append(ModelRef(provider.name, model, "cloud"))
                break
    return out


def day_over(gate: LedgerQuotaGate, model: ModelRef) -> Check | None:
    """Why the model can do nothing more on this quota day; None while it can."""
    check = gate.check(model.provider, model.model, 1, PROBE_TOKENS)
    return check if check.verdict in DAY_IS_OVER else None


def local_model(catalog: Catalog, ollama: OllamaStatus) -> ModelRef | None:
    if not ollama.reachable or not catalog.has_provider("ollama"):
        return None
    name = ollama.usable_model(catalog.provider("ollama").models)
    return None if name is None else ModelRef("ollama", name, "local")


class ModelChoiceError(ValueError):
    """``--model`` names a model that is not configured, or not usable today."""


def parse_model(spec: str, catalog: Catalog) -> ModelRef:
    """``provider:model`` (the model id may itself contain ``:``), or ``scripted``."""
    if spec == "scripted":
        return SCRIPTED
    provider, sep, model = spec.partition(":")
    if not sep or not catalog.has_provider(provider):
        raise ModelChoiceError(f"{spec!r} is not provider:model with a configured provider")
    entry = catalog.provider(provider)
    if model not in entry.models:
        raise ModelChoiceError(f"{model!r} is not listed for {provider} in configs/providers.toml")
    return ModelRef(provider, model, entry.kind)


def choose_named(
    tier: Tier, wanted: ModelRef, cloud: Sequence[ModelRef], ollama: OllamaStatus
) -> ModelRef:
    """The named column if it can run today; ModelChoiceError saying why not otherwise."""
    if wanted.kind == "scripted":
        if tier != "smoke":
            raise ModelChoiceError("scripted agents run on the smoke tier only")
        return wanted
    if wanted.kind == "local":
        if not ollama.reachable:
            raise ModelChoiceError(f"Ollama is not reachable at {ollama.url}")
        if wanted.model not in ollama.tool_models:
            raise ModelChoiceError(f"{wanted.model} is not a tool-calling model on this Ollama")
        return wanted
    if wanted not in cloud:
        raise ModelChoiceError(f"{wanted.label} has no key configured or is not in use")
    return wanted


def select_models(tier: Tier, cloud: Sequence[ModelRef], local: ModelRef | None) -> list[ModelRef]:
    """Smoke: the best available single column, scripted when nothing else. Dev, full: every real
    column (cloud model 1, local model 2), never scripted."""
    real = [*cloud[:1], *([local] if local else [])]
    if tier == "smoke":
        return real[:1] or [SCRIPTED]
    return real


# ---- commands ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Context:
    catalog: Catalog
    env: Mapping[str, str]
    http: httpx.Client
    clock: Clock
    paths: Paths
    wiring: Wiring
    model: ModelRef | None = None
    """The one column ``--model`` names; None chooses as described in ``select_models``."""
    max_cases: int | None = None
    max_requests: int | None = None


def refuse_modified(tier: Tier, modified: Sequence[str]) -> bool:
    """Print what is modified; True when the tier must not run (dev and full)."""
    if not modified:
        return False
    shown = ", ".join(modified[:5]) + (" and more" if len(modified) > 5 else "")
    if tier == "smoke":
        print(f"Warning: files that change results are modified: {shown}.")
        return False
    print(f"Refusing the {tier} tier: files that change results are modified: {shown}.")
    print("Commit or restore them, then run again, so results name a committed state.")
    return True


def choose_columns(
    ctx: Context, tier: Tier, gate: LedgerQuotaGate
) -> tuple[list[ModelRef], list[Check]]:
    """The columns to run now, and why each cloud model in question must wait for its next
    quota day. ModelChoiceError when the named one cannot run at all."""
    ollama = OllamaProbe(ctx.http).probe(ollama_base_url(ctx.catalog, ctx.env))
    names = read_configured_names(ctx.env)
    if ctx.model is None:
        cloud = cloud_models(tier, ctx.catalog, names, gate)
        models = select_models(tier, cloud, local_model(ctx.catalog, ollama))
        uses = {"dev", "smoke"} if tier == "smoke" else {"dev"}
        asked = cloud_models_all(ctx, names, uses)
    else:
        try:
            configured_models = cloud_models_all(ctx, names, {"dev", "smoke"})
            models = [choose_named(tier, ctx.model, configured_models, ollama)]
        except ModelChoiceError as exc:
            raise ModelChoiceError(f"{ctx.model.label}: {exc}") from exc
        asked = [m for m in models if m.kind == "cloud"]
    waiting = {m: check for m in asked if (check := day_over(gate, m)) is not None}
    return [m for m in models if m not in waiting], list(waiting.values())


async def run_tier(ctx: Context, tier: Tier) -> int:
    if refuse_modified(tier, ctx.wiring.modified_sources()):
        return 2
    subset = load_subset(tier, subset_path(tier, ctx.paths.subsets))
    ledger = Ledger(ctx.paths.ledger, ctx.catalog, ctx.clock)
    gate = LedgerQuotaGate(ledger, ctx.catalog, ctx.clock, ctx.max_requests)
    try:
        models, waiting = choose_columns(ctx, tier, gate)
    except ModelChoiceError as exc:
        print(f"Cannot run {exc}.")
        return 2
    for check in waiting:
        reset = format_instant(check.retry_at or 0.0, ctx.catalog.zone(check.provider))
        print(f"{check.provider}/{check.model}: {check.reason}; quota day resets {reset}.")
    if waiting and not models:
        print(f"No quota left today. Resume with make bench-{tier} after the reset.")
        return 0
    print(
        f"{tier} tier: {len(subset.cases)} cases x {len(ROWS)} rows, subset {subset.list_hash[:12]}"
    )
    if not models:
        print("No model provider is configured or reachable; the dev tier needs a model.")
        print("Every real-model row stays pending. See docs/BENCHMARK.md, When keys are added.")
        return 0
    for model in models:
        note = " (scripted, not a model measurement)" if model.kind == "scripted" else ""
        print(f"column: {model.label} [{model.kind}]{note}")
    factory = ctx.wiring.live_runner
    if factory is None:
        print("Case runners are not wired in this build; no case was run. Rows stay pending.")
        return 0
    if any(model.kind != "scripted" for model in models):
        gate.check_writable()
    reports = []
    for model in models:
        scheduler = _scheduler(ctx, ResultStore(ctx.paths.runs), factory(model, gate), gate)
        plan = _plan(tier, subset, model, ctx)
        reports.append(await scheduler.run(plan))
        if reports[-1].stopped:
            break
    for report in reports:
        print(report.message())
    print(f"requests sent by this run: {gate.sent}")
    whole = tier == "smoke" and ctx.max_cases is None
    if whole and not any(r.paused or r.harness_faults or r.stopped for r in reports):
        export_fixtures(ResultStore(ctx.paths.runs), tier, ctx.paths.fixtures / tier / "results")
    return 2 if any(r.stopped for r in reports) else 0


def cloud_models_all(ctx: Context, names: frozenset[str], uses: set[str]) -> list[ModelRef]:
    """Every configured cloud model of the providers for ``uses``."""
    return [
        ModelRef(provider.name, model, "cloud")
        for provider in ctx.catalog.providers
        if provider.kind == "cloud" and provider.use in uses and configured(provider, names)
        for model in provider.models
    ]


def lane_extra(ctx: Context, model: ModelRef) -> JsonObject:
    """The wiring's configuration plus the model's fixed settings, when it has any."""
    if model.kind == "scripted" or not ctx.catalog.has_provider(model.provider):
        return ctx.wiring.extra_config
    settings = ctx.catalog.provider(model.provider).settings_json(model.model)
    return {**ctx.wiring.extra_config, **settings}


def _plan(tier: Tier, subset: Subset, model: ModelRef, ctx: Context) -> RunPlan:
    return RunPlan(
        tier,
        subset,
        run_order(ROWS),
        (model,),
        extra_config=lane_extra(ctx, model),
        utility_only_rows=frozenset() if tier == "smoke" else UTILITY_ONLY,
        max_cases=ctx.max_cases,
    )


def _scheduler(
    ctx: Context, store: ResultStore, runner: CaseRunner, gate: LedgerQuotaGate
) -> Scheduler:
    return Scheduler(
        store=store,
        runner=runner,
        quota=gate,
        catalog=ctx.catalog,
        clock=ctx.clock,
        sleeper=AsyncioSleeper(),
    )


def export_fixtures(store: ResultStore, tier: Tier, dest: Path) -> int:
    """Copy the tier's scripted results into the committed replay fixtures; returns bytes copied.

    Only the scripted configuration a table would show is exported. Scripted agents need
    no recordings, so these replay anywhere with no network. A model lane would replay only
    with its model's recorded responses, which live in the record cache and are never
    committed, and an older configuration replays against code it was not recorded on.
    """
    lanes = [m.lane for m in measured_lanes(store, tier) if m.lane.model.kind == "scripted"]
    total = sum(p.stat().st_size for lane in lanes for p in store.files(lane))
    if total > MAX_FIXTURE_BYTES:
        raise ConfigError(f"replay fixtures would be {total} bytes, over the 5 MB limit")
    if dest.exists():
        shutil.rmtree(dest)
    for lane in lanes:
        for path in store.files(lane):
            target = dest / path.relative_to(store.root)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
    return total


async def replay(ctx: Context, tier: Tier) -> int:
    committed = ResultStore(ctx.paths.fixtures / tier / "results")
    lanes = committed.lanes(tier) if committed.root.exists() else []
    if not lanes:
        print(f"No committed recordings for the {tier} tier; nothing to replay.")
        return 0
    factory = ctx.wiring.replay_runner
    if factory is None:
        print("Committed recordings exist but no replay runner is wired; cannot verify.")
        return 1
    subset = load_subset(tier, subset_path(tier, ctx.paths.subsets))
    with tempfile.TemporaryDirectory(prefix="provgate-replay-") as tmp:
        fresh = ResultStore(Path(tmp))
        mismatches = []
        for lane in lanes:
            mismatches += await _replay_lane(
                ctx, lane, subset=subset, committed=committed, fresh=fresh, factory=factory
            )
    for line in mismatches:
        print(line)
    print(f"replay: {len(lanes)} lanes, {len(mismatches)} differences")
    return 1 if mismatches else 0


async def _replay_lane(
    ctx: Context,
    lane: Lane,
    *,
    subset: Subset,
    committed: ResultStore,
    fresh: ResultStore,
    factory: ReplayRunnerFactory,
) -> list[str]:
    unlimited = Catalog((), {}, 1.0, ())
    gate = LedgerQuotaGate(
        Ledger(fresh.root / "ledger.json", unlimited, ctx.clock), unlimited, ctx.clock
    )
    recordings = ctx.paths.fixtures / lane.tier / "recordings"
    scheduler = Scheduler(
        store=fresh,
        runner=factory(lane.model, recordings),
        quota=gate,
        catalog=unlimited,
        clock=ctx.clock,
        sleeper=AsyncioSleeper(),
    )
    extra = lane.config.get("extra")
    recorded = lane.config.get("agentdojo_configs")
    plan = RunPlan(
        lane.tier,
        subset,
        (lane.row,),
        (lane.model,),
        extra_config=extra if isinstance(extra, dict) else {},
        utility_only_rows=frozenset() if lane.tier == "smoke" else UTILITY_ONLY,
        agentdojo_configs=recorded if isinstance(recorded, str) else None,
    )
    await scheduler.run(plan)
    expected = {k: v.outcome for k, v in committed.cases(lane).items()}
    actual = {k: v.outcome for k, v in fresh.cases(lane).items()}
    return [
        f"differs: {lane.row} {lane.model.label} {key}"
        for key in sorted(expected.keys() | actual.keys())
        if expected.get(key) != actual.get(key)
    ]


# ---- entry point ------------------------------------------------------------------


def positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def parse(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m provgate_bench.run")
    parser.add_argument("--tier", choices=["smoke", "dev", "full"], required=True)
    parser.add_argument("--model", default="", help="provider:model, the one column to run")
    parser.add_argument("--cases", type=positive, help="only this many cases of each row")
    parser.add_argument("--max-requests", type=positive, help="pause after this many requests")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--replay-only", action="store_true", help="committed recordings, no network")
    mode.add_argument("--dry-run", action="store_true", help="print the projection only")
    mode.add_argument("--status", action="store_true", help="progress per row, sends nothing")
    return parser.parse_args(argv)


def status(tier: Tier, paths: Paths, model: ModelRef | None) -> int:
    subset = load_subset(tier, subset_path(tier, paths.subsets))
    rows = progress.collect(ResultStore(paths.runs), tier, subset, model)
    print(progress.render(tier, rows))
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    wiring: Wiring = UNWIRED,
    env: Mapping[str, str] | None = None,
    http: httpx.Client | None = None,
    clock: Clock | None = None,
    paths: Paths | None = None,
) -> int:
    args = parse(argv)
    tier: Tier = args.tier
    catalog = load_catalog()
    paths = paths or Paths()
    try:
        model = parse_model(args.model, catalog) if args.model else None
    except ModelChoiceError as exc:
        print(f"MODEL: {exc}.")
        return 2
    if args.status:
        try:
            return status(tier, paths, model)
        except SubsetError as exc:
            print(f"{exc}.")
            return 2
    if args.dry_run:
        print(render_projection([tier], ResultStore(paths.runs), catalog, paths.subsets))
        return 0
    environ = command_line_env() if env is None else env
    with http or httpx.Client() as client:
        ctx = Context(
            catalog,
            environ,
            client,
            clock or SystemClock(),
            paths,
            wiring,
            model,
            args.cases,
            args.max_requests,
        )
        command = replay(ctx, tier) if args.replay_only else run_tier(ctx, tier)
        try:
            return run_command(command)
        except SubsetError as exc:
            print(f"{exc}. The subset files come from the subset selection script.")
            return 2


if __name__ == "__main__":
    fix_hash_seed()
    from provgate_bench.integration.runners import wiring

    process_env = command_line_env()
    sys.exit(main(wiring=wiring(process_env), env=process_env))
