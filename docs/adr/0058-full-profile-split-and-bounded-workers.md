# 0058: Full-profile split, crash tests run once, bounded workers

- Status: accepted
- Date: 2026-12-14

## Context

`test-full` ran `pytest packages -m "not e2e"` in one process at 5,000 examples per property: 87 minutes in fresh-clone run 2, and stopped by the host for low memory in run 3. `audit-crash` then ran the four audit crash tests again at 5,000 examples (35 to 50 minutes). Measured per package on this machine at commit `9c9dc27`, one process per package, no xdist, load average 8 to 14 from other projects (`/usr/bin/time -v`):

| Package | Wall time | Peak RSS | Slowest property |
|---|---|---|---|
| mcp-relay | 0:41 | 197 MB | 10 s |
| provgate | 84:24 | 492 MB | `test_keyed_interleavings_with_crashes_verify_against_the_anchor` 1,497 s, `test_random_interleavings_with_crashes_verify` 722 s |
| provgate-agent | 28:39 | 353 MB | `test_i5_no_tool_result_byte_reaches_the_planner` 500 s |
| provgate-bench | 20:51 | 296 MB | `test_spend_never_exceeds_the_enforced_limit` 979 s |

No single process grew past 500 MB, and the Hypothesis database was already off in every profile. What was large was time, not memory per process: the two audit crash properties and the quota property took 53 of the 135 minutes, and the two crash properties ran a second time in `audit-crash`. All three spend their time creating files and syncing them (provgate used 1,684 s of CPU in 84 minutes of wall time). The memory stop in run 3 is not reproduced by these numbers; one process over the whole workspace, with other projects using the rest of the 11 GB, is the likely cause.

## Decision

1. `test-full` runs one package per process with `-k "not crash"`; `audit-crash` runs `pytest packages -k crash`. Together they run every non-e2e test once, at the full profile, instead of the crash tests twice.
2. Both, and `test-cov` in `make check`, use pytest-xdist with `--dist worksteal` and a worker count from `scripts/workers.py`: MemAvailable from `/proc/meminfo` less a 2 GB reserve, divided by 1 GB a worker (twice the largest measured peak), at most 3 and at most the CPU count.
3. In the full profile three properties run 1,000 examples instead of 5,000. Each is outside the label kernel, the interpreter and the runtime-to-gateway boundary, which keep 5,000:
   - `test_audit_writer.py::test_random_interleavings_with_crashes_verify`
   - `test_audit_writer.py::test_keyed_interleavings_with_crashes_verify_against_the_anchor`
   - `test_quota.py::test_spend_never_exceeds_the_enforced_limit`
   The list lives in the root `conftest.py` (`FULL_REDUCED`), which applies it at collection; `scripts/property_counts.py` prints every property with its count per profile from the same function, and a scripts test fails if a listed property is renamed or another property drops below 5,000.

## Consequences

- After the change, at load average 27 to 31 (other projects; not a quiet machine), 3 workers: mcp-relay 0:36, provgate 24:01, provgate-agent 35:05, provgate-bench 5:01 (`test-full` 65 min), `audit-crash` 13:17. Largest process 464 MB; the summed RSS of all test processes peaked at 1,165 MB.
- `make check` took 34 min with `test-cov` in one process per package (load average about 40) and 15.8 min with 3 workers (load average about 30). Branch coverage per package is the same to two decimals (83.24%, 97.97%, 97.66%, 96.08%).
- The audit crash properties and the quota property search a fifth of the space they did. The audit chain invariant (I8) is also checked by the non-property tests in `test_audit_writer.py` and by the 60 s soak, and the crash properties still run 1,000 examples in every `make full`.
- The relay sandbox probe forks inside xdist workers, which are multi-threaded; Python warns that this may deadlock. No deadlock was seen; if one appears, the probe tests need a spawn start method or a non-xdist run.
- Wall time now depends on the slowest property per package (`test_i5` and `test_i2_i3` in provgate-agent), not on the sum.

## Differs from the original specification?

Partly. Section 16 asks for Hypothesis at 5,000 examples in `make full`; three properties outside the kernel, interpreter and gateway boundary run 1,000.
