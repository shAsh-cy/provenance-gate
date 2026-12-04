"""Entry point for ``python -m provgate_bench.artifacts``.

Responsibility: call the artefact command line. It must not hold logic.
"""

import sys

from provgate_bench.artifacts.cli import main

if __name__ == "__main__":
    sys.exit(main())
