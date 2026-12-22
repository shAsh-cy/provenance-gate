# Contributing

## Setup

```
uv sync --frozen
cd web && npm ci
git config core.hooksPath .githooks
```

Python 3.13 is managed by uv. Node 24 or later.

## Gates

| Target | What it runs | Budget |
|---|---|---|
| `make check-fast` | ruff (lint, format), mypy strict, import-linter, commit hook test, secret scan of the whole tree (the `pre-commit` hook scans staged content), unit tests of `scripts/`, `git apply --check` of every mutant patch, ESLint, tsc, unit tests without coverage | under 60 s |
| `make check` | `check-fast` plus all non-e2e tests with branch coverage at least 80% per package and in `web/`, Hypothesis at 200 examples, jscpd under 3%, web build with bundle budgets, Playwright smoke on the static build, `provgate doctor` | |
| `make full` | `check` plus Hypothesis at 5,000 examples, end-to-end sandbox tests, audit-log crash tests, `make mutants`, `make perf` (5 runs), Lighthouse budgets, bench replay from committed recordings with no network, a gateway soak, the beginner guide followed in a new clone (`make guide-check`), `pip-audit`, `npm audit` | |

`make full` runs the stages listed in `scripts/gate.py` (`check`, `test-full`, `e2e`, `audit-crash`, `mutants`, `perf`, `lighthouse`, `replay`, `oracle`, `soak-short`, `guide`, `audits`). Each stage that passes on a clean tree writes `.gate/<commit SHA>/<stage>.ok`; a rerun on the same commit skips stamped stages, so an interrupted gate resumes where it stopped (ADR 0057). Three properties outside the label kernel, the interpreter and the runtime-to-gateway boundary run 1,000 examples in the full profile instead of 5,000 (ADR 0058, listed in the root `conftest.py`). `make full STAGE=<name>` runs one stage. `make gate-status` lists the stages done for HEAD and fails unless all of them are. Any change to the working tree outside `.gate/` and the stage measurement files makes every stage run again without stamps.

`test-cov`, `test-full` and `audit-crash` run with at most 3 pytest-xdist workers (`test-cov` and `test-full` one package at a time), fewer when `/proc/meminfo` shows less free memory (`scripts/workers.py`). Do not run two of the long stages at once.

`make guide-check` runs every command and edit of `docs/BEGINNERS_GUIDE.md` and compares the output it states. A block that is not a command or its output needs a hidden directive before it; `scripts/check_guide.py` lists them.

Run `make check-fast` before every commit and `make check` before declaring a change done. Never weaken, skip or delete a test to make a gate pass.

## Python

- `ruff` for lint and format; `mypy --strict` on all packages. No `Any` in public signatures.
- Data is a frozen slotted dataclass or a Pydantic v2 model.
- Seams are `typing.Protocol`: `Interceptor`, `Labeler`, `PolicyEngine`, `LLMClient`, `Clock`, `Store`.
- Dependency injection through constructors. No module-level singletons except constants.
- Functions are short and do one thing. No boolean flag parameters that switch behaviour: split the function.
- Small classes, composition over inheritance, interfaces at seams only.
- Dependency direction: `mcp_relay` <- `provgate` <- `provgate_agent` <- `provgate_bench`. No upward imports. `provgate.labels` imports nothing else from the project. import-linter enforces both.

## TypeScript and React

- `strict`, ESLint with type-checked rules, no `any`.
- Function components. Hooks only where a component owns state or subscribes to something.
- No `useEffect` to derive state from props or other state: compute it. No effect chains. No context providers for data that can be passed down one level.
- App state lives in one small typed store class with a `subscribe` method, read through one `useSyncExternalStore` wrapper.
- Memoise only after a profiler shows the need.
- No chart or graph libraries: SVG drawn from data.

## Quality bars

- Duplication under 3%, measured by jscpd across Python and TypeScript. Exclusions (listed in `.jscpd.json`): `node_modules`, virtual environments, build output, test fixtures and data, generated types, mutant patches and their work trees.
- Branch coverage at least 80% per Python package and for `web/`.

## Performance

- No work on the hot path that can be done at load time: compile policies, sink specs, JSONPath selectors and sanitiser tables at startup.
- No per-call allocation of large structures.
- No logging string formatting on the hot path unless the level is enabled (`logger.isEnabledFor`).

## Benchmark and API calls

- The bench never sends a request whose canonical hash is already in the record cache.
- It batches nothing it cannot replay.
- It stops at the quota ledger's limit rather than retrying into 429s. A 429 that names a daily limit, or a wait longer than `LONGEST_WAIT_SECONDS` in `openai_compat.py`, is not retried. Any other 429 is retried at most twice, after the time the provider asks for or a backoff, whichever is longer. The model is marked as used up for the day only when the error names a daily limit, or when it still refuses after the last retry and gives no reason or time.
- Rows never mix models.
- Never run `make perf` or the fresh-clone gate while a local benchmark (`make bench-dev`, `bench-smoke` or `model-check` on Ollama) is running: they would share the machine and change each other's timings.

## Errors

- Typed exceptions at boundaries.
- Fixed error codes in anything a planner or client can see. Never echo data derived from a tool result in an error a planner sees.

## Modules

Every module starts with a one-paragraph docstring stating its responsibility and what it must not do.

## Determinism

Everything except live LLM calls is deterministic: seeded generators, sorted outputs, stable JSON serialisation (`provgate.canonical.canonical_json`). LLM calls go through the record and replay cache keyed by the canonical request hash.

## Commits

- Subject in the imperative, at most 72 characters, with a scope prefix: `relay:`, `kernel:`, `gateway:`, `runtime:`, `bench:`, `web:`, `docs:`, `build:`.
- The body explains why.
- One logical change per commit. Linear history, rebase and fast-forward only.
- Never commit in the same shell command chain as the checks.
- Never commit benchmark caches larger than 5 MB.
- The tracked `commit-msg` hook rejects long subjects, a missing blank line, co-author trailers, tool credits, em dashes, emoji and key shapes.

## Public text

README, docs, commit messages, code comments and UI copy are plain and factual. No em dashes, no emoji, no marketing words. Every number names what it measured and on what.
