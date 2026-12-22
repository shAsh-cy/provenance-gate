# 0040: Constrain opentelemetry-api below 1.46 for Agent Framework

- Status: accepted
- Date: 2026-12-04

## Context

`agent-framework-core` 1.26.0 (the FIDES baseline) fails at import time with opentelemetry-api 1.46.0: `agent_framework/observability.py` calls `get_logger("agent_framework", version_info)` and 1.46 accepts one positional argument (`TypeError: get_logger() takes 1 positional argument but 2 were given`). Checked in a scratch environment: 1.40.0, 1.44.0 and 1.45.0 import cleanly.

## Decision

Add `constraint-dependencies = ["opentelemetry-api<1.46", "opentelemetry-sdk<1.46"]` to the workspace root. The lock resolves opentelemetry-api 1.45.3. Nothing else in the workspace requires 1.46.

## Consequences

The FIDES baseline runs in the main environment. This tightens a transitive bound; no pin is loosened. Remove the constraint when Agent Framework fixes the call.

## Differs from the original specification?

No. The specification forbids loosening a pin to make a baseline install; this narrows one.
