# 0021: Mode A requests with a missing or malformed pc are untrusted

- Status: accepted
- Date: 2026-12-04

## Context

In mode A the gateway trusts the argument labels and `pc` the client sends, because the reference runtime is inside the TCB. Unlabelled arguments default to the control label (`pc`). The original specification does not say what happens when `pc` itself is missing. Defaulting it to `trusted_user` (the bottom label) would let any label-unaware client that is pointed at a mode A gateway, by mistake or on purpose, pass every P-T check.

## Decision

A missing or malformed `pc` is `untrusted`, public, readers ANY. A malformed argument label block labels every argument and the control label TOP. Both cases end in a denial for any consequential call that requires integrity.

## Consequences

A misconfigured client is blocked, never trusted. The reference runtime must send `pc` on every call, including top-level ones (where it is the bottom label). Tested in `test_gateway.py::test_mode_a_missing_or_bad_pc_is_untrusted` and `test_mode_a_malformed_label_block_is_top`.

## Differs from the original specification?

No; it fills a gap.
