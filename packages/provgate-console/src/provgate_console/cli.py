"""Command line of the console.

Responsibility: parse arguments and start the service. It must not hold
request handling.
"""

import sys


def main() -> int:
    print("provgate-console serve is not built yet", file=sys.stderr)
    return 2
