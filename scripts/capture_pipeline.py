"""Legacy capture arguments translated to the packaged maus record command.

--capture stub is explicitly synthetic. auto and real require native capture.
Dimensions apply to demos; native display geometry must come from the OS.
--grid is retained for compatibility but never quantizes stored coordinates.
"""

from __future__ import annotations

import argparse
import logging
import time
from threading import Event as StopEvent

from maus.cli import demo_events
from maus.cli import main as cli_main
from maus.domain.capture import RawMouseEvent
from maus.domain.geometry import ScreenSpec
from maus.domain.session import MausDataMap


def setup_logger(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format='%(levelname)s %(message)s',
    )


def capture_events(verbose: bool, mode: str) -> list[RawMouseEvent]:
    """Compatibility collector; native modes require an actual desktop backend."""
    setup_logger(verbose)
    if mode == 'stub':
        return list(demo_events(ScreenSpec(1920, 1080), int(time.monotonic() * 1000)))
    if mode not in ('auto', 'real'):
        raise ValueError('capture mode must be auto, real, or stub')
    from maus.platforms import get_backend

    result: list[RawMouseEvent] = []
    get_backend().capture(result.append, StopEvent(), duration_ms=1000)
    return result


def round_trip_validate(text: str) -> bool:
    try:
        original = MausDataMap.from_json(text)
        return MausDataMap.from_json(original.to_json()) == original
    except (TypeError, ValueError) as error:
        logging.error('Validation failed: %s', error)
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--capture', choices=('auto', 'stub', 'real'), default='auto')
    parser.add_argument('--verbose', action='store_true')
    parser.add_argument('--scale')
    known, rest = parser.parse_known_args()
    setup_logger(known.verbose)
    args = ['record', *rest]
    if not any(arg == '--out' or arg.startswith('--out=') for arg in rest):
        args.extend(('--out', 'out.maus.json'))
    if known.capture == 'stub':
        args.append('--demo')
        if not any(
            arg == '--duration' or arg.startswith('--duration=') for arg in rest
        ):
            args.extend(('--duration', '0.3'))
    if known.scale is not None:
        args.extend(('--time-scale', known.scale))
    return cli_main(args)


if __name__ == '__main__':
    raise SystemExit(main())
