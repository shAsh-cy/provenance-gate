# 0078: The console is its own service and keeps the operator token

- Status: accepted
- Date: 2026-12-21

## Context

The Live view asked the user to paste an operator token into the browser. The token can approve refused calls, so any script or extension in that page could read it.

## Decision

`packages/provgate-console` (import `provgate_console`) is a separate process. It serves the built web app and a small API, and talks to the gateway only over its HTTP and SSE contract. It imports nothing from `provgate`; import-linter enforces this. Schemas live in `schemas/` and are tested from both sides.

- The token is read from `PROVGATE_TOKEN` or a mode 600 file. It never enters a response, a log line or the page.
- At start the console prints a one-time link, `/login?code=...`. Opening it sets a random session cookie (HttpOnly, SameSite=Strict) and redirects. A code works once.
- `GET /api/session` returns the CSRF token and the gateway link state. `GET /api/events` is the event stream of one tab. `GET /api/approvals` lists pending approvals. `POST /api/approvals/{id}/approve` and `/deny` need the session, the CSRF token in `X-Provgate-CSRF` and an `Origin` that matches the console's own.
- `GET /data/*.json` serves evidence, traces, benchmark data and the audit sample, as the static build does.
- It binds to 127.0.0.1 by default, validates `Host`, and opens one stream to the gateway for all tabs, with a bounded buffer per tab and reconnection with backoff. When the state of that link changes, tabs get a `link` event.
- If the gateway is down, everything but Live works.

`web/` still builds to a static site that needs no server.

## Consequences

The approval stays a server-side decision: the gateway checks a single-use approval bound to the exact call. The console adds a person's session in front of it.

## Overrides the build prompt?

Yes: section 12 has the Live view connect to the gateway with a pasted token.
