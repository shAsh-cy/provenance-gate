# 0050: Mode B contexts fail closed on expiry and eviction

- Status: accepted
- Date: 2026-12-05

## Context

The mode B context store dropped a context label after `ttl_seconds` without a new result, or on LRU eviction, and the context then read as BOTTOM. The idle timer was refreshed only by results, not by reads, so an agent whose consequential call was denied could retry it once a minute and succeed once the TTL ran out. That is an under-block, which mode B promises never to do.

## Decision

A context returns to BOTTOM only through `provgate context reset`. Every read and every result refresh the idle timer. A live entry that expires or is evicted becomes a tombstone that keeps its label, bounded at four times `max_contexts` with LRU order. A tombstone pushed out of that bound is added to a fixed 64 Kibit Bloom filter (three hashes, 8 KiB), and a context found in the filter reads as TOP. Resetting a context found in the filter records it in a cleared list bounded like the tombstones; if that list overflows, the context reads TOP again.

## Consequences

Memory stays bounded: live entries, tombstones, the cleared list and 8 KiB. The filter has false positives, so in a deployment that has forgotten many contexts an unrelated new context may start at TOP and need approvals until reset. That over-blocks. A long idle session resumes with the label it had, not a clean one. `tests/test_contexts.py` checks the retry-after-TTL case, eviction, overflow to TOP and the memory bound.

## Differs from the original specification?

No.
