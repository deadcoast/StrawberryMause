"""Build the Windows frontend DLL using installed MSVC/SDK; no downloads."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from build_support.native import build_native, toolchain  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, help='Explicit artifact directory')
    parser.add_argument('--preflight', action='store_true', help='Check toolchain only')
    args = parser.parse_args()
    if args.preflight:
        print(toolchain(ROOT))
        return 0
    print(build_native(ROOT, args.output))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
