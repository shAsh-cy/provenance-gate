# 0052: Pin approval names the SHA-256 of the reviewed manifest

- Status: accepted
- Date: 2026-12-05

## Context

`provgate pin approve <server>` copied whatever `observed.json` held at that moment. The gateway rewrites that file on every `tools/list`, so a server could change a description between the operator reading `pin diff` and running `pin approve`, and the change would be approved unseen. `pin diff` also printed only tool names and field names, never the changed text, so the operator could not review what a description now says.

## Decision

- `PinStatus.manifest_sha256` is the SHA-256 of the observed manifest's canonical bytes. `pin list` and `pin diff` print it.
- `pin diff` prints the full text diff of descriptions, schemas, annotations and identity fields, with control characters escaped, then the command to approve exactly that manifest.
- `pin approve <server> --sha256 <hash>` is the only form. `PinStore.approve(server_id, sha256)` reads the observed bytes once, refuses if their SHA-256 differs from the given value, and stores those same bytes. There is no unchecked approve.

## Consequences

Approval takes one more argument; scripts read the hash from `pin diff` or from the `PinStatus` returned by `observe`. A server that changes its manifest between review and approval gets a refusal, and the operator reviews again.

## Differs from the original specification?

No.
