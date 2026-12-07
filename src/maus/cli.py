"""Packaged commands for native recording, validation, and scheduled playback."""

from __future__ import annotations

import argparse
import json
import math
import signal
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from threading import Event as StopEvent
from types import FrameType

from maus.application.recording import record_session
from maus.domain.capture import EventPipeline, RawMouseEvent
from maus.domain.geometry import ScreenSpec
from maus.domain.session import MAX_INTEGER, Event, MausDataMap, Metadata
from maus.platforms.base import Display, NativeBackend, NativeError


def _version() -> str:
    try:
        return version('strawberrymaus')
    except PackageNotFoundError:
        return 'uninstalled source'


def _positive(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError('must be finite and greater than zero')
    return value


def _duration(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or value < 0 or value * 1000 > MAX_INTEGER:
        raise argparse.ArgumentTypeError('must be finite nonnegative seconds')
    if 0 < value < 0.001:
        raise argparse.ArgumentTypeError('minimum positive duration is 0.001 seconds')
    return value


def _nonnegative(text: str) -> int:
    value = int(text)
    if not 0 <= value <= MAX_INTEGER:
        raise argparse.ArgumentTypeError('must be a nonnegative portable integer')
    return value


def _dimension(text: str) -> int:
    value = _nonnegative(text)
    if value == 0:
        raise argparse.ArgumentTypeError('must be greater than zero')
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='maus', description='StrawberryMaus desktop timelines'
    )
    parser.add_argument(
        '--version', action='version', version=f'StrawberryMaus {_version()}'
    )
    sub = parser.add_subparsers(dest='command')
    gui = sub.add_parser('gui', help='Open the desktop application')
    gui.add_argument('session', nargs='?', type=Path)
    gui.add_argument('--smoke-test', action='store_true', help=argparse.SUPPRESS)
    record = sub.add_parser('record', help='Record real native mouse events')
    record.add_argument('--out', type=Path, required=True)
    record.add_argument(
        '--duration',
        type=_duration,
        default=10.0,
        help='Seconds; 0 records until Ctrl+C (default: 10)',
    )
    record.add_argument('--display', help='Native display identifier')
    record.add_argument(
        '--demo', action='store_true', help='Generate labeled synthetic data'
    )
    record.add_argument(
        '--width', type=_dimension, help='Demo width only (default: 1920)'
    )
    record.add_argument(
        '--height', type=_dimension, help='Demo height only (default: 1080)'
    )
    record.add_argument(
        '--grid',
        type=_dimension,
        default=100,
        help='Legacy compatibility value; stored coordinates stay normalized',
    )
    record.add_argument(
        '--time-scale',
        type=_positive,
        default=1.0,
        help='Legacy recording timeline divisor (default: 1)',
    )
    for name in ('validate', 'summary'):
        command = sub.add_parser(name, help=f'{name.capitalize()} a session file')
        command.add_argument('file', type=Path)
    play = sub.add_parser(
        'play', help='Replay with native input (use --dry-run for no input)'
    )
    play.add_argument('file', type=Path)
    play.add_argument('--speed', type=_positive, default=1.0)
    play.add_argument('--display', help='Target display; defaults to primary')
    play.add_argument('--start-ms', type=_nonnegative, default=0)
    play.add_argument('--end-ms', type=_nonnegative)
    play.add_argument('--loop', action='store_true')
    play.add_argument(
        '--dry-run', action='store_true', help='Schedule and log without native input'
    )
    export = sub.add_parser('export', help='Export a session without native input')
    export.add_argument('file', type=Path)
    export.add_argument('--out', type=Path, required=True)
    export.add_argument(
        '--format', choices=('native', 'json', 'applescript', 'mp4'), required=True
    )
    export.add_argument('--fps', type=_dimension, default=30, help='MP4 frames/second')
    export.add_argument(
        '--width', type=_dimension, default=1280, help='MP4 canvas width'
    )
    export.add_argument(
        '--height', type=_dimension, default=720, help='MP4 canvas height'
    )
    export.add_argument(
        '--maus-executable', default='maus', help='Installed helper for AppleScript'
    )
    export.add_argument('--display', help='AppleScript playback target display ID')
    return parser


def select_display(backend: NativeBackend, identifier: str | None) -> Display:
    displays = backend.displays()
    if not displays:
        raise NativeError('No display is available')
    if identifier is not None:
        for display in displays:
            if display.identifier == identifier:
                return display
        available = ', '.join(display.identifier for display in displays)
        raise ValueError(f'Unknown display {identifier!r}; available: {available}')
    return next((display for display in displays if display.primary), displays[0])


def demo_events(
    screen: ScreenSpec,
    start_ms: int,
    duration_ms: int = 300,
) -> tuple[RawMouseEvent, ...]:
    """Named synthetic sequence; never queries or changes native availability."""
    left = screen.origin_x + screen.width // 4
    top = screen.origin_y + screen.height // 4
    right = screen.origin_x + screen.width // 2
    bottom = screen.origin_y + screen.height // 2
    return tuple(
        RawMouseEvent(x, y, 'left', kind, (), start_ms + duration_ms * index // 3)
        for index, (x, y, kind) in enumerate(
            (
                (left, top, 'move'),
                (left, top, 'click'),
                (right, bottom, 'drag'),
                (right, bottom, 'release'),
            )
        )
    )


def demo_session(
    screen: ScreenSpec,
    duration_ms: int,
    time_scale: float = 1.0,
) -> MausDataMap:
    if duration_ms <= 0:
        raise ValueError('Demo duration must be greater than zero')
    start = int(time.monotonic() * 1000)
    pipeline = EventPipeline(
        screen,
        time_scale=time_scale,
        start_ms=start,
        clock=lambda: (start + duration_ms) / 1000,
    )
    for raw in demo_events(screen, start, duration_ms):
        pipeline.process(raw)
    return replace(
        pipeline.snapshot(),
        metadata=Metadata(
            ('demo', 'synthetic'),
            'Synthetic demonstration; no native capture performed',
            'StrawberryMaus demo',
        ),
    )


class DryRunBackend:
    """PlaybackEngine sink that logs intentions and never loads native libraries."""

    def displays(self) -> tuple[Display, ...]:
        return ()

    def capture(
        self,
        emit: Callable[[RawMouseEvent], None],
        stop: StopEvent,
        duration_ms: int | None = None,
    ) -> None:
        raise NativeError('Dry-run backend does not capture')

    def dispatch(self, event: Event, screen: ScreenSpec) -> None:
        print(
            f'DRY RUN {event.time}ms {event.action.type} {event.action.button} '
            f'({event.grid.x:.6f}, {event.grid.y:.6f})'
        )

    def release_all(self) -> None:
        pass

    def stop_requested(self) -> bool:
        return False


def _record(args: argparse.Namespace) -> int:
    from maus.application.storage import save_session

    duration = round(args.duration * 1000)
    if args.demo:
        if args.display:
            raise ValueError(
                '--display cannot select a native monitor for synthetic demo data'
            )
        session = demo_session(
            ScreenSpec(args.width or 1920, args.height or 1080),
            duration,
            args.time_scale,
        )
        interrupted = False
        label = 'Synthetic demo'
    else:
        from maus.platforms import get_backend

        if args.width is not None or args.height is not None:
            raise ValueError(
                '--width/--height apply only to --demo; native geometry uses --display'
            )
        backend = get_backend()
        display = select_display(backend, args.display)
        print(
            f'Native recording on {display.identifier}; Ctrl+C stops and saves',
            flush=True,
        )
        session, interrupted = record_session(
            backend, display, duration or None, args.time_scale
        )
        label = 'Interrupted native recording' if interrupted else 'Native recording'
    save_session(args.out, session)
    print(f'{label} saved: {args.out} ({len(session.events)} events)')
    return 130 if interrupted else 0


def _play(args: argparse.Namespace) -> int:
    from maus.application.playback import (
        PlaybackControl,
        PlaybackEngine,
        PlaybackOptions,
    )
    from maus.application.storage import load_session

    session = load_session(args.file)
    options = PlaybackOptions(args.speed, args.start_ms, args.end_ms, args.loop)
    control = PlaybackControl()
    backend: NativeBackend
    if args.dry_run:
        if args.display:
            raise ValueError(
                '--display is unavailable during --dry-run (no native probing)'
            )
        backend = DryRunBackend()
        screen = ScreenSpec(*session.header.resolution, *session.header.origin)
        label = 'Dry run'
    else:
        from maus.platforms import get_backend

        backend = get_backend()
        screen = select_display(backend, args.display).screen
        label = 'Native playback'
    print(f'{label} started; Ctrl+C stops', flush=True)
    try:
        result = PlaybackEngine(backend).run(session, options, control, screen=screen)
    except KeyboardInterrupt:
        control.stop()
        print(f'{label} interrupted')
        return 130
    print(
        f'{label} {result.status}: {result.events_dispatched} events, '
        f'{result.loops_completed} loops'
    )
    return 130 if result.status == 'stopped' else 0


def _export(args: argparse.Namespace) -> int:
    from maus.application.storage import load_session

    if args.file.resolve() == args.out.resolve():
        raise ValueError('Export destination must differ from the original session')
    session = load_session(args.file)
    if args.format != 'mp4':
        from maus.application.export import export_session

        export_session(
            session,
            args.out,
            args.format,
            maus_executable=args.maus_executable,
            display_identifier=args.display,
        )
        print(f'{args.format} export saved: {args.out}')
        return 0
    from PySide6.QtWidgets import QApplication

    from maus.application.video import (
        VideoCancelled,
        VideoExportError,
        VideoOptions,
        export_video,
    )

    # Explicit offscreen application initializes fonts on the main thread; no
    # native backend or display-capture permissions are needed for the canvas.
    application = QApplication.instance() or QApplication(
        ['maus-video-export', '-platform', 'offscreen']
    )
    assert isinstance(application, QApplication)
    stopper = StopEvent()

    def interrupt(signum: int, frame: FrameType | None) -> None:
        stopper.set()

    previous_interrupt = signal.signal(signal.SIGINT, interrupt)
    try:
        result = export_video(
            session,
            args.out,
            VideoOptions(args.width, args.height, args.fps),
            stop=stopper,
        )
    except VideoCancelled as error:
        print(str(error), file=sys.stderr)
        return 130
    except VideoExportError as error:
        print(f'Error: {error}', file=sys.stderr)
        return 1
    finally:
        signal.signal(signal.SIGINT, previous_interrupt)
    print(
        f'MP4 reference canvas saved: {result.path} '
        f'({result.width}x{result.height}, {result.fps} fps, '
        f'{result.frames} frames, {result.duration_ms / 1000:.3f}s)'
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for both maus and strawberrymaus console scripts."""
    args = _parser().parse_args(argv)
    try:
        if args.command in (None, 'gui'):
            from maus.ui.app import main as gui_main

            gui_args: list[str] = []
            if args.command == 'gui':
                if args.session is not None:
                    gui_args.append(str(args.session))
                if args.smoke_test:
                    gui_args.append('--smoke-test')
            return gui_main(gui_args)
        if args.command == 'record':
            return _record(args)
        if args.command == 'play':
            return _play(args)
        if args.command == 'export':
            return _export(args)
        from maus.application.storage import load_session

        session = load_session(args.file)
        if args.command == 'validate':
            print(f'Valid .maus {session.header.version}: {len(session.events)} events')
        elif args.command == 'summary':
            counts: dict[str, int] = {}
            for event in session.events:
                counts[event.action.type] = counts.get(event.action.type, 0) + 1
            print(
                json.dumps(
                    {
                        'version': session.header.version,
                        'resolution': session.header.resolution,
                        'origin': session.header.origin,
                        'duration_ms': session.header.duration,
                        'events': len(session.events),
                        'event_types': counts,
                        'tags': session.metadata.tags,
                        'description': session.metadata.description,
                    },
                    indent=2,
                )
            )
        return 0
    except (OSError, ValueError, NativeError, ImportError) as error:
        print(f'Error: {error}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('Interrupted', file=sys.stderr)
        return 130
