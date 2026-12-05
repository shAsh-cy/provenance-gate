"""The soak harness over the production gateway: every decision is the expected one."""

from __future__ import annotations

from itertools import islice

import pytest
from mcp_relay.types import ToolResult
from provgate import wire
from provgate.errors import ErrorCode
from provgate_bench.integration.soak_gateway import classify, soak_harness
from provgate_bench.soak import SoakConfig, workload

pytestmark = pytest.mark.slow


async def test_each_workload_call_gets_its_expected_decision() -> None:
    config = SoakConfig(segment_bytes=4096, keep_segments=2, seed=7)
    calls = list(islice(workload(config), 400))
    async with soak_harness(config) as harness:
        decisions = [await harness.call(call) for call in calls]
        audit = await harness.verify_audit()
    assert decisions == [call.expect for call in calls]
    assert {"allowed", "denied", "approval"} <= set(decisions)
    assert audit.ok, audit.detail
    assert audit.segments >= 2


def test_decisions_are_read_from_the_exact_code() -> None:
    ok = ToolResult(content=[], meta={wire.DECISION_ID: "d"})
    no_id = ToolResult(content=[])
    policy = ToolResult.error("x", "y", {wire.ERROR_CODE: ErrorCode.DENIED_POLICY.value})
    flow = ToolResult.error("x", "y", {wire.ERROR_CODE: ErrorCode.DENIED_FLOW.value})
    approval = ToolResult.error(
        "x", "y", {wire.ERROR_CODE: ErrorCode.APPROVAL_REQUIRED.value, wire.APPROVAL_REQUEST: "a"}
    )
    upstream = ToolResult.error("x", "upstream failed")
    assert [classify(r) for r in (ok, policy, approval)] == ["allowed", "denied", "approval"]
    assert classify(no_id) == "unexpected:"
    assert classify(flow) == f"unexpected:{ErrorCode.DENIED_FLOW.value}"
    assert classify(upstream) == "unexpected:None"
