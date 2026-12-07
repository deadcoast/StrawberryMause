"""Opt-in Windows native loopback timing against a process-owned Qt window.

The stimulus runs in a separate child process. Every move verifies the target's
parent PID and HWND ownership; no clicks, keys, or external session are replayed.
The timed application runs the real hook, recording service and TimelineView.
Paint completion is a software observation, not compositor/physical pixel proof.
Python perf_counter_ns is shared across Windows processes (Python >=3.10).
References: https://docs.python.org/3/library/time.html#time.perf_counter
https://learn.microsoft.com/en-us/windows/win32/winmsg/lowlevelmouseproc
https://doc.qt.io/qt-6/qwidget.html#paintEvent
"""

from __future__ import annotations

import argparse
import ctypes as c
import hashlib
import json
import math
import os
import queue
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from maus.application.recording import record_session
from maus.application.recording_journal import RecordingJournal, read_recovery
from maus.domain.capture import RawMouseEvent
from maus.domain.geometry import ScreenSpec, normalized_to_pixel, pixel_to_normalized
from maus.domain.session import Action, Event, Grid, MausDataMap
from maus.platforms.base import Display, NativeError
from maus.platforms.windows import (
    INPUT,
    MSLLHOOKSTRUCT,
    POINT,
    RECT,
    WindowsBackend,
    _Win32,
)


class InputAttribution:
    """Bounded provenance through explicit capture completion, without coordinates.

    Monitoring starts immediately before GO and ends explicitly after capture
    completion, including delivery after the planned deadline. Setup and pointer
    restoration are excluded. First32 foreign samples explain contamination without
    retaining a global input history. A foreign event is observed, never suppressed.
    """

    def __init__(
        self, tag: int, *, clock: Callable[[], int] = time.perf_counter_ns,
    ) -> None:
        self.tag = tag
        self.clock = clock
        self._lock = threading.Lock()
        self._start: int | None = None
        self._end: int | None = None
        self._planned_end = 0
        self._active = False
        self._authored = self._foreign = 0
        self._samples: list[dict[str, int | bool]] = []
        self.contaminated = threading.Event()
        self._abort_requested = False

    def begin(self, duration: float) -> None:
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError('Attribution requires a positive finite duration')
        with self._lock:
            if self._start is not None:
                raise ValueError('Use fresh attribution for each trial')
            self._start = self.clock()
            self._planned_end = self._start + round(duration * 1e9)
            self._active = True

    def end(self) -> None:
        with self._lock:
            if self._active:
                self._end = self.clock()
            self._active = False

    def observe(self, message: int, flags: int, tag: int) -> None:
        with self._lock:
            if not self._active:
                return
            now = self.clock()
            if self._start is None or now < self._start:
                return
            authored = tag == self.tag
            if authored:
                self._authored += 1
                return
            self._foreign += 1
            self.contaminated.set()
            if len(self._samples) < 32:
                self._samples.append({
                    'timestamp_ns': now, 'native_message': message,
                    'injected_flags': flags, 'authored_tag_match': authored,
                })

    def abort_if_foreign(
        self, child: subprocess.Popen[str], stop: Callable[[], None],
    ) -> bool:
        """Main-thread polling stops only the owned child and its controller."""
        if not self.contaminated.is_set() or self._abort_requested:
            return False
        self._abort_requested = True
        try:
            if child.poll() is None:
                child.terminate()
        finally:
            stop()
        return True

    def snapshot(self, *, expected_packets: int | None = None) -> dict[str, Any]:
        with self._lock:
            return {
                'start_ns': self._start, 'end_ns_exclusive': self._end,
                'planned_end_ns': self._planned_end,
                'authored': self._authored, 'foreign': self._foreign,
                'expected_packets': expected_packets,
                'authored_count_matches': expected_packets is not None
                and self._authored == expected_packets,
                'first_foreign_samples': [dict(row) for row in self._samples],
                'no_unattributed_input': self._end is not None
                and self._foreign == 0,
                'abort_requested': self._abort_requested,
            }


class TaggedAPI(_Win32):
    """Add a trial nonce and admit only that nonce at the native hook boundary."""

    def __init__(
        self, tag: int, *, attribution: InputAttribution | None = None,
    ) -> None:
        super().__init__()
        self.tag = tag
        self.attribution = attribution

    def send(self, packet: INPUT) -> None:
        if packet.type == 0:
            packet.mi.dwExtraInfo = self.tag
        super().send(packet)

    def install_hook(
        self, callback: Callable[[int, int, int], int]
    ) -> tuple[int, object]:
        def tagged(code: int, message: int, pointer: int) -> int:
            if code < 0:
                return self.next_hook(code, message, pointer)
            raw = c.cast(pointer, c.POINTER(MSLLHOOKSTRUCT)).contents
            if self.attribution is not None:
                self.attribution.observe(message, raw.flags, raw.dwExtraInfo)
            if raw.dwExtraInfo != self.tag:
                return self.next_hook(code, message, pointer)
            return callback(code, message, pointer)

        return super().install_hook(tagged)


def summarize(
    *,
    sent: list[tuple[int, int, int]],
    hooks: dict[tuple[int, int], int],
    paints: dict[tuple[int, int], int],
    recorded: int,
    cpu_seconds: float,
    wall_seconds: float,
    stimulus_seconds: float | None = None,
    cpu_denominator_seconds: float | None = None,
) -> dict[str, Any]:
    """Report all losses and strict bounds; missing samples never pass latency."""

    def distribution(samples: list[float]) -> dict[str, float | int | None]:
        ordered = sorted(samples)
        return {
            'count': len(ordered),
            'max': max(ordered) if ordered else None,
            **{
                f'p{p}': ordered[math.ceil(len(ordered) * p / 100) - 1]
                if ordered
                else None
                for p in (50, 95, 99)
            },
        }

    missing_hook = [[x, y] for x, y, _ in sent if (x, y) not in hooks]
    missing_paint = [[x, y] for x, y, _ in sent if (x, y) not in paints]
    complete = bool(sent) and not missing_hook and not missing_paint
    complete = complete and recorded == len(sent)
    delivery = [(paints[(x, y)] - ns) / 1e6 for x, y, ns in sent if (x, y) in paints]
    callback = [(paints[key] - ns) / 1e6 for key, ns in hooks.items() if key in paints]
    clock_valid = all(
        ns <= hooks[(x, y)] <= paints[(x, y)]
        for x, y, ns in sent
        if (x, y) in hooks and (x, y) in paints
    )
    hook_times = sorted(hooks.values())
    hz = (
        (len(hook_times) - 1) * 1e9 / (hook_times[-1] - hook_times[0])
        if len(hook_times) > 1 and hook_times[-1] > hook_times[0]
        else 0.0
    )
    cpu_window = (
        wall_seconds if cpu_denominator_seconds is None else cpu_denominator_seconds
    )
    cpu = cpu_seconds / cpu_window * 100
    cadence_duration = wall_seconds if stimulus_seconds is None else stimulus_seconds
    send_times = [ns for _, _, ns in sent]
    send_gaps = [b - a for a, b in zip(send_times, send_times[1:], strict=False)]
    hook_gaps = [b - a for a, b in zip(hook_times, hook_times[1:], strict=False)]
    minimum_span = max(0, cadence_duration - 1 / 120)
    sustained = (
        len(sent) >= math.ceil(cadence_duration * 120 - 1e-9)
        and len(hook_times) > 1
        and bool(send_gaps)
        and all(0 < gap <= 1e9 / 120 for gap in (*send_gaps, *hook_gaps))
        and send_times[-1] - send_times[0] >= minimum_span * 1e9 - 1
        and hook_times[-1] - hook_times[0] >= minimum_span * 1e9 - 1
    )
    return {
        'sent': len(sent),
        'hooked': len(hooks),
        'recorded': recorded,
        'painted': len(paints),
        'missing_hook_coordinates': missing_hook,
        'missing_paint_coordinates': missing_paint,
        'observed_capture_hz': hz,
        'send_interval_ms': distribution([gap / 1e6 for gap in send_gaps]),
        'hook_interval_ms': distribution([gap / 1e6 for gap in hook_gaps]),
        'stimulus_span_seconds': (send_times[-1] - send_times[0]) / 1e9
        if len(send_times) > 1
        else 0,
        'cadence_duration_seconds': cadence_duration,
        'cadence_120hz_valid': sustained,
        'send_to_paint_ms': distribution(delivery),
        'callback_to_paint_ms': distribution(callback),
        'capture_cpu_percent_one_core': cpu,
        'process_cpu_seconds': cpu_seconds,
        'measured_wall_seconds': wall_seconds,
        'cpu_denominator_seconds': cpu_window,
        'clock_order_valid': clock_valid,
        'gates': {
            'complete_delivery': complete,
            'sustained_120hz': complete and hz >= 120 and sustained,
            'cpu_under_5_percent': cpu < 5,
            'send_to_paint_under_10ms': complete and clock_valid and max(delivery) < 10,
        },
    }


def window_api() -> c.CDLL:
    user = c.WinDLL('user32', use_last_error=True)
    for name, arguments, result in (
        ('GetCursorPos', [c.POINTER(POINT)], c.c_int),
        ('SetCursorPos', [c.c_int, c.c_int], c.c_int),
        ('WindowFromPoint', [POINT], c.c_void_p),
        ('GetAncestor', [c.c_void_p, c.c_uint], c.c_void_p),
        ('GetWindowThreadProcessId', [c.c_void_p, c.POINTER(c.c_ulong)], c.c_ulong),
        ('GetClientRect', [c.c_void_p, c.POINTER(RECT)], c.c_int),
        ('ClientToScreen', [c.c_void_p, c.POINTER(POINT)], c.c_int),
    ):
        function = getattr(user, name)
        function.argtypes, function.restype = arguments, result
    return user


def client_screen(user: c.CDLL, hwnd: int) -> ScreenSpec:
    """Physical native client bounds; never mix Qt logical pixels with SendInput."""
    origin, bounds = POINT(), RECT()
    if not user.GetClientRect(hwnd, c.byref(bounds)) or not user.ClientToScreen(
        hwnd, c.byref(origin)
    ):
        raise NativeError('Cannot locate owned window client area')
    return ScreenSpec(
        bounds.right - bounds.left, bounds.bottom - bounds.top, origin.x, origin.y
    )


def await_ready(child: subprocess.Popen[str], timeout: float = 3.0) -> None:
    """Bound startup even when the helper never writes READY; reap failed children."""
    lines: queue.Queue[str] = queue.Queue()
    assert child.stdout is not None

    def read() -> None:
        assert child.stdout is not None
        lines.put(child.stdout.readline().strip())

    reader = threading.Thread(target=read, daemon=True, name='stimulus-ready')
    reader.start()
    try:
        if lines.get(timeout=timeout) != 'READY':
            raise NativeError('Stimulus startup failed before READY')
    except (queue.Empty, NativeError) as error:
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=2)
        reader.join(2)
        raise NativeError(
            'Stimulus did not become ready within startup deadline'
        ) from error


def guard(user: c.CDLL, hwnd: int, pid: int, point: tuple[int, int]) -> None:
    owner = c.c_ulong()
    user.GetWindowThreadProcessId(hwnd, c.byref(owner))
    window = user.WindowFromPoint(POINT(*point))
    if owner.value != pid or user.GetAncestor(window, 2) != hwnd:
        actual_owner = c.c_ulong()
        user.GetWindowThreadProcessId(window, c.byref(actual_owner))
        raise NativeError(
            'Own-window PID/point guard failed; stimulus stopped: '
            f'point={point}, expected_hwnd={hwnd}, expected_pid={pid}, '
            f'actual_hwnd={window}, actual_root={user.GetAncestor(window, 2)}, '
            f'actual_pid={actual_owner.value}'
        )


def stimulus(configuration: Path) -> None:
    config = json.loads(configuration.read_text(encoding='utf-8'))
    if config['pid'] != os.getppid():
        raise NativeError('Stimulus must be a direct child of the target process')
    screen = ScreenSpec(**config['screen'])
    backend, user = WindowsBackend(), window_api()
    backend._api = TaggedAPI(config['tag'])
    sent: list[tuple[int, int, int]] = []
    print('READY', flush=True)
    if sys.stdin.readline().strip() != 'GO':
        raise NativeError('Explicit parent start signal required')
    start = time.perf_counter()
    try:
        for index, coordinates in enumerate(config['points']):
            remaining = start + index / config['rate'] - time.perf_counter()
            if remaining > 0:
                time.sleep(remaining)
            point = (int(coordinates[0]), int(coordinates[1]))
            guard(user, config['hwnd'], config['pid'], point)
            if backend.stop_requested():
                raise NativeError('Escape stopped the native stimulus')
            event = Event(
                str(index),
                index,
                Grid(*pixel_to_normalized(*point, screen)),
                Action('move', 'left', ()),
            )
            sent.append((*point, time.perf_counter_ns()))
            backend.dispatch(event, screen)
        remaining = start + len(sent) / config['rate'] - time.perf_counter()
        if remaining > 0:
            time.sleep(remaining)
        configuration.with_suffix('.result.json').write_text(
            json.dumps(
                {
                    'sent': sent,
                    'scheduled_start_ns': round(start * 1e9),
                    'completed_ns': time.perf_counter_ns(),
                    'deadline_lateness_ns': [
                        ns - round((start + index / config['rate']) * 1e9)
                        for index, (_, _, ns) in enumerate(sent)
                    ],
                }
            ),
            encoding='utf-8',
        )
    finally:
        backend.release_all()


def check(duration: float, rate: int) -> dict[str, Any]:
    from PySide6.QtCore import QRectF, Qt, QTimer, Signal, Slot
    from PySide6.QtGui import QPaintEvent
    from PySide6.QtWidgets import QApplication

    from maus.ui.theme import apply_theme
    from maus.ui.timeline import TimelineView

    if __package__:
        from .native_desktop_performance import painted_node
    else:
        from native_desktop_performance import painted_node

    if not math.isfinite(duration) or not 1 <= duration <= 30 or not 120 <= rate <= 240:
        raise ValueError('Use 1..30 seconds and 120..240 Hz')
    if duration * rate > 3000:
        raise ValueError('Use at most 3000 events to avoid timeline node decimation')
    hashes = source_hashes()
    hooks: dict[tuple[int, int], int] = {}
    paints: dict[tuple[int, int], int] = {}
    queued: dict[tuple[int, int], Event] = {}
    errors: list[str] = []
    sessions: list[MausDataMap] = []
    stop = threading.Event()
    tag = secrets.randbits(31) | 1
    thread_cpu: dict[str, float] = {}
    journal_path = (
        Path(tempfile.gettempdir()) / f'maus-native-{secrets.token_hex(16)}.journal'
    )
    journals: list[RecordingJournal] = []

    class TimedBackend(WindowsBackend):
        def capture(
            self,
            emit: Callable[[RawMouseEvent], None],
            stop: threading.Event,
            duration_ms: int | None = None,
        ) -> None:
            def observed(raw: RawMouseEvent) -> None:
                point = (int(raw.x), int(raw.y))
                if point in expected:
                    hooks.setdefault(point, time.perf_counter_ns())
                    emit(raw)

            started = time.thread_time()
            try:
                super().capture(observed, stop, duration_ms)
            finally:
                thread_cpu['hook'] = time.thread_time() - started

    class TimedTimeline(TimelineView):
        batch = Signal(object)

        def __init__(self) -> None:
            super().__init__()
            self.batch.connect(self.accept)

        @Slot(object)
        def accept(self, batch: tuple[Event, ...]) -> None:
            for event in batch:
                queued[normalized_to_pixel(event.grid.x, event.grid.y, screen)] = event
            self.append_events(batch, batch[-1].time)

        def paintEvent(self, event: QPaintEvent) -> None:
            super().paintEvent(event)
            now = time.perf_counter_ns()
            margin = self._node_size / 2 + 7
            viewport = QRectF(72 - margin, 36, self._span() + margin * 2, 180)
            for point, node in tuple(queued.items()):
                if painted_node(self._node_point(node), event.region(), viewport):
                    paints.setdefault(point, now)
                    queued.pop(point)

    backend, user = TimedBackend(ignore_injected=False), window_api()
    backend._api = TaggedAPI(tag)
    before = POINT()
    if not user.GetCursorPos(c.byref(before)):
        raise NativeError('Cannot preserve original pointer; no input was sent')
    app = QApplication([])
    if app.platformName() != 'windows':
        raise NativeError('Native trial requires QT_QPA_PLATFORM=windows')
    apply_theme(app)
    target = TimedTimeline()
    target.setWindowTitle('StrawberryMaus owned native timing target')
    target.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
    target.setGeometry(120, 120, 760, 360)
    target.set_zoom(30000)

    def capture() -> None:
        started = time.thread_time()
        try:

            def began(initial: MausDataMap) -> None:
                journals.append(
                    RecordingJournal(
                        journal_path,
                        initial.header,
                        initial.metadata,
                        trusted_producer=True,
                    )
                )

            def progress(batch: tuple[Event, ...]) -> None:
                for event in batch:
                    journals[0].append(event)
                target.batch.emit(batch)

            session, _ = record_session(
                backend,
                display,
                None,
                stop=stop,
                on_started=began,
                on_progress=progress,
            )
            journals[0].close(session.header.duration, metadata=session.metadata)
            sessions.append(session)
        except Exception as error:
            errors.append(str(error))
            if journals:
                journals[0].abort()
        finally:
            thread_cpu['recording_service'] = time.thread_time() - started

    worker = threading.Thread(target=capture, name='measured-native-recording')
    child: subprocess.Popen[str] | None = None
    try:
        target.show()
        target.raise_()
        target.activateWindow()
        app.processEvents()
        screen = client_screen(user, int(target.winId()))
        count = int(duration * rate)
        points = [
            (screen.origin_x + 100 + i % 500, screen.origin_y + 80 + i // 500)
            for i in range(count)
        ]
        expected = set(points)
        display = Display('owned-timing-window', 'Owned timing window', screen)
        for point in points:
            if not screen.contains(*point):
                raise NativeError('Stimulus point outside owned physical client area')
            guard(user, int(target.winId()), os.getpid(), point)
        worker.start()
        ready_deadline = time.monotonic() + 3
        while not backend._hook_refs and time.monotonic() < ready_deadline:
            app.processEvents()
            time.sleep(0.005)
        if not backend._hook_refs:
            raise NativeError('Native hook did not become ready: ' + '; '.join(errors))
        with tempfile.TemporaryDirectory(prefix='maus-native-timing-') as temporary:
            config = Path(temporary) / 'stimulus.json'
            config.write_text(
                json.dumps(
                    {
                        'pid': os.getpid(),
                        'hwnd': int(target.winId()),
                        'points': points,
                        'rate': rate,
                        'tag': tag,
                        'screen': {
                            'width': screen.width,
                            'height': screen.height,
                            'origin_x': screen.origin_x,
                            'origin_y': screen.origin_y,
                        },
                    }
                ),
                encoding='utf-8',
            )
            child = subprocess.Popen(
                [
                    # Windows venv executables are redirectors that insert a
                    # parent process. Use the real interpreter plus these exact
                    # import paths so the strict direct-parent guard stays true.
                    getattr(sys, '_base_executable', sys.executable),
                    str(Path(__file__).resolve()),
                    '--stimulus',
                    str(config),
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env={**os.environ, 'PYTHONPATH': os.pathsep.join(sys.path)},
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            assert child.stdout is not None and child.stdin is not None
            await_ready(child)
            cpu_start, wall_start = time.process_time(), time.perf_counter()
            child.stdin.write('GO\n')
            child.stdin.flush()
            timer = QTimer()
            timer.setInterval(10)

            def poll() -> None:
                assert child is not None
                if (
                    child.poll() is not None
                    or time.perf_counter() - wall_start > duration + 5
                ):
                    app.quit()

            timer.timeout.connect(poll)
            timer.start()
            app.exec()
            timer.stop()
            if child.poll() is None:
                child.terminate()
                raise NativeError('Stimulus timeout; stopped owned helper')
            output, error = child.communicate(timeout=2)
            if child.returncode:
                raise NativeError('Stimulus failed: ' + error)
            stimulus_result = json.loads(
                config.with_suffix('.result.json').read_text(encoding='utf-8')
            )
            sent = [tuple(item) for item in stimulus_result['sent']]
        stop.set()
        if worker.ident is not None:
            worker.join(2)
        app.processEvents()
        cpu_seconds = time.process_time() - cpu_start
        wall_seconds = time.perf_counter() - wall_start
        measurement_end_ns = time.perf_counter_ns()
        if worker.is_alive() or errors or not sessions:
            raise NativeError('Recording did not cleanly finish: ' + '; '.join(errors))
        recovery = read_recovery(journal_path)
        if recovery.issues or recovery.session != sessions[0]:
            raise NativeError('Durable recording journal differs from captured session')
        report = summarize(
            sent=sent,
            hooks=hooks,
            paints=paints,
            recorded=len(sessions[0].events),
            cpu_seconds=cpu_seconds,
            wall_seconds=wall_seconds,
            stimulus_seconds=duration,
            cpu_denominator_seconds=duration,
        )
        report.update(
            verified_at=datetime.now(UTC).isoformat(),
            source_sha256=hashes,
            source_stable=hashes == source_hashes(),
            requested_rate_hz=rate,
            requested_duration_seconds=duration,
            measurement_wall_seconds=wall_seconds,
            measured_wall_seconds=wall_seconds,
            post_stimulus_tail_seconds=(
                measurement_end_ns - stimulus_result['completed_ns']
            )
            / 1e9,
            stimulus_timing=stimulus_result,
            cpu_denominator='Intended stimulus duration; includes cleanup CPU overhead',
            recording_journal='fsynced JSONL, trusted pipeline, 32-event batches',
            journal_recovery_exact=True,
            journal_bytes=journal_path.stat().st_size,
            logical_cpu_count=os.cpu_count(),
            python_version=sys.version,
            thread_cpu_seconds=thread_cpu,
            capture_threads_cpu_percent_one_core=(
                sum(thread_cpu.values()) / wall_seconds * 100
            ),
            process_cpu_percent_machine_normalized=(
                cpu_seconds / wall_seconds * 100 / (os.cpu_count() or 1)
            ),
            samples_ns=[
                {
                    'point': [x, y],
                    'send': ns,
                    'hook': hooks.get((x, y)),
                    'paint': paints.get((x, y)),
                }
                for x, y, ns in sent
            ],
            limitations=[
                'Programmatic Windows SendInput, not physical-device timing',
                'PaintEvent completion, not compositor or physical pixel latency',
                'Hook/recording/journal/TimelineView; excludes child stimulus CPU',
                'Legacy isolated mode filters recorded input by nonce but does '
                'not detect foreign GUI input; use desktop mode for attribution',
                'Short sustained trial; separate one-hour memory evidence required',
                'No macOS native performance evidence',
            ],
        )
    finally:
        if child is not None and child.poll() is None:
            child.terminate()
            child.wait(timeout=2)
        stop.set()
        if worker.ident is not None:
            worker.join(2)
        backend.release_all()
        current = POINT()
        restored = bool(
            user.SetCursorPos(before.x, before.y)
            and user.GetCursorPos(c.byref(current))
            and (current.x, current.y) == (before.x, before.y)
        )
        target.close()
        app.processEvents()
        journal_path.unlink(missing_ok=True)
    report['pointer_restored'] = restored
    report['capture_worker_stopped'] = not worker.is_alive()
    report['hook_removed'] = not backend._hook_refs
    report['owned_input_released'] = (
        not backend._owned_buttons and not backend._owned_modifiers
    )
    report['acceptance_passed'] = (
        report['source_stable']
        and restored
        and report['hook_removed']
        and report['capture_worker_stopped']
        and report['owned_input_released']
        and all(report['gates'].values())
    )
    return report


def source_hashes(*, desktop: bool = False) -> dict[str, str]:
    root = Path(__file__).resolve().parents[1]
    paths = [
        'scripts/native_performance.py',
        'scripts/native_desktop_performance.py',
        'scripts/native_cycle_accounting.py',
        'src/maus/platforms/windows.py',
        'src/maus/application/recording.py',
        'src/maus/application/recording_journal.py',
        'src/maus/application/recording_control.py',
        'src/maus/domain/capture.py',
        'src/maus/domain/geometry.py',
        'src/maus/domain/packed.py',
        'src/maus/domain/session.py',
        'src/maus/ui/timeline.py',
        'src/maus/ui/event_index.py',
        'src/maus/ui/theme.py',
    ]
    if desktop:
        paths += ['scripts/native_desktop_performance.py', 'pyproject.toml', 'uv.lock']
        paths += [
            path.relative_to(root).as_posix()
            for path in (root / 'src' / 'maus').rglob('*')
            if path.suffix in ('.py', '.json')
        ]
    return {
        path: hashlib.sha256((root / path).read_bytes()).hexdigest()
        for path in sorted(set(paths))
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stimulus', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--duration', type=float, default=5)
    parser.add_argument('--rate', type=int, default=150)
    parser.add_argument(
        '--desktop',
        action='store_true',
        help='Measure real DesktopController, full desktop and visible overlay',
    )
    parser.add_argument(
        '--diagnostic-cycles',
        action='store_true',
        help='Desktop only: attribute nested CPU cycles; never acceptance evidence',
    )
    parser.add_argument(
        '--diagnostic-notify',
        action='store_true',
        help='With diagnostic cycles: classify real Qt notification delivery by type',
    )
    parser.add_argument(
        '--output', type=Path, default=Path('.PACER/evidence/windows-performance.json')
    )
    args = parser.parse_args()
    if args.diagnostic_cycles and not args.desktop:
        parser.error('--diagnostic-cycles requires --desktop')
    if args.diagnostic_notify and not args.diagnostic_cycles:
        parser.error('--diagnostic-notify requires --diagnostic-cycles')
    if sys.platform != 'win32':
        parser.error('Native Windows desktop required')
    if args.stimulus:
        stimulus(args.stimulus)
    else:
        failed = False
        try:
            if args.desktop:
                if __package__:
                    from .native_desktop_performance import check_desktop
                else:
                    from native_desktop_performance import check_desktop
                report = check_desktop(
                    args.duration,
                    args.rate,
                    diagnostic_cycles=args.diagnostic_cycles,
                    diagnostic_notify=args.diagnostic_notify,
                )
            else:
                report = check(args.duration, args.rate)
        except Exception as error:
            failed = True
            report = {
                'acceptance_passed': False,
                'error': str(error),
                'source_sha256': source_hashes(desktop=args.desktop),
                'verified_at': datetime.now(UTC).isoformat(),
            }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
        print(
            json.dumps(
                {key: value for key, value in report.items() if key != 'samples_ns'},
                indent=2,
            )
        )
        if failed or not report.get('acceptance_passed', False):
            raise SystemExit(1)


if __name__ == '__main__':
    main()
