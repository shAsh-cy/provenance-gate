# 0007: Bearer tokens stored as HMAC-SHA-256

- Status: accepted
- Date: 2026-12-04

## Context

HTTP clients authenticate with bearer tokens issued by `provgate client add`.

## Decision

Tokens are 256-bit random values from `secrets.token_bytes`, shown once, stored as HMAC-SHA-256 under a server key kept in the gateway state directory (mode 600). Comparison uses `hmac.compare_digest`.

## Consequences

A slow password hash (argon2, scrypt) defends low-entropy secrets against offline guessing. A 256-bit random token cannot be guessed offline, so a slow hash buys nothing and adds milliseconds per request.

## Differs from the original specification?

No.
