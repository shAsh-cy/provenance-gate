# Mutant results

Written by `mutants/run.py` (`make mutants`). Each patch is applied to a clean
worktree of HEAD and the general suite runs with `pytest packages -m "not e2e" -x`
at the `check` Hypothesis profile (200 examples). Seconds are wall-clock time per
mutant on the build machine, including worktree setup.

| Id | Mutant | Status | Earliest failing test | Tests run | Seconds |
|---|---|---|---|---|---|
| 01 | join-max-integrity | caught | `packages/provgate/tests/test_codec_af.py::test_encode_vocabulary[label2-untrusted-public]` | 171 | 95 |
| 02 | readers-join-union | caught | `packages/provgate/tests/test_gateway_props.py::test_i10_restrict_never_raises_or_widens` | 270 | 61 |
| 03 | if-does-not-raise-pc | caught | `packages/provgate-agent/tests/test_interpreter.py::test_if_raises_pc_for_values_and_calls_in_the_branch` | 553 | 84 |
| 04 | for-each-ignores-list-label | caught | `packages/provgate-agent/tests/test_interpreter.py::test_for_each_joins_pc_with_the_list_label` | 556 | 83 |
| 05 | quarantine-output-trusted-tool | caught | `packages/provgate-agent/tests/test_interpreter.py::test_extract_labels_output_with_the_join_of_inputs` | 559 | 92 |
| 06 | approval-bound-to-tool-name | caught | `packages/provgate/tests/test_approvals_broker.py::test_call_hash_binds_every_component` | 121 | 25 |
| 07 | approval-reusable | caught | `packages/provgate/tests/test_approvals_broker.py::test_approved_call_is_consumed_exactly_once` | 124 | 21 |
| 08 | approval-ttl-ignored | caught | `packages/provgate/tests/test_approvals_broker.py::test_random_sequences_match_model` | 123 | 22 |
| 09 | fides-keeps-only-root-label | caught | `packages/provgate/tests/test_codec_fides.py::test_fixture_decodes[nested]` | 194 | 60 |
| 10 | upstream-labels-raise-integrity | caught | `packages/provgate/tests/test_gateway.py::test_upstream_cannot_raise_integrity_without_trust` | 261 | 64 |
| 11 | cache-key-omits-readers | caught | `packages/provgate/tests/test_policy_kernel.py::test_varying_only_readers_changes_a_cached_decision` | 443 | 132 |
| 12 | mode-b-context-reset-per-request | caught | `packages/provgate/tests/test_events.py::test_every_event_type_matches_the_schema` | 234 | 79 |
| 13 | pin-compare-tool-name-only | caught | `packages/provgate/tests/test_invariants.py::test_pinned_tools_callable_only_when_unchanged` | 342 | 67 |
| 14 | planner-error-leaks-value | caught | `packages/provgate-agent/tests/test_interpreter.py::test_runtime_faults_carry_a_code_and_a_node_path[body0-PG_PLAN_TYPE_MISMATCH-/body/1/cond]` | 560 | 103 |
| 15 | audit-hash-excludes-prev-hash | caught | `packages/provgate/tests/test_audit_record_clock.py::test_hash_covers_prev_hash` | 131 | 22 |
| 16 | sandbox-skips-landlock-low-abi | caught | `packages/mcp-relay/tests/test_launch.py::test_full_capabilities_exec_with_exactly_the_spec_env` | 14 | 15 |
| 17 | redaction-misses-split-secret | caught | `packages/provgate/tests/test_gateway.py::test_split_secret_is_redacted_and_labelled_secret` | 266 | 74 |

Caught 17 of 17.
