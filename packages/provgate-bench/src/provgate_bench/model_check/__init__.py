"""``make model-check MODEL=provider:model``: can a model drive the reference runtime?

Responsibility: run a fixed list of utility tasks (committed in
``configs/model-check-tasks.json``, drawn deterministically from the dev
subset) in mode A, exactly as the ``provgate-A`` row does (the reference
runtime through the in-process gateway, the record cache, the quota ledger and
the one LLM client), once per thinking setting, and report per setting: plan
validity (schema valid and static checks passed), parser validity (an answer
that matches the parser's response schema, a value or the fixed
``NOT_ENOUGH_INFORMATION`` code), utility, tokens, requests, requests sent and
seconds per request sent. For a local model it also reports what ``/api/ps``
says about the loaded model (context window, share on the GPU). The report is
written under ``bench/model-check/<provider>__<model>/``. Recorded requests
are served from the record cache, so a rerun is free. It must not change
rows, prompts or scoring, and must not run any row but ``provgate-A``.
"""
