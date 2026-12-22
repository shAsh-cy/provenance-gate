# 0078: The console is its own service and keeps the operator token

- Status: accepted
- Date: 2026-12-21

## Context

The Live view asked the user to paste an operator token into the browser. The token can approve refused calls, so any script or extension in that page could read it.

## Decision

`packages/provgate-console` (import `provgate_console`) is a separate process. It serves the built web app and a small API, and talks to the gateway only over its HTTP and SSE contract. It imports nothing from `provgate`; import-linter enforces this. Schemas live in `schemas/` and are tested from both sides.

- The token is read from `PROVGATE_TOKEN` or a mode 600 file. It never enters a response, a log line or the page.
- At start the console prints a one-time link, `/login?code=...`. Opening it sets a random session cookie (HttpOnly, SameSite=Strict) and redirects to `/#key=<page key>`. A code works once. Enter in the console's terminal prints a new link and ends an older unused one; a console without a terminal needs a restart for that.
- Each login makes a new pair, a session cookie and a page key, and a key opens only the session it was made with (see Amended). Every `/api` route except health needs the cookie and, in the header `X-Provgate-Key`, its key. If either is wrong, or they belong to two sessions, the answer is 401 `no_session`, which does not say which.
- `GET /api/session` returns the CSRF token and the gateway link state. `GET /api/events` is the event stream of one tab; it needs the header too, so the page reads it with a streaming `fetch`, not `EventSource`. `GET /api/approvals` lists pending approvals. `POST /api/approvals/{id}/approve` and `/deny` need both, the CSRF token in `X-Provgate-CSRF` and an `Origin` that matches the console's own.
- `GET /data/*.json` serves evidence, traces, benchmark data and the audit sample, as the static build does.
- It listens on 127.0.0.1 and ::1 only, and answers only to an address that is new at every start, `http://<random name>.localhost:<port>` (see Amended). It opens one stream to the gateway for all tabs, with a bounded buffer per tab and reconnection with backoff. When the state of that link changes, tabs get a `link` event.
- If the gateway is down, everything but Live works.

`web/` still builds to a static site that needs no server.

## Consequences

The approval stays a server-side decision: the gateway checks a single-use approval bound to the exact call. The console adds a person's session in front of it.

## Amended 2026-12-22: the cookie alone is not a session

The console was then served on `http://127.0.0.1:<port>`. The next amendment changes that; this one still holds for `--plain-address`.

In the version accepted before, the cookie was the whole session. Cookies ignore ports: a page of any site can send the browser to a program listening on another port of 127.0.0.1, and a request from that program's page to its own origin carries the console's cookie, `SameSite=Strict` or not. The program then used the cookie from outside the browser, read the CSRF token, set `Origin` itself and approved a refused call. A test with a real browser reproduces this.

The page key closes it. A URL fragment is not sent to any server, and `localStorage` belongs to one origin, port included, so the other program can get neither. A valid cookie at `/login` does not hand out the key. The page must take the fragment out of the address at once, and must replace a stored key only after `/api/session` accepts the new one, because another page can open `/#key=junk`. A new login in the same browser replaces both parts, so tabs that are already open must read the key from `localStorage` for each request, not keep a copy.

The other program can still overwrite the cookie, which signs the operator out. A new link from the terminal repairs that, and also signs in a second browser. There are at most 8 sessions: one more login ends the session that signed in longest ago and closes its event streams.

Cookie isolation by other means was not enough: the `__Host-` prefix needs HTTPS and does not separate ports.

## Amended 2026-12-22: a new address at every start

The page key trusts the console's origin, and that origin could be known in advance. A program that held the port before the console started could leave a service worker, a cached page or an open tab in the browser. Each of them then had the console's origin, took the page key and approved a refused call. In Chromium all three worked, and cookies set from another port could also fill the console's requests until they were refused.

- At each start the console makes a name of 20 random lowercase letters and digits (103 bits) and serves only `http://<name>.localhost:<port>`. The printed link has it. Browsers resolve names under `localhost` to loopback themselves.
- `Host` must equal that name and port exactly, on every route. A request without `Host`, or with two, is malformed HTTP and gets a plain 400 from the HTTP library. Anything else, `127.0.0.1` and `localhost` included, gets status 403 and one fixed line of text that says to use the link in the terminal. It sets no cookie and does not contain the name. This replaces the error code `bad_host`.
- The console listens on ::1 as well as on 127.0.0.1, and does not start if another program has the port on either. Chromium takes a `localhost` name to ::1 before 127.0.0.1, so a program listening on ::1 alone would be sent the login link and could use the code itself. A computer without ::1 is served on 127.0.0.1 only.
- After a restart the address is another one. A tab of the old address gets the 403 text and has to be replaced by the new link; the messages that ask for a restart say so.
- `--plain-address` serves `http://127.0.0.1` on a random port, for a browser that does not resolve such names. It is off by default and weaker: programs on other ports share its cookies, and one that held that port before may still control pages at it and approve refused calls. The console says so when it starts.

Checked in Chromium 159 on Linux: the three attacks fail on the new address and succeed on the plain one; no page on `127.0.0.1`, `localhost` or another name under `localhost` can set or read the console's cookie, also with `Domain=localhost`; WebCrypto works there, which the audit view needs; curl opens it. A console inside WSL2 with NAT was reached from Windows with `curl.exe` on 127.0.0.1, on ::1 and by its name, which went to ::1. Not checked: Firefox, Safari, and a browser on Windows.

A random address in 127.0.0.0/8 was rejected: with WSL2 and NAT, a browser on Windows is expected to reach only `localhost`. `Clear-Site-Data` is not sent. A new origin has nothing to clear, and on the plain address it would not help, because a service worker can answer the login request before the console sees it and a tab that is already open stays open.

`--host` is gone: a name under `localhost` leads only to 127.0.0.1 and ::1.

## Differs from the original specification?

Yes: section 12 has the Live view connect to the gateway with a pasted token.
