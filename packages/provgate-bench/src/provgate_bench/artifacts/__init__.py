"""Generators for the JSON files the web app reads (``make bench-regen``).

Responsibility: build bench.json, evidence.json, audit-sample.json and, through
the injected scenario builder, scenarios.json, each conforming to its schema
in ``schemas/`` and deterministic for the same inputs. It must not measure
anything or call any provider.
"""
