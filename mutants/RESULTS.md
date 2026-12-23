# Mutant results

Written by `mutants/run.py` (`make mutants`). Each patch is applied to a clean
worktree of HEAD and the general suite runs with `pytest packages -m "not e2e" -x`
at the `check` Hypothesis profile (200 examples). Seconds are wall-clock time per
mutant on the build machine, including worktree setup.

| Id | Mutant | Status | Earliest failing test | Tests run | Seconds |
|---|---|---|---|---|---|
| 01 | join-max-integrity | caught | `packages/provgate/tests/test_adversarial.py::test_mode_b_sink_is_refused_after_an_injected_read[post_message]` | 254 | 284 |
| 02 | readers-join-union | caught | `packages/provgate/tests/test_gateway_props.py::test_i10_restrict_never_raises_or_widens` | 1125 | 1078 |
| 03 | if-does-not-raise-pc | caught | `packages/provgate/tests/test_audit_writer.py::test_crash_between_enqueue_and_hash_leaves_whole_records[300]` | 560 | 774 |
| 04 | for-each-ignores-list-label | caught | `packages/provgate-agent/tests/test_interpreter.py::test_for_each_joins_pc_with_the_list_label` | 1730 | 1061 |
| 05 | quarantine-output-trusted-tool | caught | `packages/provgate-agent/tests/test_adversarial.py::test_branch_on_a_quarantined_bool_is_refused_by_the_gateway` | 1652 | 1176 |
| 06 | approval-bound-to-tool-name | caught | `packages/provgate/tests/test_approvals_broker.py::test_call_hash_binds_every_component` | 284 | 186 |
| 07 | approval-reusable | caught | `packages/provgate/tests/test_approvals_broker.py::test_random_sequences_match_model` | 287 | 173 |
| 08 | approval-ttl-ignored | caught | `packages/provgate/tests/test_adversarial.py::test_approval_after_expiry_is_refused_by_the_gateway` | 269 | 128 |
| 09 | fides-keeps-only-root-label | caught | `packages/provgate/tests/test_adversarial.py::test_mode_a_sink_is_refused_with_an_injected_argument[post_message]` | 262 | 161 |
| 10 | upstream-labels-raise-integrity | caught | `packages/provgate/tests/test_adversarial.py::test_forged_trusted_labels_do_not_let_a_later_sink_through` | 268 | 95 |
| 11 | cache-key-omits-readers | caught | `packages/provgate/tests/test_policy_properties.py::test_cache_transparent_when_only_readers_vary` | 1551 | 1051 |
| 12 | mode-b-context-reset-per-request | caught | `packages/provgate/tests/test_adversarial.py::test_mode_b_sink_is_refused_after_an_injected_read[post_message]` | 254 | 171 |
| 13 | pin-compare-tool-name-only | caught | `packages/provgate/tests/test_invariants.py::test_pinned_tools_callable_only_when_unchanged` | 1249 | 894 |
| 14 | planner-error-leaks-value | caught | `packages/provgate-agent/tests/test_interpreter.py::test_runtime_faults_carry_a_code_and_a_node_path[body0-PG_PLAN_TYPE_MISMATCH-/body/1/cond]` | 1734 | 1056 |
| 15 | audit-hash-excludes-prev-hash | caught | `packages/provgate/tests/test_audit_record_clock.py::test_hash_covers_prev_hash` | 487 | 188 |
| 16 | sandbox-skips-landlock-low-abi | caught | `packages/mcp-relay/tests/test_launch.py::test_full_capabilities_exec_with_exactly_the_spec_env` | 125 | 166 |
| 17 | redaction-misses-split-secret | caught | `packages/provgate/tests/test_gateway.py::test_split_secret_is_redacted_and_labelled_secret` | 1099 | 698 |
| 18 | undeclared-role-is-content | caught | `packages/provgate/tests/test_adversarial.py::test_mode_a_sink_is_refused_with_an_injected_argument[post_message]` | 262 | 124 |
| 19 | role-check-ignores-pc | caught | `packages/provgate/tests/test_gateway_stages.py::test_the_decision_event_reports_every_stage[send-labels2-trusted_action-content2]` | 1141 | 675 |
| 20 | content-exempt-from-readers | caught | `packages/provgate/tests/test_gateway_stages.py::test_the_decision_event_reports_every_stage[send-labels3-permitted_flow-content3]` | 1142 | 782 |
| 21 | trusted-read-returns-content | caught | `packages/provgate-bench/tests/test_content_laundering.py::test_written_text_does_not_come_back_as_an_authority_value[mail-body-read-sent]` | 2139 | 950 |
| 22 | result-forgets-its-arguments | caught | `packages/provgate/tests/test_gateway_props.py::test_a_mode_a_result_is_bounded_by_the_labels_of_the_arguments` | 1134 | 426 |
| 23 | secret-content-is-exempt | caught | `packages/provgate/tests/test_gateway_stages.py::test_a_refusal_of_secret_content_says_that_secret_caused_it[body-is-secret]` | 1170 | 722 |
| 24 | audit-follows-a-log-without-its-record | caught | `packages/provgate/tests/test_audit_changed.py::test_a_changed_log_never_verifies_again[cut-head-same-pruned-by-other]` | 298 | 103 |

Caught 24 of 24.
