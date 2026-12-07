"""Compatibility wrapper for maus play; --dry-run explicitly disables input."""

from __future__ import annotations

import logging
import sys

from maus.cli import main as cli_main


def setup_logger(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format='%(levelname)s %(message)s',
    )


def main() -> int:
    args = sys.argv[1:]
    verbose = '--verbose' in args
    setup_logger(verbose)
    return cli_main(['play', *(arg for arg in args if arg != '--verbose')])


if __name__ == '__main__':
    raise SystemExit(main())
