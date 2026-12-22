"""Branches of the kernel, the approval broker and the label code that no other test runs."""

from __future__ import annotations

from mcp_relay.types import ToolCall, ToolResult
from provgate.approvals.broker import RULE_RATE_LIMIT, ApprovalBrokerImpl, canonical_call_hash
from provgate.clock import ManualClock
from provgate.codecs.base import CodecError
from provgate.config import ApprovalConfig, RecipientArg, ToolSpec
from provgate.errors import ErrorCode
from provgate.gateway.upstream_labels import UpstreamLabels
from provgate.jsonpath import ROOT
from provgate.labelmap import LabelMap
from provgate.labels import BOTTOM, UNTRUSTED_PUBLIC, Integrity, private_to
from provgate.policy.kernel import Kernel, compile_sink, endorsed_recipients
from provgate.ports import ArgLabel, Decision, PolicyRequest

ALICE, BOB = "alice@example.com", "bob@example.com"
TOOL = private_to(Integrity.TRUSTED_TOOL, ALICE)


def test_a_recipient_read_from_the_whole_argument_object_is_not_endorsed() -> None:
    """No single argument carries it, so no argument label can vouch for it."""
    typed = (ArgLabel("$['to']", BOTTOM),)
    for path, expected in (("$.to", (BOB,)), ("$", ())):
        sink = compile_sink(ToolSpec(recipient_args=(RecipientArg(path=path),)))
        arguments = {"to": BOB} if path == "$.to" else BOB
        assert endorsed_recipients(sink, arguments, typed, BOTTOM) == expected


def test_the_kernel_reports_the_flow_it_declassified() -> None:
    spec = ToolSpec(recipient_args=(RecipientArg(path="$.to"),))
    arguments = (ArgLabel("$['body']", TOOL), ArgLabel("$['to']", BOTTOM))
    kernel = Kernel("A")
    request = PolicyRequest("mail", "send", spec, arguments, BOTTOM, (BOB,), "user", (BOB,))
    assert kernel.check(request).allowed
    (found,) = kernel.declassifications(request)
    assert found.recipient == BOB
    assert found.inputs == (("arg $['body']", TOOL),)


def test_the_rate_limit_forgets_only_requests_older_than_the_window() -> None:
    clock = ManualClock()
    broker = ApprovalBrokerImpl(clock, ApprovalConfig(per_minute=2))
    denied = Decision(False, "kernel:P-T", ErrorCode.DENIED_TRUSTED_ACTION, ())
    rules = []
    for number, wait in enumerate((0, 30, 31, 1)):
        clock.advance(wait)
        call = ToolCall("mail", "send", {"n": number}, "client:a", str(number))
        held = broker.request(canonical_call_hash(call, (), BOTTOM), call, denied)
        rules.append(held.decision.rule)
    # At 61 s the request of 0 s is out of the window; at 62 s those of 30 and 61 s fill it.
    assert rules == ["kernel:P-T"] * 3 + [RULE_RATE_LIMIT]


def test_the_root_label_is_found_wherever_it_stands() -> None:
    entry = (("body",), UNTRUSTED_PUBLIC)
    assert LabelMap((entry, (ROOT, TOOL))).root == TOOL
    assert LabelMap((entry,)).root == BOTTOM


class _Malformed:
    name = "malformed"

    def read(self, result: ToolResult) -> LabelMap | None:
        raise CodecError("a bad block")


def test_a_trusted_server_with_a_malformed_block_is_read_as_untrusted() -> None:
    upstream = UpstreamLabels([_Malformed()], [])
    own = LabelMap(((ROOT, BOTTOM),))
    found = upstream.trusting(own, ToolResult(content=[]))
    assert found.root.integrity is Integrity.UNTRUSTED
