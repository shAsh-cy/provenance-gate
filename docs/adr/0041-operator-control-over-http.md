# 0041: Operator control of a running gateway goes over its HTTP routes

- Status: accepted
- Date: 2026-12-04

## Context

Approvals and mode B context labels live in the memory of the gateway process. The CLI (`provgate approvals ...`, `provgate context reset`) runs as a separate process. When the gateway serves MCP over stdio, the stdio pipe belongs to the MCP client, so there is no channel from the CLI into that process.

## Decision

- The gateway always serves its operator routes (`/events`, `/approvals`, `/approvals/{id}/approve|deny`, `/contexts/{id}/reset`) on `http.host:http.port`, also when MCP is served on stdio. With `--http`, they share the app with `/mcp`.
- The same middleware applies in both cases: loopback bind, Host and Origin checks, bearer tokens with the `operator` scope (ADR 0020), body limits.
- The CLI reaches them with the operator token in the `PROVGATE_TOKEN` environment variable. It never takes a token on argv.
- When the operator port is taken (two stdio gateways with one config), the gateway still serves stdio and prints one line on stderr saying operator control is unavailable. It does not choose another port silently.

Pins, client tokens and the audit log are files under `state_dir`, so `pin`, `client` and `audit` commands work with or without a running gateway. A pin approved from the CLI takes effect at the gateway's next call to that server, because the pin gate re-reads the pin store for a blocked tool.

## Consequences

One port per gateway config. An operator who runs several stdio gateways gives each config its own `http.port`.

## Amended 2026-12-22

`provgate serve --http HOST:PORT` can listen on another port than the config names. An operator command then asked the config's port: another program there got the operator token, and an empty answer read as "nothing is waiting". `approvals list`, `approve`, `deny` and `context reset` take `--gateway HOST:PORT`, a loopback address only, since the operator routes have no TLS. The console prints its command with the address of its own gateway, and `approvals list` names the address it asked when nothing is waiting. Without the option the commands use the config's address as before.

## Differs from the original specification?

No.
