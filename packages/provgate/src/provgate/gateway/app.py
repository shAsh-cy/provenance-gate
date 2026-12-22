"""The gateway: interceptors, HTTP hardening and operator routes, composed.

Responsibility: build, once at startup, every stage of the interceptor chain
and every HTTP piece from the config and injected collaborators, and hand
them to the relay. Interceptor order, from outermost to innermost:

1. ``PinGate``: an unpinned or changed tool never reaches policy or upstream,
   an upstream list older than ``pin_ttl`` is refreshed before a call is
   forwarded, and clients are listed the approved definitions only (I7).
2. ``PolicyStage``: decides with labels from before this call's result, asks
   for approvals, adds decision and context ids to the result.
3. ``LabellingStage``: labels the (already redacted) result, restricts with
   upstream labels (I10), encodes our labels, updates the mode B context.
4. ``RedactionStage``: innermost, so no secret value passes any other stage
   (I9) and the labelling stage sees the redacted paths.

This module must not construct relay transports or any concrete WS2 service:
the wiring passes them in.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from functools import cached_property
from typing import Protocol

from mcp_relay.interceptor import Interceptor
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.routing import BaseRoute
from starlette.types import Scope

from provgate.codecs.agent_framework import AgentFrameworkCodec
from provgate.codecs.base import LabelCodec
from provgate.codecs.fides import FidesCodec
from provgate.codecs.sep1913 import Sep1913Reader
from provgate.config import GatewayConfig
from provgate.gateway.contexts import ContextStore
from provgate.gateway.events import EventBus
from provgate.gateway.expiry import ExpiryWatch
from provgate.gateway.http_guard import (
    DEFAULT_ORIGINS,
    BearerAuth,
    BodyLimits,
    Cors,
    HostOriginGuard,
    TokenVerifier,
    allowed_hosts,
    context_id_from_scope,
)
from provgate.gateway.labelling import LabellingStage, RedactionStage
from provgate.gateway.ledger import LabelLedger
from provgate.gateway.modes import ControlLabels, ModeA, ModeB
from provgate.gateway.operator_api import ContextControl, HelloInfo, OperatorApi
from provgate.gateway.pingate import PinFreshness, PinGate
from provgate.gateway.policy_stage import PolicyStage
from provgate.gateway.recipients import RecipientTable, endorsement
from provgate.gateway.recorder import Recorder
from provgate.gateway.resethint import ResetHint
from provgate.gateway.seams import CallHasher, IdentitySource, IdSource
from provgate.gateway.upstream_labels import MetaReader, UpstreamLabels
from provgate.labelers.registry import LabelerRegistry
from provgate.labels import BOTTOM
from provgate.ports import (
    ApprovalBroker,
    AuditSink,
    Clock,
    Labeler,
    PinStore,
    PolicyEngine,
)
from provgate.secrets.redactor import Redactor

logger = logging.getLogger(__name__)

STDIO_PREFIX = "stdio:"


class StdioRelay(Protocol):
    async def serve_stdio(self) -> None: ...


class HttpRelay(Protocol):
    def http_app(
        self, *, routes: Sequence[BaseRoute], middleware: Sequence[Middleware]
    ) -> Starlette: ...


def _control(
    config: GatewayConfig, contexts: ContextStore, codecs: Sequence[LabelCodec]
) -> ControlLabels:
    """Mode A reads request labels with the FIDES codec among ``codecs``."""
    if config.mode == "A":
        fides = next((c for c in codecs if c.name == FidesCodec.name), None)
        return ModeA(fides if fides is not None else FidesCodec())
    return ModeB(contexts)


class Gateway:
    """Everything is injected; nothing here opens a file, socket or process."""

    def __init__(
        self,
        config: GatewayConfig,
        *,
        policy: PolicyEngine,
        approvals: ApprovalBroker,
        pins: PinStore,
        audit: AuditSink,
        identities: IdentitySource,
        call_hasher: CallHasher,
        redactor: Redactor,
        tokens: TokenVerifier,
        labelers: Mapping[str, Labeler],
        clock: Clock,
        ids: IdSource,
        events: EventBus,
        version: str,
        codecs: Sequence[LabelCodec] = (),
        ledger: LabelLedger | None = None,
    ) -> None:
        """``codecs`` read and write labels in ``_meta``; empty means FIDES and Agent
        Framework, the production pair. Tests and the perf harness pass their own.
        ``ledger`` keeps mode B labels over a restart; None keeps them in memory."""
        label_codecs = tuple(codecs) or (FidesCodec(), AgentFrameworkCodec())
        self.config = config
        self.events = events
        self.recorder = Recorder(audit, events, redactor)
        self._expiry = ExpiryWatch(approvals, self.recorder)
        self.pin_gate = PinGate(
            pins,
            identities,
            self.recorder,
            ids,
            redactor,
            freshness=PinFreshness(clock, config.pin_ttl_seconds),
        )
        self.registry = LabelerRegistry.compile(config, labelers, self.pin_gate)
        self.contexts = ContextStore(
            config.contexts.max_contexts, config.contexts.ttl_seconds, clock, ledger=ledger
        )
        self.context_control = ContextControl(self.contexts, self.recorder)
        self._ids = ids
        control = _control(config, self.contexts, label_codecs)
        recipients = RecipientTable.compile(config)
        self._stages: list[Interceptor] = [
            self.pin_gate,
            PolicyStage(
                registry=self.registry,
                recipients=recipients,
                control=control,
                policy=policy,
                approvals=approvals,
                expiry=self._expiry,
                hasher=call_hasher,
                recorder=self.recorder,
                ids=ids,
                principal=config.principal,
                control_source="pc" if config.mode == "A" else "context",
                endorsement=endorsement(config, recipients),
                hint=ResetHint(self.contexts) if config.mode == "B" else None,
            ),
            LabellingStage(
                registry=self.registry,
                pins=self.pin_gate,
                trusting_servers=frozenset(s.id for s in config.servers if s.trust_labels),
                upstream=UpstreamLabels(
                    [MetaReader(codec) for codec in label_codecs],
                    [Sep1913Reader()],
                ),
                encoders=label_codecs,
                control=control,
                recorder=self.recorder,
            ),
            RedactionStage(redactor),
        ]
        self.operator_api = OperatorApi(
            bus=events,
            approvals=approvals,
            expiry=self._expiry,
            contexts=self.context_control,
            recorder=self.recorder,
            redactor=redactor,
            hello=HelloInfo(version, config.mode, tuple(s.id for s in config.servers)),
        )
        self._tokens = tokens

    @cached_property
    def stdio_context_id(self) -> str:
        """A new stdio context. It starts with the labels of the sessions that did not
        end cleanly: its client may be theirs and hold what they read (ADR 0079). Not
        asked for over HTTP, where there is no such session."""
        context_id = STDIO_PREFIX + self._ids.new_id()
        self.contexts.begin(STDIO_PREFIX, context_id)
        return context_id

    def interceptors(self) -> list[Interceptor]:
        return list(self._stages)

    def routes(self) -> list[BaseRoute]:
        return self.operator_api.routes()

    def middleware(self) -> list[Middleware]:
        http = self.config.http
        origins = http.allowed_origins or DEFAULT_ORIGINS
        return [
            Middleware(HostOriginGuard, hosts=allowed_hosts(http.host, http.port), origins=origins),
            Middleware(Cors, origins=origins),
            Middleware(BearerAuth, tokens=self._tokens),
            Middleware(BodyLimits, max_body=http.max_body_bytes, max_depth=http.max_json_depth),
        ]

    def http_context_id(self, scope: Scope) -> str:
        """Context resolver for HTTP requests: the authenticated client."""
        return context_id_from_scope(scope)

    def http_app(self, relay: HttpRelay) -> Starlette:
        return relay.http_app(routes=self.routes(), middleware=self.middleware())

    async def serve_stdio(self, relay: StdioRelay) -> None:
        """Serve until the client closes stdin, which ends its context (ADR 0008). A
        gateway that stops any other way leaves the context to the next one. A session
        that called no tool, such as one that only looks at the list, says nothing about
        the client that is to come back, so what it inherited stays for the next."""
        if self.contexts.label(self.stdio_context_id) != BOTTOM:
            logger.warning(
                "an earlier stdio session did not end cleanly, so this one is treated as if it "
                "had read the same, and so is each new one until such a session that called a "
                "tool is closed normally; `provgate context reset %s` clears it",
                self.stdio_context_id,
            )
        await relay.serve_stdio()
        if self.pin_gate.called:
            self.contexts.reset(self.stdio_context_id)
        self.contexts.leave(self.stdio_context_id)

    def close(self) -> None:
        self._expiry.close()
        self.events.close()
