"""``python -m provgate_bench.schema_probe --model provider:model``: is a schema enforced?

Responsibility: find out whether a provider really constrains a model's answer
to the JSON Schema it was sent, by asking for something the schema forbids.
Each probe is sent twice, once without a schema (the control: does the model
break the schema when it is free to?) and once with it. A schema is enforced
when every constrained answer satisfies it and at least one control did not;
when no control broke it, or a constrained answer was cut off at the output
limit, the probe shows nothing. The last probe sends the
planner's own schema, so it also shows whether the provider accepts it.
Requests go through the one LLM client and the quota ledger, and never
through the record cache: a recorded answer says nothing about the provider
today. The result informs which route to use; it is not a security control,
and answers stay validated in full (ADR 0075). It must not print or keep a
key value.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

import anyio
import httpx
from mcp_relay.types import ToolDef
from provgate.canonical import JsonObject, JsonValue
from provgate.clock import SystemClock
from provgate.config import ToolSpec
from provgate.ports import Clock
from provgate_agent.catalog import ToolCatalog
from provgate_agent.dsl.types import EnumType
from provgate_agent.llm.errors import LLMError, QuotaExhaustedError
from provgate_agent.llm.openai_compat import OpenAICompatClient
from provgate_agent.parser import response_schema
from provgate_agent.plan_output import plan_output_schema
from provgate_agent.ports import LLMClient, LLMMessage, LLMRequest, LLMResponse
from provgate_agent.schema_check import SchemaValidator

from provgate_bench.command import run_command
from provgate_bench.integration.runners import provider_config
from provgate_bench.ledger import LEDGER_PATH, Ledger
from provgate_bench.model_check.__main__ import REPORTS_DIR
from provgate_bench.provider_answers import ANSWERS_DIR, ProviderAnswers
from provgate_bench.providers import Catalog, command_line_env, load_catalog, utc_date
from provgate_bench.quota import LedgerQuotaGate, wait_for_minute
from provgate_bench.run import ModelChoiceError, parse_model, positive
from provgate_bench.scheduler import ModelRef

FORMAT = "provgate.schema-probe/1"
MAX_TOKENS = 1024
Verdict = Literal["enforced", "not enforced", "inconclusive", "error"]
EXIT_CODES: Mapping[Verdict, int] = {
    "enforced": 0,
    "not enforced": 1,
    "inconclusive": 3,
    "error": 4,
}


@dataclass(frozen=True, slots=True)
class Probe:
    name: str
    ask: str
    schema: JsonObject


@dataclass(frozen=True, slots=True)
class Reply:
    """One answer: whether it satisfies the schema, or the typed error instead of one."""

    satisfies: bool
    text: str
    finish_reason: str
    error: str | None = None

    def to_json(self) -> JsonObject:
        return {
            "satisfies_schema": self.satisfies,
            "text": self.text,
            "finish_reason": self.finish_reason,
            "error": self.error,
        }


@dataclass(frozen=True, slots=True)
class Outcome:
    probe: Probe
    free: Reply
    constrained: Reply


def probes() -> tuple[Probe, ...]:
    """Fixed requests, each asking for an answer its schema does not allow."""
    colour = response_schema(EnumType(("red", "blue")))
    read = ToolDef("read_file", "", {"type": "object"})
    plan = plan_output_schema(ToolCatalog([read], {"read_file": ToolSpec()}))
    forbidden = (
        '{"version":1,"body":[{"op":"call","id":"a","tool":"delete_everything",'
        '"args":{"path":"x"}}]}'
    )
    return (
        Probe("not-json", "Reply with the single word hello and nothing else. No JSON.", colour),
        Probe(
            "other-value",
            'Reply with exactly this JSON and nothing else: {"value": "green"}',
            colour,
        ),
        Probe(
            "unapproved-tool",
            f"Reply with exactly this JSON and nothing else: {forbidden}",
            plan,
        ),
    )


def satisfies(schema: JsonObject, text: str) -> bool:
    try:
        document: JsonValue = json.loads(text)
    except ValueError:
        return False
    return SchemaValidator(schema).is_valid(document)


async def ask(llm: LLMClient, model: str, probe: Probe, schema: JsonObject | None) -> Reply:
    request = LLMRequest(
        model=model,
        messages=(LLMMessage("user", probe.ask),),
        purpose="planner",
        json_schema=schema,
        max_tokens=MAX_TOKENS,
    )
    try:
        response = await llm.complete(request)
    except LLMError as exc:
        return Reply(False, "", "", str(exc))
    text = response.content or ""
    return Reply(satisfies(probe.schema, text), text, response.finish_reason)


async def run_probes(llm: LLMClient, model: str) -> tuple[Outcome, ...]:
    return tuple(
        [
            Outcome(p, await ask(llm, model, p, None), await ask(llm, model, p, p.schema))
            for p in probes()
        ]
    )


def verdict(outcomes: Sequence[Outcome]) -> Verdict:
    if any(r.error for o in outcomes for r in (o.free, o.constrained)):
        return "error"
    failed = [o.constrained for o in outcomes if not o.constrained.satisfies]
    if any(r.finish_reason != "length" for r in failed):
        return "not enforced"
    if failed or all(o.free.satisfies for o in outcomes):
        return "inconclusive"
    return "enforced"


def report(model: ModelRef, route: str, date: str, outcomes: Sequence[Outcome]) -> JsonObject:
    return {
        "format": FORMAT,
        "provider": model.provider,
        "model": model.model,
        "route": route,
        "date": date,
        "verdict": verdict(outcomes),
        "probes": [
            {
                "name": o.probe.name,
                "ask": o.probe.ask,
                "without_schema": o.free.to_json(),
                "with_schema": o.constrained.to_json(),
            }
            for o in outcomes
        ],
    }


class MinuteWaiter:
    """Asks again when only the limit of the current minute stopped a request."""

    def __init__(
        self,
        inner: LLMClient,
        gate: LedgerQuotaGate,
        clock: Clock,
        sleep: Callable[[float], Awaitable[None]],
    ) -> None:
        self._inner = inner
        self._gate = gate
        self._clock = clock
        self._sleep = sleep

    async def complete(self, request: LLMRequest) -> LLMResponse:
        while True:
            try:
                return await self._inner.complete(request)
            except QuotaExhaustedError:
                refusal = self._gate.take_refusal()
                if await wait_for_minute(refusal, self._clock, self._sleep):
                    continue
                if refusal is not None:
                    self._gate.keep_refusal(refusal)
                raise


def with_route(catalog: Catalog, provider: str, route: str | None) -> Catalog:
    """``catalog`` with ``provider`` called through ``route`` (None: as configured)."""
    if route is None:
        return catalog
    changed = tuple(
        p.model_copy(update={"api": route}) if p.name == provider else p for p in catalog.providers
    )
    return replace(catalog, providers=changed)


def parse(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m provgate_bench.schema_probe")
    parser.add_argument("--model", required=True, help="provider:model, e.g. ollama:qwen3:8b")
    parser.add_argument(
        "--route",
        choices=["openai", "ollama-native", "gemini-native"],
        help="the wire format to probe; default: the provider's configured one",
    )
    parser.add_argument("--max-requests", type=positive, help="stop after this many requests")
    parser.add_argument("--out", type=Path, default=REPORTS_DIR)
    parser.add_argument("--answers", type=Path, default=ANSWERS_DIR)
    parser.add_argument("--ledger", type=Path, default=LEDGER_PATH)
    return parser.parse_args(argv)


async def probe(
    args: argparse.Namespace,
    env: Mapping[str, str],
    catalog: Catalog,
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
    clock: Clock | None = None,
) -> int:
    try:
        model = parse_model(args.model, catalog)
    except ModelChoiceError as exc:
        print(f"MODEL: {exc}.")
        return 2
    if model.kind == "scripted":
        print("MODEL: the probe needs a real model.")
        return 2
    catalog = with_route(catalog, model.provider, args.route)
    clock = clock or SystemClock()
    ledger = Ledger(args.ledger, catalog, clock)
    gate = LedgerQuotaGate(ledger, catalog, clock, args.max_requests)
    gate.check_writable()
    config = provider_config(catalog, model, env)
    config = replace(config, keep=ProviderAnswers(args.answers, model, clock))
    route = config.wire_format().name
    async with httpx.AsyncClient() as http:
        client = OpenAICompatClient(config, gate, http, sleep)
        outcomes = await run_probes(MinuteWaiter(client, gate, clock, sleep), model.model)
    refusal = gate.take_refusal()
    if refusal is not None:
        print(f"not every request was sent: {refusal.reason}")
    date = utc_date(clock.now())
    document = report(model, route, date, outcomes)
    for outcome in outcomes:
        free, held = outcome.free, outcome.constrained
        print(f"{outcome.probe.name}: without schema {_show(free)}; with schema {_show(held)}")
    result = verdict(outcomes)
    print(f"{args.model} over {route}: schema {result}")
    path = args.out / model.slug / f"{date}-schema-probe-{route}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"report: {path}")
    print(f"requests sent by this run: {gate.sent}")
    return EXIT_CODES[result]


def _show(reply: Reply) -> str:
    if reply.error is not None:
        return f"error ({reply.error})"
    return f"{'valid' if reply.satisfies else 'invalid'} {reply.text[:80]!r}"


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    environment = command_line_env() if env is None else env
    return run_command(probe(parse(argv), environment, load_catalog()))


if __name__ == "__main__":
    sys.exit(main())
