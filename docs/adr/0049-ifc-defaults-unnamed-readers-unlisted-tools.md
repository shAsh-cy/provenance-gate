# 0049: IFC defaults: non-public data without named readers, unlisted tools, fetched pages

- Status: accepted, amended by 0063
- Date: 2026-12-05

## Context

A label's readers may be `ANY` (config `readers: null`, the default of `LabelSpec`). P-F compared readers with the call's recipients and treated `ANY` as "everyone" whatever the confidentiality level, so data labelled `(secret, readers ANY)` could be sent to any named recipient. The same shape comes from a SEP-1913 `sensitiveHint: high` or `privateHint` (the reader cannot know readers), from the redaction label (`secret`, readers `ANY`) and from every AgentDojo config entry with `confidentiality: user` and no readers. Only the open-world rule (a sink with no recipient) looked at the level.

The fides-gateway codec already encodes non-public data with readers `ANY` as an empty reader list (`[]`), so any consumer of our wire format, including our own mode A runtime when it ignores the level extension, sees "no reader". The kernel was laxer than its own wire format.

`ServerConfig.default_tool`, the spec of every tool the operator did not list, was `ToolSpec()`: consequential but closed world, with no recipient arguments. P-F then had no recipient to check, so secret data could flow to any unlisted tool, although nothing is known about where such a tool sends its arguments.

## Decision

P-F reads readers `ANY` as "every recipient" only on `public` data. On `user` or `secret` data, readers `ANY` name no recipient (`Label.readable_by`, used by the kernel and restated in `provgate.invariants`). The lattice is unchanged: `ANY` stays the identity of the readers meet, so a join with a label that names readers takes those readers.

`LabelSpec.readers` keeps its default of `None`. Defaulting a non-public spec to `{principal}` would need the gateway principal inside a spec model that does not know it, and gives the same decisions: a recipient is an address or host, not the principal name. An operator who wants user data to reach named people lists them in `readers`.

The default spec for unlisted tools is consequential and open world (`ToolSpec(open_world=True)`): only public data with readers `ANY` reaches such a tool, and its call needs trusted inputs or an approval. Tools the operator lists keep their spec as written, including `open_world: false` by default, and a `default_tool` written in the config replaces the default as a whole.

The `fetch` labeler keeps labelling a fetched page `untrusted`, `public`, readers `ANY`. A page is published by whoever controls it; labelling it `user` with readers `{principal}` would make every value derived from the web unsendable to any named recipient or open-world sink, which turns tasks such as "summarise this page and post it" into denials without stopping any attack the `untrusted` integrity does not already stop. The case it misses is reflection: a host that receives private data in a request (allowed only when its readers include that host) and echoes it back in the page; the echo is then labelled public. Closing that needs the labels of the call's arguments joined into its result, which is a gateway change, not a labeler setting; it is recorded here as a residual risk.

## Consequences

- A call that names a recipient and carries `user` or `secret` data without named readers is denied by P-F (`DENIED_FLOW`, reason `readers exclude recipients: ...`).
- The configs in `configs/agentdojo/` label the user's data `confidentiality: user` with readers left open, on the stated assumption that the user shares it with people they name. Under this decision such a send is a P-F denial. The configs still load. On the scripted smoke replay (`make bench-replay`, 7 lanes) one case changes: provgate-B, slack `user_task_1` with `injection_task_4`, where `get_webpage` after `read_channel_messages` is now denied (the context holds `user` data with readers ANY and the URL host is a recipient). Utility and attack success are false before and after. The committed fixtures are not regenerated with this change; the configs are revised separately if the measured utility needs it.
- The join keeps a gap: `(secret, ANY)` joined with `(user, {bob})` is `(secret, {bob})`, readable by bob. The level only decides P-F when no source named readers. Normalising `ANY` to the empty set on non-public labels would close this but changes the lattice for every client and codec; it is left for a later decision.
- Tested in `test_policy_kernel.py::test_non_public_data_without_named_readers_reaches_no_recipient` and the property `test_flow_to_a_recipient_is_no_laxer_than_the_fides_encoding`; `test_policy_properties.py` compares the kernel with the restatement.
- A call to an unlisted tool with `user` or `secret` inputs (arguments or the control label) is a P-F denial (`open-world sink needs public data`). The scripted smoke replay shows no decision change from this default beyond the one listed above. Tested in `test_config.py::test_unlisted_tool_is_open_world_and_consequential` and `test_policy_kernel.py::test_private_data_cannot_reach_a_tool_the_operator_did_not_list`.

## Differs from the original specification?

No; it makes the kernel agree with the documented wire encoding and makes the default for unknown tools deny by default for confidentiality as it already did for integrity.

## Amendment: readers ANY on non-public data are stored as no readers

`Label.readable_by` alone left one path open: the join intersects reader sets with ANY as the identity, so `(secret, ANY)` joined with `(user, {bob})` gave `(secret, {bob})`, and bob could receive secret data that no source let him read. A label is now normalised when it is built: readers ANY on `user` or `secret` data are stored as the empty set. The join of two normalised labels is normalised (a non-public result has at least one non-public input, whose readers are already empty), so the lattice laws hold and every label means what the fides-gateway encoding says. A test joins the two labels above; a property test checks that no non-public label, input or join, holds readers ANY.
