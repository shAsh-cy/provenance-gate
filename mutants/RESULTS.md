# Mutant results

Written by `mutants/run.py` (`make mutants`). Each patch is applied to a clean
worktree of HEAD and the general suite runs with `pytest packages -m "not e2e" -x`
at the `check` Hypothesis profile (200 examples). Seconds are wall-clock time per
mutant on the build machine, including worktree setup.

| Id | Mutant | Status | Earliest failing test | Tests run | Seconds |
|---|---|---|---|---|---|
| 01 | join-max-integrity | caught | `packages/provgate/tests/test_codec_fides.py::test_fixture_decodes[dotted_keys]` | 40 | 35 |
| 02 | readers-join-union | caught | `packages/provgate/tests/test_invariants.py::test_joins_along_a_path_never_raise_integrity_or_widen_readers` | 57 | 43 |
| 06 | approval-bound-to-tool-name | caught | `packages/provgate/tests/test_approvals_broker.py::test_call_hash_binds_every_component` | 8 | 23 |
| 07 | approval-reusable | caught | `packages/provgate/tests/test_approvals_broker.py::test_approved_call_is_consumed_exactly_once` | 11 | 17 |
| 08 | approval-ttl-ignored | caught | `packages/provgate/tests/test_approvals_broker.py::test_random_sequences_match_model` | 10 | 16 |
| 09 | fides-keeps-only-root-label | caught | `packages/provgate/tests/test_codec_fides.py::test_fixture_decodes[nested]` | 39 | 44 |
| 11 | cache-key-omits-readers | caught | `packages/provgate/tests/test_policy_kernel.py::test_varying_only_readers_changes_a_cached_decision` | 142 | 76 |
| 13 | pin-compare-tool-name-only | caught | `packages/provgate/tests/test_invariants.py::test_pinned_tools_callable_only_when_unchanged` | 66 | 75 |
| 15 | audit-hash-excludes-prev-hash | caught | `packages/provgate/tests/test_audit_record_clock.py::test_hash_covers_prev_hash` | 18 | 21 |

Caught 9 of 9.
