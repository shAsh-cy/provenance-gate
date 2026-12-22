# 0020: Bearer tokens carry a scope: mcp or operator

- Status: accepted
- Date: 2026-12-04

## Context

The HTTP endpoint serves two kinds of caller. MCP clients (agents) call tools; the operator reads `GET /events`, resolves approvals and resets mode B contexts. The original specification asks for "token required" on all of these without distinguishing them. With one kind of token, an agent's token could `POST /approvals/{id}/approve` for its own denied call, or `POST /contexts/{id}/reset` to clear its own taint. A prompt-injected agent that can reach localhost (for example through a fetch tool) would need only its own token to undo the controls that stopped it.

## Decision

Each token has a scope fixed at issue time: `mcp` (default) or `operator` (`provgate client add NAME --operator`). `BearerAuth` requires `operator` on `/events`, `/approvals` and `/contexts`, and `mcp` everywhere else; a token of the wrong scope gets 403 `wrong_token_scope`. The scope is stored in the token record next to the HMAC.

## Consequences

The web app's Live view needs an operator token. An operator token cannot call tools, so a leaked operator token does not give tool access, and a leaked agent token does not give approval power. Tested in `test_http.py::test_token_required_and_scoped`.

## Differs from the original specification?

Yes, in detail: the specification says "token required" for the operator routes; we require a token of the operator scope.
