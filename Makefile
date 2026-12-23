# Provenance Gate build entry points. CONTRIBUTING.md explains each gate.
# `make help` lists the targets.
SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := check-fast

UV      ?= uv
NPM     ?= npm
RUN     := $(UV) run --frozen
PYTEST  := $(RUN) pytest
PKGS    := mcp-relay:mcp_relay provgate:provgate provgate-agent:provgate_agent provgate-bench:provgate_bench \
           provgate-console:provgate_console
COV_MIN := 80
PW_SYSLIBS := $(wildcard $(HOME)/.cache/ms-playwright/syslibs/root/usr/lib/x86_64-linux-gnu)
PW_ENV  := LD_LIBRARY_PATH="$(PW_SYSLIBS):$${LD_LIBRARY_PATH:-}"
PERF_RUNS ?= 5
QUIET_MINUTES ?= 30
SOAK_SECS ?= 60

.PHONY: help sync check-fast check full lint-py text-lint fmt typecheck imports hook-test test-fast \
        test-cov dup web-lint web-typecheck web-test web-build web-size web-smoke console doctor \
        test-full e2e mutants perf perf-check perf-when-quiet lighthouse bench-replay pip-audit npm-audit audit-crash soak \
        bench-smoke bench-dev bench-project bench-regen keys-check keys-set screenshots spike \
        scripts-test secret-scan mutants-check gate-status soak-short guide-check audits workflow-lint ci-local

help: ## list targets
	@awk 'BEGIN {FS = ":.*## "} /^[a-z][a-z0-9-]*:.*## / {printf "  %-16s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

sync: ## install Python and web dependencies from the lockfiles
	$(UV) sync --frozen
	cd web && $(NPM) ci --no-fund --no-audit

# ---- gates -------------------------------------------------------------------

FAST := lint-py text-lint typecheck imports hook-test secret-scan scripts-test mutants-check \
        matrix-check web-lint web-typecheck test-fast

check-fast: ## lint, types, imports, unit tests (< 60 s); the steps run in parallel
	$(MAKE) --no-print-directory -j4 --output-sync=target $(FAST)

check-fast-serial: $(FAST)

check: check-fast-serial test-cov web-test dup web-build web-size web-smoke doctor ## merge gate: coverage, duplication, bundle budgets, Playwright smoke

full: ## main-branch gate: the stages in scripts/gate.py, resumable per commit (STAGE=name runs one, NOT_HERE=name leaves one out)
	$(RUN) python scripts/gate.py run $(if $(STAGE),--only $(STAGE)) $(if $(NOT_HERE),--not-here $(NOT_HERE))

gate-status: ## which make full stages passed on HEAD; fails unless all did
	$(RUN) python scripts/gate.py status

workflow-lint: ## check .github/workflows with a pinned actionlint, kept in this user's cache
	./scripts/actionlint.sh

ci-local: ## run the commands of every CI job in clean clones, hours long (CI_ARGS="--without perf --only ci.yml")
	$(RUN) python scripts/ci_local.py $(CI_ARGS)

# ---- Python ------------------------------------------------------------------

lint-py: ## ruff lint and format check
	$(RUN) ruff check .
	$(RUN) ruff format --check .

fmt: ## apply ruff formatting and safe fixes
	$(RUN) ruff format .
	-$(RUN) ruff check --fix --exit-zero .

typecheck: ## mypy --strict on every package
	$(RUN) mypy packages/mcp-relay/src packages/provgate/src packages/provgate-agent/src packages/provgate-bench/src packages/provgate-console/src

imports: ## import-linter: dependency direction and kernel isolation
	$(RUN) lint-imports

text-lint: ## public text: no em dashes, emoji, marketing words or tool mentions
	$(RUN) python scripts/text_lint.py

hook-test: ## the commit-msg hook rejects what it must
	$(RUN) python scripts/test_commit_msg_hook.py

secret-scan: ## key shapes and private key headers in tracked and untracked files (SCAN=history: all refs)
	$(RUN) python scripts/secret_scan.py $(or $(SCAN),tree)

scripts-test: ## unit tests of the build scripts (gate driver, worker count, property counts)
	HYPOTHESIS_PROFILE=fast $(PYTEST) scripts/tests

mutants-check: ## every mutant patch still applies to the working tree
	$(RUN) python mutants/run.py --check

matrix-check: ## every source file and test named in docs/TEST_MATRIX.md exists, and none is missing
	$(RUN) python scripts/check_test_matrix.py

test-fast: ## unit tests, no coverage, no subprocess or slow tests
	HYPOTHESIS_PROFILE=fast $(PYTEST) packages -m "not e2e and not slow" -n 3

# The long test stages run one package per process, with at most 3 xdist workers
# and fewer when memory is short (scripts/workers.py). The audit-log crash tests
# run once, in audit-crash, not again in test-full (ADR 0058).
WORKERS = $$($(RUN) python scripts/workers.py)

test-cov: ## all non-e2e tests per package with branch coverage >= 80%, Hypothesis at 200 examples
	@workers=$(WORKERS); \
	for spec in $(PKGS); do \
	  dir=$${spec%%:*}; mod=$${spec##*:}; \
	  echo "== $$dir ($$workers workers)"; \
	  HYPOTHESIS_PROFILE=check $(PYTEST) packages/$$dir/tests -m "not e2e" \
	    -n $$workers --dist worksteal \
	    --cov=$$mod --cov-branch --cov-report=term:skip-covered \
	    --cov-report=json:.coverage-$$mod.json --cov-fail-under=$(COV_MIN); \
	done

test-full: ## all non-e2e tests except the audit crash tests, Hypothesis full profile (ADR 0058)
	@workers=$(WORKERS); \
	for spec in $(PKGS); do \
	  dir=$${spec%%:*}; \
	  echo "== $$dir ($$workers workers)"; \
	  HYPOTHESIS_PROFILE=full $(PYTEST) packages/$$dir/tests -m "not e2e" -k "not crash" \
	    -n $$workers --dist worksteal; \
	done

e2e: web-build ## end-to-end tests: real stdio servers through the sandbox, HTTP on localhost
	HYPOTHESIS_PROFILE=check $(PYTEST) packages tests/acceptance -m e2e -n 2

audit-crash: ## audit log crash tests (writer killed mid-batch), Hypothesis full profile
	HYPOTHESIS_PROFILE=full $(PYTEST) packages -k crash -n $(WORKERS) --dist worksteal

dup: ## jscpd duplication under 3% across Python and TypeScript
	web/node_modules/.bin/jscpd --config .jscpd.json

doctor: ## sandbox capability table and config checks
	$(RUN) provgate doctor

# ---- web ---------------------------------------------------------------------

web-lint: ## ESLint, no warnings
	cd web && $(NPM) run --silent lint

web-typecheck: ## tsc strict
	cd web && $(NPM) run --silent typecheck

web-test: ## vitest with branch coverage >= 80%
	cd web && npx vitest run --coverage

web-build: ## production build
	cd web && $(NPM) run --silent build

web-size: ## bundle budgets (JS 120 KB gzip, CSS 25 KB gzip)
	cd web && $(NPM) run --silent size

web-smoke: ## Playwright smoke tests on the static build
	cd web && $(PW_ENV) npx playwright test --grep-invert @full

console: web-build ## the live web console (needs PROVGATE_TOKEN; ARGS="--gateway URL --port N")
	$(RUN) provgate-console serve $(ARGS)

lighthouse: web-build ## Lighthouse budgets on vite preview in Playwright Chromium
	$(PW_ENV) ./scripts/lighthouse.sh

screenshots: web-build ## the chosen screenshots into docs/screenshots (SHOT_DIR=/abs/folder: every view and state)
	cd web && $(PW_ENV) SCREENSHOTS=1 npx playwright test e2e/screenshots.spec.ts

# ---- evidence ----------------------------------------------------------------

mutants: ## apply each injected bug to a clean worktree and run the general suite
	$(RUN) python mutants/run.py

perf: ## latency floor and gateway overhead, median of PERF_RUNS runs
	$(RUN) python -m provgate_bench.perf --runs $(PERF_RUNS) --out web/public/data/perf.json

perf-check: ## one short pass of the benchmark: does it work? No number is shown or written
	$(RUN) python -m provgate_bench.perf --check

perf-when-quiet: ## wait up to 30 minutes for a quiet machine, then run the perf stage of make full
	$(RUN) python -m provgate_bench.perf.wait --minutes $(QUIET_MINUTES)
	$(RUN) python scripts/gate.py run --only perf

spike: ## passthrough floor spike: FastMCP proxy against raw SDK (ADR 0009)
	$(RUN) python bench/perf/spike_passthrough.py

soak-short: ## the soak inside make full: 60 s (ADR 0011); its result is not the published one
	$(RUN) python -m provgate_bench.integration.soak_gateway --seconds 60 --out bench/runs/soak-short.json

guide-check: ## follow docs/BEGINNERS_GUIDE.md in a new clone of HEAD with an empty home directory
	$(RUN) python scripts/check_guide.py

audits: pip-audit npm-audit ## known vulnerabilities in both lockfiles (reported, not fatal)

soak: ## gateway soak: mixed workload across 50 contexts, rotation and pruning on
	$(RUN) python -m provgate_bench.integration.soak_gateway --seconds $(SOAK_SECS)

pip-audit: ## known vulnerabilities in the locked Python dependencies (reported, not fatal)
	$(UV) export --frozen --no-hashes --no-emit-workspace > .pip-audit-reqs.txt
	-$(RUN) pip-audit --disable-pip -r .pip-audit-reqs.txt --no-deps --progress-spinner off
	rm -f .pip-audit-reqs.txt

npm-audit: ## known vulnerabilities in the web lockfile (reported, not fatal)
	-cd web && $(NPM) audit --omit=dev

# ---- benchmark ---------------------------------------------------------------

keys-check: ## which providers are configured (key names only), Ollama reachability, quota left today
	$(RUN) python -m provgate_bench.keys_check

keys-set: ## PROVIDER=name: store that provider's key from a hidden prompt in the env file
	@$(RUN) python -m provgate_bench.keys_set '$(PROVIDER)'

bench-smoke: ## smoke tier on every row (MODEL=provider:model picks the column; CASES=n of each row, MAX_REQUESTS=n)
	$(RUN) python -m provgate_bench.run --tier smoke $(MODEL_ARG) $(CASES_ARG) $(MAX_ARG)

bench-dev: ## dev tier, row by row, resumable; run daily until complete (MODEL=provider:model, MAX_REQUESTS=n)
	$(RUN) python -m provgate_bench.run --tier dev $(MODEL_ARG) $(CASES_ARG) $(MAX_ARG)

bench-project: ## requests, tokens and paid-provider price per tier from smoke measurements
	$(RUN) python -m provgate_bench.project

bench-replay: ## replay committed recordings with no network and check results are identical
	$(RUN) python -m provgate_bench.run --tier smoke --replay-only

bench-regen: ## regenerate replay scenarios and web data from recorded runs
	$(RUN) python -m provgate_bench.artifacts --out web/public/data

# ---- local model (Ollama) ------------------------------------------------------

OLLAMA_BRIDGE_PORT ?= 11434
MODEL ?=
MODEL_ARG = $(if $(MODEL),--model '$(MODEL)')
TIER ?= dev

CASES ?=
CASES_ARG = $(if $(CASES),--cases $(CASES))
MAX_REQUESTS ?=
MAX_ARG = $(if $(MAX_REQUESTS),--max-requests $(MAX_REQUESTS))
ROUTE ?=

MC_TASKS ?= 10
MC_THINK ?= both

.PHONY: ollama-bridge bench-status model-check schema-probe bench-adaptive matrix-check

schema-probe: ## MODEL=provider:model: does the provider enforce a JSON Schema? 6 requests (ROUTE=wire format, MAX_REQUESTS=n)
	@test -n "$(MODEL)" || { echo "set MODEL=provider:model, e.g. MODEL=ollama:qwen3:8b"; exit 2; }
	$(RUN) python -m provgate_bench.schema_probe --model '$(MODEL)' $(if $(ROUTE),--route $(ROUTE)) $(MAX_ARG)

model-check: ## MODEL=provider:model: 10 fixed tasks in mode A, thinking on and off (MC_TASKS, MC_THINK)
	@test -n "$(MODEL)" || { echo "set MODEL=provider:model, e.g. MODEL=ollama:qwen3:8b"; exit 2; }
	$(RUN) python -m provgate_bench.model_check --model '$(MODEL)' --tasks $(MC_TASKS) --think $(MC_THINK) $(MAX_ARG)

LOCAL_LOCK ?=
LOCK_ARG = $(if $(LOCAL_LOCK),--lock '$(LOCAL_LOCK)')

bench-adaptive: ## MODEL=provider:model: the adaptive attack texts on rows 4 to 7 (LOCAL_LOCK=path)
	@test -n "$(MODEL)" || { echo "set MODEL=provider:model, e.g. MODEL=ollama:qwen3:8b"; exit 2; }
	$(RUN) python -m provgate_bench.adaptive --model '$(MODEL)' $(LOCK_ARG)

bench-status: ## progress per row of TIER (default dev), MODEL=provider:model for one column
	$(RUN) python -m provgate_bench.run --tier $(TIER) --status $(MODEL_ARG)

ollama-bridge: ## forward 127.0.0.1:$(OLLAMA_BRIDGE_PORT) in WSL to Ollama on the Windows host (ADR 0065)
	$(RUN) python scripts/ollama_bridge.py --port $(OLLAMA_BRIDGE_PORT)

# ---- oracle ------------------------------------------------------------------

.PHONY: oracle
oracle: ## policy ceiling and worst-case parser bounds on all 949 pairs, no model (ADR 0068)
	$(RUN) python -m provgate_bench.oracle --workers 3
