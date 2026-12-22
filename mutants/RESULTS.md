# Mutant results

Written by `mutants/run.py` (`make mutants`). Each patch is applied to a clean
worktree of HEAD and the general suite runs with `pytest packages -m "not e2e" -x`
at the `check` Hypothesis profile (200 examples). Seconds are wall-clock time per
mutant on the build machine, including worktree setup.

| Id | Mutant | Status | Earliest failing test | Tests run | Seconds |
|---|---|---|---|---|---|
| 01 | join-max-integrity | caught | `packages/provgate/tests/test_adversarial.py::test_mode_b_sink_is_refused_after_an_injected_read[post_message]` | 148 | 86 |
| 02 | readers-join-union | caught | `packages/provgate/tests/test_gateway_props.py::test_i10_restrict_never_raises_or_widens` | 409 | 207 |
| 03 | if-does-not-raise-pc | caught | `packages/provgate-agent/tests/test_adversarial.py::test_branch_on_a_quarantined_bool_is_refused_by_the_gateway` | 764 | 307 |
| 04 | for-each-ignores-list-label | caught | `packages/provgate-agent/tests/test_interpreter.py::test_for_each_joins_pc_with_the_list_label` | 818 | 249 |
| 05 | quarantine-output-trusted-tool | caught | `packages/provgate-agent/tests/test_adversarial.py::test_branch_on_a_quarantined_bool_is_refused_by_the_gateway` | 764 | 287 |
| 06 | approval-bound-to-tool-name | caught | `packages/provgate/tests/test_approvals_broker.py::test_call_hash_binds_every_component` | 165 | 73 |
| 07 | approval-reusable | caught | `packages/provgate/tests/test_approvals_broker.py::test_approved_call_is_consumed_exactly_once` | 169 | 66 |
| 08 | approval-ttl-ignored | caught | `packages/provgate/tests/test_adversarial.py::test_approval_after_expiry_is_refused_by_the_gateway` | 163 | 70 |
| 09 | fides-keeps-only-root-label | caught | `packages/provgate/tests/test_adversarial.py::test_mode_a_sink_is_refused_with_an_injected_argument[post_message]` | 156 | 69 |
| 10 | upstream-labels-raise-integrity | caught | `packages/provgate/tests/test_adversarial.py::test_forged_trusted_labels_do_not_let_a_later_sink_through` | 162 | 59 |
| 11 | cache-key-omits-readers | caught | `packages/provgate/tests/test_policy_cache_key.py::test_the_decision_is_a_function_of_the_key` | 615 | 235 |
| 12 | mode-b-context-reset-per-request | caught | `packages/provgate/tests/test_adversarial.py::test_mode_b_sink_is_refused_after_an_injected_read[post_message]` | 148 | 51 |
| 13 | pin-compare-tool-name-only | caught | `packages/provgate/tests/test_invariants.py::test_pinned_tools_callable_only_when_unchanged` | 485 | 212 |
| 14 | planner-error-leaks-value | caught | `packages/provgate-agent/tests/test_interpreter.py::test_runtime_faults_carry_a_code_and_a_node_path[body0-PG_PLAN_TYPE_MISMATCH-/body/1/cond]` | 822 | 239 |
| 15 | audit-hash-excludes-prev-hash | caught | `packages/provgate/tests/test_audit_record_clock.py::test_hash_covers_prev_hash` | 177 | 84 |
| 16 | sandbox-skips-landlock-low-abi | caught | `packages/mcp-relay/tests/test_launch.py::test_full_capabilities_exec_with_exactly_the_spec_env` | 30 | 60 |
| 17 | redaction-misses-split-secret | caught | `packages/provgate/tests/test_gateway.py::test_split_secret_is_redacted_and_labelled_secret` | 386 | 214 |
| 18 | undeclared-role-is-content | caught | `packages/provgate/tests/test_adversarial.py::test_mode_a_sink_is_refused_with_an_injected_argument[post_message]` | 156 | 119 |
| 19 | role-check-ignores-pc | caught | `packages/provgate/tests/test_gateway_stages.py::test_the_decision_event_reports_every_stage[send-labels2-trusted_action-content2]` | 682 | 411 |
| 20 | content-exempt-from-readers | caught | `packages/provgate/tests/test_gateway_stages.py::test_the_decision_event_reports_every_stage[send-labels3-permitted_flow-content3]` | 426 | 232 |
| 21 | trusted-read-returns-content | caught | `packages/provgate-bench/tests/test_content_laundering.py::test_written_text_does_not_come_back_as_an_authority_value[mail-body-read-sent]` | 1291 | 634 |
| 22 | result-forgets-its-arguments | caught | `packages/provgate/tests/test_gateway_props.py::test_a_mode_a_result_is_bounded_by_the_labels_of_the_arguments` | 599 | 258 |
| 23 | secret-content-is-exempt | caught | `packages/provgate/tests/test_policy_kernel.py::test_a_secret_content_argument_is_read_by_the_trust_rule[0]` | 1009 | 504 |
| 24 | audit-follows-a-log-without-its-record | caught | `packages/provgate/tests/test_audit_changed.py::test_a_changed_log_never_verifies_again[cut-head-same-pruned-by-other]` | 290 | 181 |

Caught 24 of 24.
