# 0056: The fides-gateway extension carries the exact integrity

- Status: accepted
- Date: 2026-12-06

## Context

The fides-gateway wire format has two integrity values, `trusted` and `untrusted`. `trusted_user` and `trusted_tool` both encoded as `trusted`, which decoded as `trusted_tool`. Mode A sends argument labels in this format, so an argument the runtime labelled `trusted_user` (a literal from the user's request) reached the gateway as `trusted_tool`. A sink whose required integrity is `trusted_user` (one in `configs/agentdojo/banking.yaml`) therefore denied every mode A call, while the runtime's pre-check, which reads the labels before encoding, allowed it. The property test `test_runtime_pre_check_agrees_with_the_gateway_kernel` found the disagreement at the full Hypothesis profile (5,000 examples) in the fresh-clone gate; at 200 examples it had not.

## Decision

Our extension key (`io.github.shash-cy.provgate/confidentiality`) gains an `integrity` field with the exact level. On decode it refines a `trusted` entry: it may name `trusted_user` or lower the entry to `untrusted`; on an `untrusted` entry it is ignored, so the extension never raises what the fides-gateway block says. A malformed field is ignored and the entry decodes as before.

Because a decoder can now produce `trusted_user`, the labelling stage caps the authoritative map of a server pinned with `trust_labels` at `trusted_tool`. A server reports on its own data; only the user, through the mode A client, can make data `trusted_user`. The operator's own spec labels are not capped.

## Consequences

- Mode A arguments keep `trusted_user` across the wire, and the runtime's pre-check and the gateway decide alike.
- A fides-gateway consumer that ignores the extension still decodes `trusted` as `trusted_tool`, the lower reading.
- Tested in `test_codec_fides.py` (round trip of both trusted levels, the extension never raising `untrusted`, lowering a `trusted` entry, malformed values ignored) and `test_gateway_props.py::test_no_upstream_label_reaches_trusted_user`.

## Amended (2026-12-14): the ANY marker cannot make an entry with no reader public

A review found that the extension could lower what the fides block says about readers: `confidentiality: []` with the extension `{"level": "public", "any": true}` decoded as `public`, readers ANY, so a block that names no reader read as data anyone may receive. The encoder writes public data with readers ANY as `["public"]`, and uses `[]` with the ANY marker only for `user` and `secret` data. The decoder now reads the ANY marker on a `[]` entry only with a level above `public`; with `public` the extension contradicts the block and the entry decodes as the block alone reads it, `secret` with no reader, the more restrictive of the two readings. Every label the encoder writes round-trips as before. Test: `test_codec_fides.py::test_extension_cannot_make_an_entry_with_no_reader_public_to_anyone`.

## Differs from the original specification?

No.
