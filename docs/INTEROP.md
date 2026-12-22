# Label interoperability

How Provenance Gate's labels map to the label conventions other MCP tools use, what is lost in each mapping, and why decoding always picks the most restrictive reading. Code: `packages/provgate/src/provgate/codecs/`. Key names: `packages/provgate/src/provgate/wire.py`.

## Internal model

A label is `(integrity, confidentiality, readers)` (`provgate.labels`):

| Field | Values, low to high |
|---|---|
| integrity | `untrusted` < `trusted_tool` < `trusted_user` (higher is more trusted) |
| confidentiality | `public` < `user` < `secret` (higher is more secret) |
| readers | a set of principal names, or `ANY` |

`a.flows_to(b)` holds when `b` is at least as restrictive as `a`: no higher integrity, no lower confidentiality, readers a subset. Labels combine only through `Label.join` (minimum integrity, maximum confidentiality, intersection of readers). Integrity rises only through a human approval.

A tool result carries a label map: labels keyed by RFC 9535 singular JSONPath into the result's wire shape (`$`, `$['content'][0]`, `$['structuredContent']['messages'][2]['from']`).

Every codec obeys invariant I11: `decode(encode(L))` is at least as restrictive as `L`, and equal on the fields the format can represent. Where a wire value has several internal preimages, the decoder returns the most restrictive one, so a lossy round trip can only over-protect. Property tests: `test_codec_fides.py`, `test_codec_af.py`.

How the gateway uses decoded upstream labels (invariant I10): a server's own labels only restrict the gateway's label (lower integrity, raise confidentiality, shrink readers), unless the server is pinned and its config sets `trust_labels: true`, in which case the fides-gateway and Agent Framework labels replace the gateway's. A label block that is present but malformed lowers the whole result to `untrusted`. Property tests: `test_gateway_props.py`.

## fides-gateway convention (read and write)

`_meta["com.github.ifc/labels"]` maps JSONPath strings to `{"integrity": "trusted" | "untrusted", "confidentiality": [reader, ...]}`, where `["public"]` means anyone (`provgate.codecs.fides`).

| Internal | Wire | Decoded back |
|---|---|---|
| `trusted_user` or `trusted_tool` | `"trusted"` | `trusted_tool`, or the exact integrity our extension names (ADR 0056) |
| `untrusted` | `"untrusted"` | `untrusted` |
| `public`, readers ANY | `["public"]` | `public`, ANY |
| reader set `{a, b}` | `["a", "b"]` | `secret`, `{a, b}` (without our extension) |
| reader set `{a, public}` | `["a", "~public"]` | `secret`, `{a, public}` (without our extension) |
| `user` or `secret`, readers ANY | `[]` | `secret`, no readers (without our extension) |

What is lost to a plain fides-gateway consumer: the difference between `trusted_user` and `trusted_tool` (decoded as the lower `trusted_tool`), and confidentiality levels, which fides-gateway does not have. We carry the exact level, the ANY marker and the exact integrity in our own key `_meta["io.github.shash-cy.provgate/confidentiality"]` (path to `{"level", "any", "integrity"}`). The integrity field refines a `trusted` entry only (to `trusted_user`, or down to `untrusted`) and is ignored on an `untrusted` one, so it never raises what the fides-gateway block says. The ANY marker on a `[]` entry is read only with the level `user` or `secret`; `public` with ANY there decodes as `secret` with no readers, so the extension never makes an entry public to anyone that the block does not mark `["public"]`. A result label from an upstream server is capped at `trusted_tool` even with `trust_labels`, so only the mode A client can name `trusted_user` (ADR 0056); a consumer that ignores it sees non-public data as having no or listed readers, never as public. The policy kernel reads labels the same way: readers ANY on `user` or `secret` data name no recipient (ADR 0049). A bare `public` on the wire always means anyone; a principal named `public`, or any name starting with `~`, is written with one more leading `~` (`~public`), and the decoder removes one, so every label round-trips (I11).

Mode A clients send argument labels in this same convention on the `tools/call` request `_meta`, keyed by paths rooted at the params object (`$['arguments']['to']`).

## Agent Framework `_meta["ifc"]` (read and write)

Source: `agent_framework/security.py` in agent-framework-core 1.26.0. `_label_from_mcp_meta` reads `meta["ifc"]` from the tool result's `_meta` (the MCP client copies the result-level `_meta` onto each content item, `_mcp.py`, `_parse_tool_result_from_mcp`) and requires `integrity` in `IntegrityLabel` (`"trusted"`, `"untrusted"`) and `confidentiality` in `ConfidentialityLabel` (`"public"`, `"private"`, `"user_identity"`); anything else makes it return None and fall back to the client's local label. `_stamp_mcp_content_labels` then combines the server label with the local one (restrict only) unless `trust_server_ifc` is set. One label covers the whole result. `_label_from_mcp_meta` ignores any `metadata`; principals for `user_identity` live in `ContentLabel.metadata` under `PRINCIPAL_METADATA_KEY = "agent_framework.security.principals"` as `[{"tenant_id", "user_id"}]` (`_canonical_principals`), which is the shape `ContentLabel.to_dict` writes.

We write (`provgate.codecs.agent_framework`):

```json
{"ifc": {"integrity": "untrusted", "confidentiality": "user_identity",
         "metadata": {"agent_framework.security.principals": [{"tenant_id": "provgate", "user_id": "alice"}]}}}
```

| Internal (whole-result join) | `integrity` | `confidentiality` | Decoded back |
|---|---|---|---|
| `trusted_user`, `trusted_tool` | `trusted` | | `trusted_tool` |
| `untrusted` | `untrusted` | | `untrusted` |
| `public`, readers ANY | | `public` | `public`, ANY |
| `user` or `secret`, readers ANY | | `private` | `secret`, no readers |
| non-empty reader set | | `user_identity` + principals (tenant `provgate`) | `secret`, the principals as readers |
| empty reader set | | `private` | `secret`, no readers |

What is lost: per-path labels (only the join of the whole result is written), the `trusted_user`/`trusted_tool` difference, and `user` versus `secret`. A principal from another tenant decodes as `tenant/user`, which matches no local recipient. A `user_identity` label without principals decodes with no readers. An Agent Framework client reading our results with the installed `_label_from_mcp_meta` sees `user_identity` without principals, because that function does not read `metadata`.

`test_installed_agent_framework_reads_our_block` in `packages/provgate/tests/test_codec_af.py` feeds our block to the installed reader. It needs opentelemetry-api below 1.46, which the lockfile holds (ADR 0040); with 1.46 `import agent_framework` fails and the test skips. The mapping above was taken from the source.

## SEP-1913 trust and sensitivity annotations (read only, experimental)

SEP-1913 is an open draft MCP proposal. It adds per-item annotations `sensitiveHint` (`low` | `medium` | `high`), `privateHint`, `openWorldHint`, `maliciousActivityHint` (booleans) and `attribution`. We read them from each content block's `annotations` (path `$['content'][i]`) and from a result-level `_meta["annotations"]` object (path `$`) (`provgate.codecs.sep1913`). When the result also has `structuredContent`, the hints of every block are joined into `$`, because `structuredContent` carries the same data and the mode A runtime reads it. Mapping, restrict only:

| Hint | Effect |
|---|---|
| `openWorldHint: true` or `maliciousActivityHint: true` | integrity `untrusted` |
| `sensitiveHint: "medium"` | confidentiality at least `user` |
| `sensitiveHint: "high"` | confidentiality `secret` |
| `privateHint: true` | confidentiality at least `user` |
| `sensitiveHint: "low"`, `attribution`, other keys | no effect |

Hints are never authoritative, even for a server with `trust_labels`, because a hint cannot express a raise. We write no SEP-1913 annotations: the draft may change, and the gateway removes the result-level `_meta["annotations"]` it interpreted before forwarding.

## Provenance Gate keys

All under the namespace `io.github.shash-cy.provgate` (`wire.NS`):

| Key | Where | Meaning |
|---|---|---|
| `io.github.shash-cy.provgate/confidentiality` | result and mode A request `_meta` | exact level and ANY marker per fides path |
| `io.github.shash-cy.provgate/pc` | mode A request `_meta` | the interpreter's `pc` label, `{"integrity", "confidentiality", "readers"}` |
| `io.github.shash-cy.provgate/approval` | request `_meta` | an approval id for this exact call |
| `io.github.shash-cy.provgate/decision` | result `_meta` | the decision id (also in the audit log and the event stream) |
| `io.github.shash-cy.provgate/context` | result `_meta` | the context the call ran in |
| `io.github.shash-cy.provgate/policy` | reserved | |
| `io.github.shash-cy.provgate/error` | denied result `_meta` | a fixed error code from `provgate.errors.ErrorCode` |
| `io.github.shash-cy.provgate/approval-request` | denied result `_meta` | the approval id to wait for |
| `io.github.shash-cy.provgate/approval-used` | forwarded result `_meta` | the id of the approval the gateway used up for this call; the mode A runtime raises labels for an approved call only when this is the approval it sent |
| `io.github.shash-cy.provgate/approval-auto-denied` | denied result `_meta` | the id of an approval request that `approvals.auto_deny` refused at once (benchmark configs); it cannot be approved |
| `io.github.shash-cy.provgate/relay-error` | relay error result `_meta` | a fixed code from `mcp_relay.errors` for an error the relay returns itself (unknown tool, upstream unavailable); the same code starts the result text |

The gateway removes every key in this namespace from upstream results and from requests before they go upstream, so an upstream server cannot forge a decision id, a context or an approval request.
