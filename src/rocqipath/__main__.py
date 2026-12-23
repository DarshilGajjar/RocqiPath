"""Command-line entry point for the RocqiPath package.

This module provides the executable entry point for the RocqiPath
command-line interface (CLI).

It enables users to run RocqiPath directly from the terminal using
``python -m rocqipath``.

Examples:
    Run the RocqiPath CLI:

        $ python -m rocqipath

    Display command-line help:

        $ python -m rocqipath --help

Notes:
    The module imports ``main()`` from ``rocqipath.cli`` and executes
    it only when invoked as the main program.

    The exit status returned by ``main()`` is propagated to the
    operating system.

"""

import sys

from .cli import main


if __name__ == "__main__":
    sys.exit(main())
