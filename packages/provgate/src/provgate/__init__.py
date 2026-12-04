"""Provenance Gate: an information-flow-control gateway for MCP.

Responsibility: label tool results, enforce trusted-action and permitted-flow
policies on consequential calls, manage approvals, pins and the audit log.
It must not call an LLM or depend on the reference runtime.
"""
