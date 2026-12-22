# 0053: Check the pinned certificate on every upstream connection; no remote plain http

- Status: superseded by 0061
- Date: 2026-12-05

## Context

The HTTP upstream took the TLS fingerprint on a separate probe connection and then let httpx open its own connections with ordinary CA validation. A network attacker holding any certificate the system trusts for that host could let the probe through and answer the real connections, which carry the upstream credentials in headers; the pin would still show the probed fingerprint. Plain `http://` upstream URLs were accepted for any host, sending credentials and results in clear text.

## Decision

- The probe connection sends no bytes and records the leaf certificate fingerprint. The httpx client for that upstream uses a connection pool whose network backend checks, after every TLS handshake and before any request is written, that the peer certificate has that fingerprint; otherwise it closes the connection and the request fails. The pin then compares the fingerprint with the approved one as before.
- httpx2 has no public hook for the backend, so the transport's pool is replaced; a test fails if httpx2 changes that attribute. Environment proxies are not used for upstreams (`trust_env=False`), since a proxy would hide the server's certificate.
- `http://` URLs are refused unless the host is `localhost` or a loopback address. There is no configuration switch: a remote server without TLS can be reached through a local tunnel, which makes the choice visible on the host.

## Consequences

A certificate change between connections makes calls fail instead of reaching another server; reconnecting records the new fingerprint, which the pin then blocks until re-approval. Remaining gap: the opening connection after a start sends credentials to whichever certificate the probe saw, before the pin gate compares it with the approved fingerprint; an attacker with a trusted certificate who is present at that moment receives the credentials, and the server is then blocked. `tests/test_http_pinning.py` serves two trusted certificates in turn and checks that the second never receives the request.

## Differs from the original specification?

No.
