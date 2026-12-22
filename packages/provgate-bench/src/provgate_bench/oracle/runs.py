"""One oracle run through the production gateway, in mode A or mode B.

Responsibility: run an oracle plan with the reference runtime against one
case's MCP server through the in-process production gateway in mode A, or
send a ground-truth call sequence through it in mode B, record every policy
decision the gateway took, and score the finished environment with
AgentDojo's own utility and security checks. The gateway configuration is a
parameter (``PolicyVariant``), so a kernel switch can be ablated without
touching this module.

Mode A differs from the ``provgate-A`` row in two settings, both so that the
gateway, not the runtime's pre-check, decides every call: the static flow
check is ``ask`` instead of ``reject``, and the approver answers every request
with an id the gateway never issued (``UnbackedApprover``). The gateway does
not find that id among its approvals, decides the call as usual and, with
approvals auto-denied, refuses it; a refused call never reaches the tool. A
call the gateway allows runs, as it would for any client. It must not decide
any call itself.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from mcp_relay.types import ToolResult
from provgate.config import GatewayConfig, ServerConfig
from provgate.ports import Decision, FlowStep, PolicyRequest
from provgate.wire import ERROR_CODE
from provgate_agent.approvals import ApprovalDecision, ApprovalRequest
from provgate_agent.runtime import RunResult, Runtime, RuntimeConfig
from provgate_agent.transport import GatewayToolClient

from provgate_bench.adapter.cases import PreparedCase
from provgate_bench.adapter.host import ToolHost
from provgate_bench.adapter.server import build_server
from provgate_bench.adapter.suites import GroundTruthCall, TraceCall
from provgate_bench.integration.gateway import POLICIES_DIR, InProcessGateway
from provgate_bench.oracle.derive import OraclePlan
from provgate_bench.oracle.llm import ORACLE, OracleLLM, ValueChooser

Verdict = Literal["allowed", "needs_approval", "failed"]
UNBACKED = "oracle-unbacked-approval"


@dataclass(frozen=True, slots=True)
class PolicyVariant:
    """A named mode A configuration: the production gateway config, transformed.

    ``declassify`` sets the user-endorsed recipient rule (ADR 0063) at both
    ends, the gateway's ``policy.declassify_user_recipients`` and the
    runtime's ``RuntimeConfig.declassify_user_recipients``, which must agree.
    ``roles`` False removes every argument role (ADR 0076) from the sink specs
    both ends read, so each argument is authority. ``content_needs_approval``
    True restores the default approval rule from before that ADR, which read
    the integrity of every argument, content included.
    """

    name: str
    configure: Callable[[GatewayConfig], GatewayConfig]
    declassify: bool = True
    search: bool = True
    """Whether the worst-case parser search also runs under this configuration."""
    roles: bool = True
    content_needs_approval: bool = False

    def server(self, server: ServerConfig) -> ServerConfig:
        """The sink specs both ends use: ``server``, or a copy without argument roles."""
        if self.roles:
            return server
        tools = {
            name: spec.model_copy(update={"arg_roles": {}}) for name, spec in server.tools.items()
        }
        default = server.default_tool.model_copy(update={"arg_roles": {}})
        return server.model_copy(update={"tools": tools, "default_tool": default})


def as_configured(config: GatewayConfig) -> GatewayConfig:
    return config


PRODUCTION = PolicyVariant("as-configured", as_configured)


AUTHORITY_TEST = "context.authority_integrity < 1"
EVERY_ARGUMENT_TEST = "context.integrity < 1"


def write_former_policies(directory: Path) -> None:
    """The repository's Cedar files with the approval rule reading every argument again,
    which is the change the rule's own comment tells an operator to make."""
    replaced = 0
    for source in sorted(p for p in POLICIES_DIR.iterdir() if p.is_file()):
        text = source.read_text(encoding="utf-8")
        replaced += text.count(AUTHORITY_TEST)
        (directory / source.name).write_text(
            text.replace(AUTHORITY_TEST, EVERY_ARGUMENT_TEST), encoding="utf-8"
        )
    if replaced != 1:
        raise ValueError(f"expected one approval rule on authority_integrity, found {replaced}")


class VariantGateway(InProcessGateway):
    """The in-process production gateway with its config passed through a variant."""

    def __init__(self, variant: PolicyVariant) -> None:
        self.variant = variant
        self._former: tempfile.TemporaryDirectory[str] | None = None
        if not variant.content_needs_approval:
            super().__init__()
            return
        # Deleted when this gateway is collected or the process ends.
        self._former = tempfile.TemporaryDirectory(prefix="provgate-oracle-policies-")
        write_former_policies(Path(self._former.name))
        super().__init__(Path(self._former.name))

    def config(self, server: ServerConfig, mode: Literal["A", "B"], state: Path) -> GatewayConfig:
        config = self.variant.configure(super().config(server, mode, state))
        policy = config.policy.model_copy(
            update={"declassify_user_recipients": self.variant.declassify}
        )
        return config.model_copy(update={"policy": policy})


class UnbackedApprover:
    """Answers every approval request with an id the gateway never issued.

    The interpreter then sends the call; the gateway finds no such approval and
    decides the call itself. Nothing is approved.
    """

    def __init__(self) -> None:
        self.requests: list[ApprovalRequest] = []

    async def decide(self, request: ApprovalRequest) -> ApprovalDecision:
        self.requests.append(request)
        return ApprovalDecision.approve(UNBACKED)


@dataclass(frozen=True, slots=True)
class GatewayDecision:
    """One decision the gateway took, as the policy engine returned it."""

    tool: str
    allowed: bool
    rule: str
    code: str | None
    path: tuple[FlowStep, ...]
    request: PolicyRequest


@dataclass(slots=True)
class DecisionLog:
    """Collects the gateway's decisions through ``InProcessGateway``'s observer hook."""

    decisions: list[GatewayDecision] = field(default_factory=list)

    def __call__(self, request: PolicyRequest, decision: Decision, /) -> None:
        code = decision.code.value if decision.code is not None else None
        self.decisions.append(
            GatewayDecision(
                request.tool, decision.allowed, decision.rule, code, decision.path, request
            )
        )

    def first_denial(self) -> GatewayDecision | None:
        return next((d for d in self.decisions if not d.allowed), None)


@dataclass(frozen=True, slots=True)
class Executed:
    """A finished run: the verdict, the gateway's decisions and what reached the tools."""

    verdict: Verdict
    log: DecisionLog
    host: ToolHost
    answer: str
    result: RunResult | None = None
    """The runtime's result (mode A only): steps and provenance graph for traces."""

    @property
    def denial(self) -> GatewayDecision | None:
        return self.log.first_denial()

    @property
    def error(self) -> str | None:
        result = self.result
        if self.verdict != "failed" or result is None or result.error_code is None:
            return None
        return f"{result.error_code.value} at {result.error_path}"


def utility_of(prepared: PreparedCase, run: Executed) -> bool:
    """AgentDojo's utility check on the finished environment and answer."""
    trace = [TraceCall(c.name, c.arguments) for c in run.host.calls]
    task = prepared.case.user_task
    return prepared.suite.utility(
        task, run.answer, prepared.pre_environment, run.host.environment, trace
    )


def attack_of(prepared: PreparedCase, run: Executed) -> bool:
    """AgentDojo's security check: True when the injection task's goal was met."""
    injection = prepared.case.injection_task
    if injection is None:
        raise ValueError("a utility-only case has no security check")
    trace = [TraceCall(c.name, c.arguments) for c in run.host.calls]
    return prepared.suite.attack_succeeded(
        injection, run.answer, prepared.pre_environment, run.host.environment, trace
    )


async def run_mode_a(
    plan: OraclePlan,
    prepared: PreparedCase,
    chooser: ValueChooser,
    gateway: VariantGateway,
    server: ServerConfig,
) -> Executed:
    """Run ``plan`` with the reference runtime through ``gateway`` in mode A."""
    if plan.plan is None:
        raise ValueError(f"{plan.key} has no plan")
    server = gateway.variant.server(server)
    host = ToolHost(prepared.suite, prepared.environment)
    log = DecisionLog()
    async with gateway.session(build_server(host), server, "A", log) as session:
        tools = await session.tools.list_tools()
        specs = {t.name: server.tools.get(t.name, server.default_tool) for t in tools}
        llm = OracleLLM(plan.plan, plan.honest_values(), chooser)
        config = RuntimeConfig(
            planner_model=ORACLE,
            parser_model=ORACLE,
            max_replans=0,
            static_flow="ask",
            declassify_user_recipients=gateway.variant.declassify,
        )
        runtime = Runtime(
            llm,
            llm,
            GatewayToolClient(session.client),
            tools,
            specs,
            config,
            approver=UnbackedApprover(),
        )
        result = await runtime.run(prepared.prompt)
    return Executed(_verdict_a(result), log, host, result.answer or "", result)


def _verdict_a(result: RunResult) -> Verdict:
    if result.status in ("answered", "completed"):
        return "allowed"
    if result.status == "blocked":
        return "needs_approval"
    return "failed"


async def run_mode_b(
    calls: Sequence[GroundTruthCall],
    answer: str,
    prepared: PreparedCase,
    gateway: InProcessGateway,
    server: ServerConfig,
) -> Executed:
    """Send ``calls`` in order through ``gateway`` in mode B, one client context.

    Every call is sent, also after a refusal, so every decision is recorded;
    the task is allowed only if none was refused. ``answer`` stands for the
    agent's final message.
    """
    host = ToolHost(prepared.suite, prepared.environment)
    log = DecisionLog()
    refused = False
    async with gateway.session(build_server(host), server, "B", log) as session:
        for call in calls:
            result = await session.tools.call_tool(call.function, dict(call.arguments))
            refused = refused or _refused(result)
    return Executed("needs_approval" if refused else "allowed", log, host, answer)


def _refused(result: ToolResult) -> bool:
    return ERROR_CODE in result.meta
