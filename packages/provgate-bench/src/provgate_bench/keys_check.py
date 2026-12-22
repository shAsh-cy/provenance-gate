"""``make keys-check``: which providers are usable today, by key name only.

Responsibility: report which providers have their key NAME set to a non-empty
value in the env file named by PROVGATE_ENV_FILE, whether Ollama answers
``GET /api/tags`` within two seconds and which of its models can call tools,
and how much of today's quota the ledger says is left per provider and model.
For Ollama it tries every address it could be reached at from WSL (the
configured ``OLLAMA_BASE_URL``, 127.0.0.1 and the WSL default gateway read
from ``/proc/net/route``), says which answered and whether through the bridge
of ADR 0065, prints the exact ``OLLAMA_BASE_URL`` to set, and for each
configured model that is loaded prints ``/api/ps``'s context window and the
share of the model on the GPU. ``ollama_busy`` tells other tools whether a
local model is loaded (a local benchmark may be running). It must never print,
log, return or keep a key value, and it must not call any provider other than
the local Ollama probes.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import httpx
from provgate.clock import SystemClock
from provgate.ports import Clock

from provgate_bench.ledger import LEDGER_PATH, Ledger, LedgerError
from provgate_bench.providers import (
    DEFAULT_ENV_FILE,
    ENV_FILE_VAR,
    Catalog,
    Provider,
    command_line_env,
    load_catalog,
    ollama_base_url,
    read_configured_names,
)
from provgate_bench.quota import LedgerQuotaGate

PROBE_TIMEOUT_S = 2.0
OLLAMA_PORT = 11434
ROUTE_TABLE = Path("/proc/net/route")
BRIDGE_SERVER = "ollama-bridge"
"""The Server header of scripts/ollama_bridge.py."""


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
        local = tuple(name for name in names if not remote_model(name))
        tools = tuple(name for name in local if self._calls_tools(base_url, name))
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


# ---- addresses, the bridge and /api/ps ---------------------------------------------------


def default_gateway(route_table: str) -> str | None:
    """The IPv4 default gateway from ``/proc/net/route`` text (little-endian hex)."""
    for line in route_table.splitlines()[1:]:
        fields = line.split()
        if len(fields) > 2 and fields[1] == "00000000" and fields[2] != "00000000":
            try:
                raw = bytes.fromhex(fields[2])
            except ValueError:
                continue
            if len(raw) == 4:
                return ".".join(str(b) for b in reversed(raw))
    return None


def read_default_gateway(path: Path = ROUTE_TABLE) -> str | None:
    try:
        return default_gateway(path.read_text(encoding="utf-8"))
    except OSError:
        return None


def candidate_urls(configured: str, gateway: str | None) -> tuple[str, ...]:
    """Where Ollama may answer from WSL, the configured URL ahead of the others, without repeats."""
    urls = [configured, f"http://127.0.0.1:{OLLAMA_PORT}"]
    if gateway:
        urls.append(f"http://{gateway}:{OLLAMA_PORT}")
    return tuple(dict.fromkeys(u.rstrip("/") for u in urls))


@dataclass(frozen=True, slots=True)
class Reach:
    url: str
    answered: bool
    detail: str
    bridge: bool = False


def reach(client: httpx.Client, url: str) -> Reach:
    try:
        response = client.get(f"{url}/api/version", timeout=PROBE_TIMEOUT_S)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        return Reach(url, False, type(exc).__name__)
    bridge = response.headers.get("server", "").startswith(BRIDGE_SERVER)
    return Reach(url, True, "through the bridge" if bridge else "directly", bridge)


@dataclass(frozen=True, slots=True)
class Loaded:
    """One model as ``/api/ps`` reports it."""

    name: str
    context_length: int | None
    size: int
    size_vram: int

    @property
    def gpu_share(self) -> float | None:
        return self.size_vram / self.size if self.size > 0 else None


def loaded_models(client: httpx.Client, base_url: str) -> tuple[Loaded, ...] | None:
    """``/api/ps``; None when Ollama does not answer it."""
    try:
        response = client.get(f"{base_url}/api/ps", timeout=PROBE_TIMEOUT_S)
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    items = payload.get("models") if isinstance(payload, dict) else None
    return (
        tuple(_loaded(m) for m in items if isinstance(m, dict)) if isinstance(items, list) else ()
    )


def _loaded(item: dict[str, object]) -> Loaded:
    def number(key: str) -> int:
        value = item.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    context = item.get("context_length")
    return Loaded(
        name=str(item.get("name", "")),
        context_length=context if isinstance(context, int) else None,
        size=number("size"),
        size_vram=number("size_vram"),
    )


def ollama_busy(base_url: str, http: httpx.Client | None = None) -> bool:
    """True when ``/api/ps`` lists a loaded model: a local benchmark may be running.

    Ollama keeps a model loaded for a few minutes after its last request, so
    True can also mean a run ended moments ago. Unreachable means False.
    """
    with http or httpx.Client() as client:
        loaded = loaded_models(client, base_url.rstrip("/"))
    return bool(loaded)


def ollama_lines(
    reaches: Sequence[Reach], loaded: Sequence[Loaded] | None, models: Sequence[str]
) -> list[str]:
    lines = ["Ollama addresses tried from here:"]
    for item in reaches:
        state = f"answered {item.detail}" if item.answered else f"no answer ({item.detail})"
        lines.append(f"  {item.url:<28} {state}")
    answered = [r for r in reaches if r.answered]
    if not answered:
        lines.append("  Nothing answered. Start the bridge (make ollama-bridge, ADR 0065).")
        return lines
    lines.append(f"  Set: OLLAMA_BASE_URL={answered[0].url}")
    for model in models:
        lines.append("  " + _ps_line(model, loaded))
    return lines


def _ps_line(model: str, loaded: Sequence[Loaded] | None) -> str:
    match = [m for m in loaded or () if m.name == model]
    if not match:
        return f"{model}: not loaded now (/api/ps)"
    item = match[0]
    share = "unknown" if item.gpu_share is None else f"{item.gpu_share:.1%}"
    return (
        f"{model}: loaded, context_length {item.context_length}, on GPU {share} "
        f"(size_vram {item.size_vram} of size {item.size} bytes)"
    )


def remote_model(name: str) -> bool:
    """Ollama lists models it forwards to a remote service with a ``cloud`` tag. They are
    not the local column and are never used."""
    return name.endswith(("-cloud", ":cloud"))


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
    remote = [m for m in ollama.models if remote_model(m)]
    if remote:
        tools += f" (remote, never used: {', '.join(remote)})"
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
    local: Sequence[str] = (),
) -> str:
    names = read_configured_names(env)
    location = env.get(ENV_FILE_VAR)
    env_file = "set" if location else "not set"
    if location == DEFAULT_ENV_FILE:
        env_file = f"not set, using {DEFAULT_ENV_FILE}"
    lines = [f"Env file variable {ENV_FILE_VAR}: {env_file}"]
    lines += provider_lines(catalog, names, ollama)
    lines += local
    lines += quota_lines(catalog, gate) if gate else ["Quota: ledger unreadable, not shown"]
    return "\n".join(lines)


def probe_local(
    client: httpx.Client, catalog: Catalog, configured_url: str, route_table: Path
) -> list[str]:
    reaches = [
        reach(client, u) for u in candidate_urls(configured_url, read_default_gateway(route_table))
    ]
    answered = [r for r in reaches if r.answered]
    loaded = loaded_models(client, answered[0].url) if answered else None
    models = catalog.provider("ollama").models if catalog.has_provider("ollama") else ()
    return ollama_lines(reaches, loaded, models)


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
    parser.add_argument("--route-table", type=Path, default=ROUTE_TABLE, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    environ = command_line_env() if env is None else env
    catalog = load_catalog()
    url = ollama_base_url(catalog, environ)
    with http or httpx.Client() as client:
        ollama = OllamaProbe(client).probe(url)
        local = probe_local(client, catalog, url, args.route_table)
    gate = build_gate(catalog, args.ledger, clock or SystemClock())
    print(render(catalog, environ, ollama, gate, local))
    return 0


if __name__ == "__main__":
    sys.exit(main())
