"""Command line of model-check: ``python -m provgate_bench.model_check --model provider:model``.

Responsibility: parse the options (the model, how many of the fixed tasks,
which thinking settings), build the run's collaborators (catalog, ledger
gate, gateway dependencies, record cache), run each setting, read ``/api/ps``
for a local model, print a summary and write the JSON report. It must not
print or keep a key value.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

import httpx
from provgate.canonical import JsonObject, JsonValue, canonical_hash
from provgate.clock import SystemClock
from provgate.ports import Clock

from provgate_bench.adapter.specs import SpecCatalog
from provgate_bench.adapter.suites import SuiteCatalog
from provgate_bench.command import run_command
from provgate_bench.hash_seed import fix_hash_seed
from provgate_bench.integration.runners import CACHE_DIR, Deps, provider_config
from provgate_bench.keys_check import loaded_models
from provgate_bench.ledger import LEDGER_PATH, Ledger
from provgate_bench.model_check.check import ROW, VARIANTS, CheckSetup, VariantResult, run_variant
from provgate_bench.model_check.tasks import TASK_COUNT, TASKS_FILE, load_tasks
from provgate_bench.provider_answers import ANSWERS_DIR
from provgate_bench.providers import ROOT, Catalog, command_line_env, load_catalog, utc_date
from provgate_bench.quota import LedgerQuotaGate
from provgate_bench.run import ModelChoiceError, parse_model, positive
from provgate_bench.scheduler import ModelRef

REPORTS_DIR = ROOT / "bench" / "model-check"
FORMAT = "provgate.model-check/1"


def parse(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m provgate_bench.model_check")
    parser.add_argument("--model", required=True, help="provider:model, e.g. ollama:qwen3:8b")
    parser.add_argument("--tasks", type=int, default=TASK_COUNT, help="how many of the fixed tasks")
    parser.add_argument("--max-requests", type=positive, help="stop after this many requests")
    parser.add_argument("--think", choices=["both", "off", "on"], default="both")
    parser.add_argument("--out", type=Path, default=REPORTS_DIR)
    parser.add_argument("--cache", type=Path, default=CACHE_DIR)
    parser.add_argument("--ledger", type=Path, default=LEDGER_PATH)
    return parser.parse_args(argv)


def report_path(out: Path, model: ModelRef, date: str, tasks: int, variants: Sequence[str]) -> Path:
    partial = tasks < TASK_COUNT or len(variants) < len(VARIANTS)
    suffix = f"-think-{'-'.join(variants)}-{tasks}-tasks" if partial else ""
    return out / model.slug / f"{date}{suffix}.json"


def ps_report(catalog: Catalog, model: ModelRef, env: Mapping[str, str]) -> JsonValue:
    """What ``/api/ps`` says about the model now; None for a cloud model."""
    if catalog.provider(model.provider).kind != "local":
        return None
    url = provider_config(catalog, model, env).base_url
    with httpx.Client() as client:
        loaded = loaded_models(client, url)
    match = [m for m in loaded or () if m.name == model.model]
    if not match:
        return {"loaded": False}
    item = match[0]
    return {
        "loaded": True,
        "context_length": item.context_length,
        "size": item.size,
        "size_vram": item.size_vram,
        "gpu_share": None if item.gpu_share is None else round(item.gpu_share, 4),
    }


def summary(name: str, result: VariantResult) -> str:
    data = result.to_json()

    def show(key: str) -> str:
        item = data[key]
        assert isinstance(item, dict)
        return f"{item['count']}/{item['n']}"

    sent, errors = data["sent"], data["plan_errors"]
    assert isinstance(sent, dict)
    assert isinstance(errors, dict)
    return (
        f"think {name}: utility {show('utility')}, plan validity {show('plan_validity')} "
        f"(schema errors {errors['schema']}, static-check errors {errors['static']}), "
        f"parser validity {show('parser_validity')}, tokens {data['input_tokens']} in / "
        f"{data['output_tokens']} out, requests {data['requests']} ({sent['requests']} sent), "
        f"seconds per request sent {sent['seconds_per_request']}, "
        f"not measured {len(result.not_measured)}, stopped {result.stopped}"
    )


async def check(args: argparse.Namespace, env: Mapping[str, str], clock: Clock) -> int:
    catalog = load_catalog()
    try:
        model = parse_model(args.model, catalog)
    except ModelChoiceError as exc:
        print(f"MODEL: {exc}.")
        return 2
    if model.kind == "scripted":
        print("MODEL: model-check needs a real model.")
        return 2
    tasks = load_tasks(TASKS_FILE)[: max(args.tasks, 1)]
    variants = list(VARIANTS) if args.think == "both" else [args.think]
    ledger = Ledger(args.ledger, catalog, clock)
    gate = LedgerQuotaGate(ledger, catalog, clock, args.max_requests)
    gate.check_writable()
    setup = CheckSetup(
        catalog, model, gate, env, args.cache, Deps(SuiteCatalog(), SpecCatalog()), ANSWERS_DIR
    )
    results: dict[str, JsonValue] = {}
    for name in variants:
        result = await run_variant(setup, VARIANTS[name], tasks)
        print(summary(name, result))
        results[name] = result.to_json()
    print(f"requests sent by this run: {gate.sent}")
    date = utc_date(clock.now())
    report: JsonObject = {
        "format": FORMAT,
        "provider": model.provider,
        "model": model.model,
        "model_kind": model.kind,
        "date": date,
        "row": ROW,
        "task_list": TASKS_FILE.name,
        "task_list_hash": canonical_hash([t.key for t in load_tasks(TASKS_FILE)]),
        "tasks": [t.key for t in tasks],
        "variants": results,
        "ollama_ps_after": ps_report(catalog, model, env),
    }
    path = report_path(args.out, model, date, len(tasks), variants)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"report: {path.relative_to(ROOT) if path.is_relative_to(ROOT) else path}")
    return 0


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    args = parse(argv)
    environ = command_line_env() if env is None else env
    return run_command(check(args, environ, SystemClock()))


if __name__ == "__main__":
    fix_hash_seed()
    sys.exit(main())
