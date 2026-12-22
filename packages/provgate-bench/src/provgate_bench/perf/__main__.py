"""``make perf``: ``python -m provgate_bench.perf --runs 5 --out web/public/data/perf.json``.

Responsibility: parse arguments, run the collection with the hooks that
integration wires, the FastMCP reference and the quiet guard (idle CPU
time, other busy processes, a loaded Ollama model at ``OLLAMA_BASE_URL``), write
perf.json only when the guard passes, and print a summary that names every
missed budget. It must not write gateway numbers that were not measured.
"""

from __future__ import annotations

import sys

from provgate_bench.perf.cli import main

if __name__ == "__main__":
    import os
    import tempfile
    from pathlib import Path

    from provgate_bench.integration.perf_gateway import perf_hooks
    from provgate_bench.perf.floor import reference_client
    from provgate_bench.perf.quiet import QuietGuard, ollama_reader
    from provgate_bench.providers import OLLAMA_URL_VAR

    ollama = os.environ.get(OLLAMA_URL_VAR) or "http://127.0.0.1:11434"
    quiet = QuietGuard(ps=ollama_reader(ollama))
    with tempfile.TemporaryDirectory(prefix="provgate-perf-") as scratch:
        sys.exit(
            main(
                hooks=perf_hooks(Path(scratch)),
                guard=quiet.verdict,
                watch=quiet.watch,
                reference=reference_client,
            )
        )
