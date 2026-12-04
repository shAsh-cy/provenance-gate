"""``make keys-check``: which providers are usable today, by key name only.

Responsibility: report which providers have their key NAME set to a non-empty
value in the env file named by PROVGATE_ENV_FILE, whether Ollama answers
``GET /api/tags`` within two seconds and which of its models can call tools,
and how much of today's quota the ledger says is left per provider and model.
It must never print, log, return or keep a key value, and it must not call
any provider other than the local Ollama probe.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import httpx
from provgate.clock import SystemClock
from provgate.ports import Clock

from provgate_bench.ledger import LEDGER_PATH, Ledger, LedgerError
from provgate_bench.providers import (
    ENV_FILE_VAR,
    Catalog,
    Provider,
    load_catalog,
    ollama_base_url,
    read_configured_names,
)
from provgate_bench.quota import LedgerQuotaGate

PROBE_TIMEOUT_S = 2.0


@dataclass(frozen=True, slots=True)
class OllamaStatus:
    url: str
    reachable: bool
    detail: str
    models: tuple[str, ...] = ()
    tool_models: tuple[str, ...] = ()

    def usable_model(self, preferred: Sequence[str]) -> str | None:
        """A preferred tool-calling model if installed, else any listed tool-calling one."""
        for name in preferred:
            if name in self.tool_models:
                return name
        return self.tool_models[0] if self.tool_models else None


class OllamaProbe:
    """Asks Ollama for its models and their capabilities. The HTTP client is injected."""

    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    def probe(self, base_url: str) -> OllamaStatus:
        try:
            response = self._client.get(f"{base_url}/api/tags", timeout=PROBE_TIMEOUT_S)
            response.raise_for_status()
            names = _model_names(response.json())
        except (httpx.HTTPError, ValueError) as exc:
            return OllamaStatus(base_url, reachable=False, detail=type(exc).__name__)
        tools = tuple(name for name in names if self._calls_tools(base_url, name))
        return OllamaStatus(base_url, True, f"{len(names)} models", names, tools)

    def _calls_tools(self, base_url: str, name: str) -> bool:
        try:
            response = self._client.post(
                f"{base_url}/api/show", json={"model": name}, timeout=PROBE_TIMEOUT_S
            )
            response.raise_for_status()
            capabilities = response.json().get("capabilities", [])
        except (httpx.HTTPError, ValueError, AttributeError):
            return False
        return isinstance(capabilities, list) and "tools" in capabilities


def _model_names(payload: object) -> tuple[str, ...]:
    if not isinstance(payload, dict) or not isinstance(payload.get("models"), list):
        raise ValueError("unexpected /api/tags shape")
    names = [m.get("name") for m in payload["models"] if isinstance(m, dict)]
    return tuple(sorted(n for n in names if isinstance(n, str)))


def configured(provider: Provider, names: frozenset[str]) -> bool:
    return provider.needs_key() and provider.key_env in names


def provider_lines(catalog: Catalog, names: frozenset[str], ollama: OllamaStatus) -> list[str]:
    lines = ["Providers (key names only, values are never read out):"]
    for provider in catalog.providers:
        if provider.kind == "local":
            state = _ollama_state(ollama, provider)
            lines.append(f"  {provider.name:<11} {'(no key)':<20} {state}")
            continue
        state = "configured" if configured(provider, names) else "not configured (empty or absent)"
        if provider.use == "none":
            state += ", not used"
        lines.append(f"  {provider.name:<11} {provider.key_env:<20} {state}")
    return lines


def _ollama_state(ollama: OllamaStatus, provider: Provider) -> str:
    if not ollama.reachable:
        return f"not reachable at {ollama.url} ({ollama.detail})"
    usable = ollama.usable_model(provider.models)
    tools = ", ".join(ollama.tool_models) or "none"
    return f"reachable at {ollama.url}; tool-calling models: {tools}; would use: {usable or 'none'}"


def quota_lines(catalog: Catalog, gate: LedgerQuotaGate) -> list[str]:
    lines = ["Quota left today (enforced limit = floor(published limit x margin)):"]
    for provider in catalog.providers:
        if provider.kind != "cloud" or provider.use == "none":
            continue
        for model in provider.models:
            left = gate.remaining(provider.name, model)
            requests = "no limit" if left.requests is None else str(left.requests)
            tokens = "no limit" if left.tokens is None else str(left.tokens)
            flag = ", marked exhausted" if left.exhausted else ""
            lines.append(
                f"  {provider.name}/{model}: requests {requests}, tokens {tokens} "
                f"(quota day {left.day}, {provider.reset}){flag}"
            )
    return lines


def render(
    catalog: Catalog,
    env: Mapping[str, str],
    ollama: OllamaStatus,
    gate: LedgerQuotaGate | None,
) -> str:
    names = read_configured_names(env)
    env_file = "set" if env.get(ENV_FILE_VAR) else "not set"
    lines = [f"Env file variable {ENV_FILE_VAR}: {env_file}"]
    lines += provider_lines(catalog, names, ollama)
    lines += quota_lines(catalog, gate) if gate else ["Quota: ledger unreadable, not shown"]
    return "\n".join(lines)


def build_gate(catalog: Catalog, ledger_path: Path, clock: Clock) -> LedgerQuotaGate | None:
    try:
        ledger = Ledger(ledger_path, catalog, clock)
    except LedgerError:
        return None
    return LedgerQuotaGate(ledger, catalog, clock)


def main(
    argv: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
    http: httpx.Client | None = None,
    clock: Clock | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m provgate_bench.keys_check")
    parser.add_argument("--ledger", type=Path, default=LEDGER_PATH)
    args = parser.parse_args(argv)
    environ = dict(os.environ) if env is None else env
    catalog = load_catalog()
    with http or httpx.Client() as client:
        ollama = OllamaProbe(client).probe(ollama_base_url(catalog, environ))
    gate = build_gate(catalog, args.ledger, clock or SystemClock())
    print(render(catalog, environ, ollama, gate))
    return 0


if __name__ == "__main__":
    sys.exit(main())
