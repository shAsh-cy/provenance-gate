"""Entry point for ``python -m provgate.cli``, the same as the ``provgate`` command.

Responsibility: call the command line. It must not hold logic.
"""

import sys

from provgate.cli import main

if __name__ == "__main__":
    sys.exit(main())
