# Status

Updated by the lead at every gate. Last update: 2026-12-04, end of Phase 0.

## Phase

Phase 0 (contracts) complete. Phase 1 (six parallel workstreams) starting.

## Build machine

| Item | Value |
|---|---|
| OS | Linux 6.6.87.2-microsoft-standard-WSL2, x86_64, 6 cores, 11 GB RAM |
| Python | CPython 3.13.18 (uv 0.13.10) |
| Node | 26.14.0, npm 11.21.3 |
| Key packages | mcp 2.3.0, fastmcp 4.2.7 (test servers only), cedarpy 4.12.2, agentdojo 0.1.35 (benchmark v1.2.2: 97 user tasks, 949 pairs, confirmed), agent-framework-core 1.26.0 |
| Playwright | 1.65.2, Chromium 1255 from `~/.cache/ms-playwright` with system libraries from `~/.cache/ms-playwright/syslibs` |
| API keys | Every key in `PROVGATE_ENV_FILE` is empty (ADR 0012) |
| Ollama | Not reachable at `http://127.0.0.1:11434` from WSL |

## Sandbox capability table (this machine)

| Protection | Available | Detail |
|---|---|---|
| Landlock filesystem rules | yes | ABI 3 |
| Landlock network (port) rules | no | needs ABI 4, kernel reports 3 |
| Unprivileged user namespace | yes | `unshare(CLONE_NEWUSER)` in a child |
| Unprivileged network namespace | yes | `unshare(CLONE_NEWUSER|CLONE_NEWNET)` in a child |
| `PR_SET_NO_NEW_PRIVS` | yes | |
| rlimits | yes | |
| Per-host egress allow-list | no | out of scope (ADR 0006) |

## Measured so far

Passthrough spike (ADR 0009), no-op tool, median of 5 runs of 500 calls, p50 in microseconds:

| Transport | SDK direct | SDK through proxy | FastMCP direct | FastMCP through proxy |
|---|---|---|---|---|
| in memory | 212.6 | 476.0 | 1991.9 | 6414.8 |
| stdio | 2269.5 | 2311.1 | 3238.1 | 8512.0 |
| Streamable HTTP | 3511.4 | 3623.7 | 4473.0 | 7543.3 |

## Done

- Repository skeleton, tracked commit-msg hook (tested by `make hook-test`), public-text lint.
- uv workspace (4 packages), web package, Makefile gates. Coverage gate fails on an empty test tree.
- CONTRIBUTING, THREAT_MODEL, DESIGN skeleton, ADRs 0001 to 0013.
- Label kernel with lattice property tests; contracts for every seam; fides-gateway codec with fixtures and round-trip properties; JSON Schemas; Cedar schema and default policy; `provgate doctor`.
- Web design foundation and component gallery (`docs/screenshots/gallery-*.png`).

## In flight

Phase 1 workstreams WS1 to WS6.

## Open problems

None yet.

## Unexercised

To be filled at integration.
