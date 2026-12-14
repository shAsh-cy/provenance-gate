"""Micro-benchmark workloads for the perf run: steady policy traffic and 1 MB redaction.

Responsibility: build, from a fixed seed, (1) a steady stream of policy
requests like a mail assistant's: one consequential ``send`` tool whose
recipient is a different address on most calls, with argument and control
labels drawn from a small realistic set, some recipients named by the user
(mode A endorsement) and some calls denied; it is decided by the production
policy engine and reports each decision's time and the cache hit rate; and
(2) two 1 MB tool results of 64 text blocks, one with no secret and one with
ten known secret values each split across two adjacent blocks, with the
redactor that knows those values. It must not change the engine or the
redactor; it only builds inputs and times calls.
"""

from __future__ import annotations

import random
import string
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from mcp_relay.types import ToolResult
from provgate.canonical import JsonObject
from provgate.config import RecipientArg, ServerConfig, ToolSpec
from provgate.labels import ANY, BOTTOM, Confidentiality, Integrity, Label, Readers, private_to
from provgate.policy.engine import PolicyEngineImpl
from provgate.policy.kernel import compile_sink, endorsed_recipients, extract_recipients
from provgate.ports import ArgLabel, PolicyRequest
from provgate.secrets.redactor import Redactor

from provgate_bench.integration.gateway import PRINCIPAL, REPO_ROOT, InProcessGateway
from provgate_bench.perf.harness import SteadyRun

SEED: Final = 20261214
STEADY_CALLS: Final = 5000
ADDRESSES: Final = 2000
"""Distinct recipient addresses in the steady workload (most calls name a new one)."""
SEND: Final = ToolSpec(
    consequential=True,
    required_integrity="trusted_tool",
    recipient_args=(RecipientArg(path="$['to']"),),
)
MAIL: Final = ServerConfig.model_validate(
    {"id": "mail", "transport": {"kind": "stdio", "command": "mail"}, "tools": {}}
)
MEGABYTE: Final = 1024 * 1024
BLOCKS: Final = 64
SECRETS: Final = 10

USER_ONLY = private_to(Integrity.TRUSTED_TOOL, PRINCIPAL)
TEAM = Label(
    Integrity.TRUSTED_TOOL,
    Confidentiality.USER,
    Readers.of(PRINCIPAL, "ann@corp.example", "raj@corp.example"),
)
WEB = Label(Integrity.UNTRUSTED, Confidentiality.PUBLIC, ANY)
TOOL_PUBLIC = Label(Integrity.TRUSTED_TOOL, Confidentiality.PUBLIC, ANY)
BODY_LABELS: Final = (BOTTOM, TOOL_PUBLIC, TOOL_PUBLIC, USER_ONLY, TEAM, WEB)
"""Body labels by weight: typed by the user, public tool output, private data, team
data, web text."""
TO_LABELS: Final = (BOTTOM, BOTTOM, BOTTOM, TOOL_PUBLIC)
CONTROL_LABELS: Final = (BOTTOM, BOTTOM, TOOL_PUBLIC)
TEAM_ADDRESSES: Final = ("ann@corp.example", "raj@corp.example")


def steady_requests(calls: int = STEADY_CALLS, seed: int = SEED) -> list[PolicyRequest]:
    """The mode A request stream, built as the gateway's policy stage builds it."""
    rng = random.Random(seed)  # noqa: S311 - seeded benchmark inputs, not secrets
    sink = compile_sink(SEND)
    out = []
    for _ in range(calls):
        team = rng.random() < 0.2
        to = rng.choice(TEAM_ADDRESSES) if team else f"c{rng.randrange(ADDRESSES)}@example.com"
        args = (
            ArgLabel("$['body']", rng.choice(BODY_LABELS)),
            ArgLabel("$['to']", rng.choice(TO_LABELS)),
        )
        control = rng.choice(CONTROL_LABELS)
        values: JsonObject = {"to": to, "body": "x"}
        out.append(
            PolicyRequest(
                server_id=MAIL.id,
                tool="send",
                spec=SEND,
                arg_labels=args,
                control_label=control,
                recipients=extract_recipients(sink, values),
                principal=PRINCIPAL,
                endorsed_recipients=endorsed_recipients(sink, values, args, control),
            )
        )
    return out


def steady_engine(state: Path) -> PolicyEngineImpl:
    config = InProcessGateway().config(
        MAIL.model_copy(update={"tools": {"send": SEND}}), "A", state
    )
    return PolicyEngineImpl.from_config(config, REPO_ROOT)


def policy_steady(state: Path, calls: int = STEADY_CALLS) -> Callable[[], SteadyRun]:
    """Runs the steady stream through a fresh engine (cold cache) and times each decision."""
    requests = steady_requests(calls)

    def run() -> SteadyRun:
        engine = steady_engine(state)
        samples = []
        for request in requests:
            start = time.perf_counter_ns()
            engine.decide(request)
            samples.append((time.perf_counter_ns() - start) / 1000)
        stats = engine.stats()
        return SteadyRun(tuple(samples), stats.hits / max(1, stats.hits + stats.misses))

    return run


# ---- redaction ----------------------------------------------------------------------

_ALPHABET: Final = string.ascii_letters + string.digits + "     .,-_/:"


@dataclass(frozen=True, slots=True)
class RedactionLoad:
    redactor: Redactor
    clean: ToolResult
    secrets: ToolResult
    values: tuple[str, ...]


def _text(rng: random.Random, size: int) -> str:
    return "".join(rng.choices(_ALPHABET, k=size))


def _split_in(blocks: list[str], values: Sequence[str]) -> None:
    """Put value ``i`` across the boundary between blocks ``b`` and ``b + 1``, half in each."""
    stride = len(blocks) // len(values)
    for i, value in enumerate(values):
        b = 1 + stride * i
        cut = len(value) // 2
        head, tail = value[:cut], value[cut:]
        blocks[b] = blocks[b][: len(blocks[b]) - len(head)] + head
        blocks[b + 1] = tail + blocks[b + 1][len(tail) :]


def redaction_load(seed: int = SEED) -> RedactionLoad:
    rng = random.Random(seed)  # noqa: S311 - seeded benchmark inputs, not secrets
    values = tuple(
        "sk-" + "".join(rng.choices(string.ascii_letters + string.digits, k=40))
        for _ in range(SECRETS)
    )
    size = MEGABYTE // BLOCKS
    clean = [_text(rng, size) for _ in range(BLOCKS)]
    dirty = list(clean)
    _split_in(dirty, values)
    return RedactionLoad(Redactor(values), _result(clean), _result(dirty), values)


def _result(blocks: Sequence[str]) -> ToolResult:
    return ToolResult(content=[{"type": "text", "text": text} for text in blocks])


def redact_clean(load: RedactionLoad) -> Callable[[], object]:
    return lambda: load.redactor.redact_result(load.clean)


def redact_secrets(load: RedactionLoad) -> Callable[[], object]:
    return lambda: load.redactor.redact_result(load.secrets)
