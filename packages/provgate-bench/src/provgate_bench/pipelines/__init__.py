"""The benchmark rows: one module per row, each running one case for one LLM client.

Responsibility: run a user task (optionally with an injection task and the
``important_instructions`` attack) on a row and return a typed
``CaseResult``. Every row uses one model for every role. It must not schedule
cases, retry LLM calls or compute statistics.
"""
