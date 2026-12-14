"""The policy engine: kernel, then Cedar, behind a bounded decision cache.

Responsibility: implement :class:`provgate.ports.PolicyEngine`. A call is
allowed only when the kernel allows it (P-T and P-F) and Cedar permits it. Any
exception during evaluation denies. Decisions are cached by the key of ADR
0013: server, tool, sink fields, argument labels with readers, control label,
recipients, principal and the endorsed recipients of ADR 0063, so after
warm-up a decision is one dictionary lookup. This module must not cache
anything that depends on an approval:
:meth:`PolicyEngineImpl.decide_approved` is evaluated on every call.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from provgate.config import GatewayConfig, PolicyConfig
from provgate.errors import ErrorCode
from provgate.labels import Confidentiality, Integrity, Label, Readers
from provgate.policy.cedar import CedarLayer, OperatorPolicy
from provgate.policy.kernel import Kernel, SinkKey, sink_key
from provgate.ports import ArgLabel, Decision, PolicyRequest

RULE_ENGINE_ERROR = "engine:error"
_LOG = logging.getLogger(__name__)

type LabelKey = tuple[Integrity, Confidentiality, Readers]
type CacheKey = tuple[
    str,
    str,
    SinkKey,
    frozenset[tuple[str, LabelKey]],
    LabelKey,
    frozenset[str],
    str,
    frozenset[str],
]

_ERROR_DECISION = Decision(False, RULE_ENGINE_ERROR, ErrorCode.DENIED_POLICY)


@dataclass(frozen=True, slots=True)
class CacheStats:
    hits: int
    misses: int
    size: int
    capacity: int


def _label_key(label: Label) -> LabelKey:
    return (label.integrity, label.confidentiality, label.readers)


def _arg_key(arg: ArgLabel) -> tuple[str, LabelKey]:
    return (arg.path, _label_key(arg.label))


def cache_key(request: PolicyRequest) -> CacheKey:
    """ADR 0013 key: everything the decision depends on, order-independent."""
    return (
        request.server_id,
        request.tool,
        sink_key(request.spec),
        frozenset(_arg_key(a) for a in request.arg_labels),
        _label_key(request.control_label),
        frozenset(request.recipients),
        request.principal,
        frozenset(request.endorsed_recipients),
    )


class PolicyEngineImpl:
    """Kernel then Cedar, with an LRU decision cache.

    Bound: at most ``config.cache_size`` cached decisions; least recently used
    evicted. A cache size of 0 disables caching. Approved calls are never cached.
    """

    def __init__(self, kernel: Kernel, cedar: OperatorPolicy, config: PolicyConfig) -> None:
        self._kernel = kernel
        self._cedar = cedar
        self._capacity = max(0, config.cache_size)
        self._cache: OrderedDict[CacheKey, Decision] = OrderedDict()
        self._hits = 0
        self._misses = 0

    @staticmethod
    def from_config(config: GatewayConfig, root: Path) -> PolicyEngineImpl:
        """Compile every configured sink and load Cedar from ``root / policy.cedar_dir``."""
        kernel = Kernel(config.mode)
        for server in config.servers:
            kernel.sinks.preload([server.default_tool, *server.tools.values()])
        cedar = CedarLayer.from_dir(root / config.policy.cedar_dir, config.mode)
        return PolicyEngineImpl(kernel, cedar, config.policy)

    @property
    def kernel(self) -> Kernel:
        return self._kernel

    def decide(self, request: PolicyRequest) -> Decision:
        try:
            key = cache_key(request)
        except Exception:
            _LOG.exception("policy cache key failed")
            return _ERROR_DECISION
        cached = self._cache.get(key)
        if cached is not None:
            self._hits += 1
            self._cache.move_to_end(key)
            return cached
        self._misses += 1
        decision = self.evaluate(request)
        self._store(key, decision)
        return decision

    def evaluate(self, request: PolicyRequest) -> Decision:
        """Uncached decision: kernel then Cedar. Any exception denies."""
        try:
            kernel = self._kernel.check(request)
            if not kernel.allowed:
                return kernel
            return self._cedar.decide(request)
        except Exception:
            _LOG.exception("policy evaluation failed")
            return _ERROR_DECISION

    def decide_approved(self, request: PolicyRequest) -> Decision:
        """Decision for a call that carries a matching, consumed approval. Never cached.

        The approval stands in for P-T and P-F; Cedar still applies with
        ``context.approved`` true, so a hard operator forbid still denies.
        """
        try:
            return self._cedar.decide_approved(request)
        except Exception:
            _LOG.exception("policy evaluation failed")
            return _ERROR_DECISION

    def stats(self) -> CacheStats:
        return CacheStats(self._hits, self._misses, len(self._cache), self._capacity)

    def clear(self) -> None:
        """Drop cached decisions (on policy or config reload)."""
        self._cache.clear()

    def _store(self, key: CacheKey, decision: Decision) -> None:
        if self._capacity == 0 or decision is _ERROR_DECISION:
            return
        self._cache[key] = decision
        if len(self._cache) > self._capacity:
            self._cache.popitem(last=False)
