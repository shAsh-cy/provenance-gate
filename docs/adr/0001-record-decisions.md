# 0001: Record architecture decisions

- Status: accepted
- Date: 2026-12-04

## Context

Decisions are made without the owner present. They must be reviewable later, including the ones that override the build prompt.

## Decision

Every decision that is not obvious from the code gets an ADR in `docs/adr/`, numbered, using `0000-template.md`. ADRs that override an instruction in the build prompt say so in the last section.

## Consequences

Reviewers can find the reason for a choice without reading the history.

## Overrides the build prompt?

No.
