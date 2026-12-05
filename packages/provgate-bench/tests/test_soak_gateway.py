"""The soak harness over the production gateway: every decision is the expected one."""

from __future__ import annotations

from itertools import islice

import pytest
from provgate_bench.integration.soak_gateway import soak_harness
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
