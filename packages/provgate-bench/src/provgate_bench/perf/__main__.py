"""``make perf``: ``python -m provgate_bench.perf --runs 5 --out web/public/data/perf.json``.

Responsibility: parse arguments, run the collection with the hooks that
integration wires (the floor alone until then), write perf.json and print a
summary that names every missed budget. It must not write gateway numbers
that were not measured.
"""

from __future__ import annotations

import sys

from provgate_bench.perf.cli import main

if __name__ == "__main__":
    sys.exit(main())
