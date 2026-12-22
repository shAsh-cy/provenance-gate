# 0012: Build and gates with no API keys

- Status: accepted
- Date: 2026-12-04

## Context

On the build day every key in the env file is empty and Ollama is not reachable from WSL (`GET /api/tags` on `127.0.0.1:11434` fails to connect).

## Decision

An empty key means the provider is unavailable. Every gate runs with no keys and no network LLM access, using `ScriptedLLM` and committed replay fixtures. Smoke runs against `ScriptedLLM` and every such number is labelled "scripted, not a model measurement" in STATUS, README and the UI. Real-model rows show as pending. The dev-tier run is not started; its resume path is verified end to end with `ScriptedLLM` (a run that stops partway, resumes and skips cached requests, and a quota limit hit and stopped cleanly). `make keys-check` reports configuration by key name only.

## Consequences

No model measurement exists in this build. `docs/BENCHMARK.md` has a section "When keys are added" with the exact commands.

## Differs from the original specification?

Yes: with no keys available, starting the dev tier and the smoke run on a real model were removed from the goals of this build.
