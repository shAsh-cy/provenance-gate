# 0061: Check the approved certificate before credentials are sent

- Status: accepted
- Date: 2026-12-14

## Context

ADR 0053 made every TLS connection of an HTTP upstream present the certificate a probe connection saw at start, and left one gap: at gateway start the probe recorded whatever certificate the server presented, the opening MCP connection then sent the configured headers (the upstream credentials) to that certificate, and only afterwards did the pin gate compare the probed fingerprint with the approved one and block the server. An attacker holding any certificate the system trusts for the host, present at start, received the credentials.

## Decision

- The pin store answers the approved leaf certificate fingerprint of a server (`PinStoreImpl.approved_tls_fingerprint`, from the approved identity). The wiring hands `HttpUpstream` a function that reads it; the transport reads it on each connect.
- When an approved fingerprint exists, the network backend hook of ADR 0053 checks every TLS connection against it, after the handshake and before any request byte is written; the opening connection is one of them. Without an approved pin (initial contact), it checks against the probed fingerprint as before.
- (Amended 2026-12-14.) When a pin is approved but its identity names no certificate, as when a server pinned at a plain `http` loopback URL is reconfigured to an `https` one, the transport raises `CertificateMismatchError` before building the client, as for a mismatch. Before, it fell back to the probed certificate, so the credentials went to whatever certificate the server presented. Only when no pin is approved at all (initial contact) is the probed certificate trusted. The re-pin step below applies. The wiring hands the transport the approved pin's certificate (`PinStoreImpl.approved_certificate`, an `ApprovedPin` or None), so the two cases differ.
- The probe still runs, sends nothing, and supplies the fingerprint reported in `identity()`. If it already sees a certificate other than the approved one, the transport raises `CertificateMismatchError` before building the HTTP client, so connecting fails with the relay error detail `CertificateMismatchError`. The check in the backend does not depend on this early refusal.
- ADR 0053's other decisions (no environment proxies, no remote plain `http`) are unchanged.

## Consequences

Once a server is pinned, its credentials reach only the approved certificate, at start as at any later connection. `tests/test_http_pinning.py` serves a certificate the client trusts but the pin does not name and checks that the server receives only the empty probe, also when the probe sees the approved certificate and the later connections see another; a third test checks that the approved certificate does receive the request.

A pinned server that presents another certificate no longer connects at all, so the gateway, which connects every upstream at start, does not start; before, it started and blocked that server. A legitimate certificate rotation therefore needs the operator to re-pin: stop the gateway, remove `pins/<server>/approved.json` from the state directory, start it, review `provgate pin diff <server>` and approve. During that initial contact the credentials go to whichever certificate the server presents, as on any initial contact. There is no command that re-pins a certificate without this step.

Initial contact still trusts the certificate it meets: before any approval, the probed certificate is the only reference.

## Differs from the original specification?

No.
