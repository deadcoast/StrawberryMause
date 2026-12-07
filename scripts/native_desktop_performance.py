"""Full Windows desktop timing; imported only by the opt-in native harness.

No product implementation is replaced: subclasses/wrappers observe the real
controller worker, journal append, DesktopApplication callback and widget paints.
Overlay samples count only when their actual live markers are painted. Superseded
movement samples remain recorded and explicitly fail all-input paint coverage.
"""

from __future__ import annotations

import ctypes as c
import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

from maus.application.recording_journal import RecordingJournal, read_recovery
from maus.domain.capture import RawMouseEvent
from maus.domain.geometry import ScreenSpec, normalized_to_pixel
from maus.domain.session import Event
from maus.platforms.base import NativeError
from maus.platforms.windows import POINT, WindowsBackend

if TYPE_CHECKING:
    from PySide6.QtCore import QPointF, QRectF
    from PySide6.QtGui import QRegion

    from maus.ui.window import MainWindow

if __package__:
    from .native_cycle_accounting import (
        CycleAccounting,
        application_class,
        trace,
        windows_thread_clock,
    )
    from .native_performance import (
        InputAttribution,
        TaggedAPI,
        await_ready,
        client_screen,
        guard,
        source_hashes,
        summarize,
        window_api,
    )
else:
    from native_cycle_accounting import (
        CycleAccounting,
        application_class,
        trace,
        windows_thread_clock,
    )
    from native_performance import (
        InputAttribution,
        TaggedAPI,
        await_ready,
        client_screen,
        guard,
        source_hashes,
        summarize,
        window_api,
    )

STAGES = ('hook', 'journal', 'ui', 'timeline', 'overlay')
Point = tuple[int, int]


def painted_node(point: QPointF, region: QRegion, viewport: QRectF) -> bool:
    """Credit only a node center included in this paint's actual clipped region.

    Center containment is conservative: a partially repainted node edge alone
    cannot certify display of the new sample. QRegion preserves dirty-region
    holes, unlike its bounding rectangle.
    """
    return viewport.contains(point) and region.contains(point.toPoint())


@dataclass
class StageAccounting:
    first: dict[str, dict[Point, int]] = field(
        default_factory=lambda: {stage: {} for stage in STAGES}
    )
    counts: dict[str, Counter[Point]] = field(
        default_factory=lambda: {stage: Counter() for stage in STAGES}
    )

    def observe(self, stage: str, point: Point, timestamp_ns: int) -> None:
        self.counts[stage][point] += 1
        self.first[stage].setdefault(point, timestamp_ns)


def summarize_desktop(
    sent: list[tuple[int, int, int]],
    accounting: StageAccounting,
    *,
    recorded: int,
    cpu_seconds: float,
    wall_seconds: float,
    overlay_visible: bool,
    stimulus_seconds: float | None = None,
    cpu_denominator_seconds: float | None = None,
) -> dict[str, Any]:
    first = accounting.first
    expected = {(x, y) for x, y, _ in sent}
    combined = {
        point: max(when, first['overlay'][point])
        for point, when in first['timeline'].items()
        if point in first['overlay']
    }
    reports = {
        stage: summarize(
            sent=sent,
            hooks=first['hook'],
            paints=paints,
            recorded=recorded,
            cpu_seconds=cpu_seconds,
            wall_seconds=wall_seconds,
            stimulus_seconds=stimulus_seconds,
            cpu_denominator_seconds=cpu_denominator_seconds,
        )
        for stage, paints in (
            ('timeline', first['timeline']),
            ('overlay', first['overlay']),
            ('combined', combined),
        )
    }
    diagnostics = {
        stage: {
            'unique': len(first[stage]),
            'observations': sum(accounting.counts[stage].values()),
            'missing': [
                list(point) for point in sorted(expected - first[stage].keys())
            ],
            'unexpected': [
                list(point) for point in sorted(first[stage].keys() - expected)
            ],
            'duplicates': [
                list(point)
                for point, count in accounting.counts[stage].items()
                if count > 1
            ],
        }
        for stage in STAGES
    }
    exact = all(
        not diagnostics[stage][issue]
        for stage in ('hook', 'journal', 'ui')
        for issue in ('missing', 'unexpected', 'duplicates')
    )
    ordered = all(
        ns
        <= first['hook'][point]
        <= first['journal'][point]
        <= first['ui'][point]
        <= min(first['timeline'][point], first['overlay'][point])
        for x, y, ns in sent
        for point in ((x, y),)
        if all(point in first[stage] for stage in STAGES)
    )
    gates = dict(reports['combined']['gates'])
    gates['sustained_120hz'] = (
        exact
        and recorded == len(sent)
        and reports['combined']['observed_capture_hz'] >= 120
        and reports['combined']['cadence_120hz_valid']
    )
    gates['complete_delivery'] = gates['complete_delivery'] and exact
    gates['send_to_paint_under_10ms'] = (
        gates['send_to_paint_under_10ms'] and exact and ordered and overlay_visible
    )
    gates['overlay_visible'] = overlay_visible
    gates['stage_order_valid'] = ordered
    return {
        **reports,
        'stages': diagnostics,
        'gates': gates,
        'stage_order_valid': ordered,
        'samples_ns': [
            {
                'point': [x, y],
                'send': ns,
                **{stage: first[stage].get((x, y)) for stage in STAGES},
            }
            for x, y, ns in sent
        ],
    }


def _launch(config: Path) -> subprocess.Popen[str]:
    child = subprocess.Popen(
        [
            getattr(sys, '_base_executable', sys.executable),
            str(Path(__file__).with_name('native_performance.py')),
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
    assert child.stdout is not None
    await_ready(child)
    return child


def _points(user: c.CDLL, window: MainWindow, count: int) -> list[Point]:
    """Convert Qt client coordinates to physical pixels, including scaled displays."""
    from PySide6.QtCore import QPoint

    bounds = client_screen(user, int(window.winId()))
    timeline = window.timeline
    columns = min(500, timeline.width() - 40)
    if columns <= 0 or count // columns + 25 >= timeline.height():
        raise NativeError('Owned target timeline is too small for unique samples')
    result = []
    for index in range(count):
        point = timeline.mapTo(
            window, QPoint(20 + index % columns, 20 + index // columns)
        )
        result.append(
            (
                bounds.origin_x + round(point.x() * bounds.width / window.width()),
                bounds.origin_y + round(point.y() * bounds.height / window.height()),
            )
        )
    if len(set(result)) != count:
        raise NativeError('Target mapping does not provide unique physical coordinates')
    return result


def check_desktop(
    duration: float,
    rate: int,
    *,
    diagnostic_cycles: bool = False,
    diagnostic_notify: bool = False,
) -> dict[str, Any]:
    import math

    from PySide6.QtCore import QEvent, QEventLoop, QRectF, Qt, QTimer, Slot
    from PySide6.QtGui import QPaintEvent
    from PySide6.QtWidgets import QApplication

    import maus.application.controller as controller_module
    from maus.application.controller import DesktopController
    from maus.ui.app import DesktopApplication
    from maus.ui.overlay import BerryOverlay
    from maus.ui.theme import apply_theme
    from maus.ui.timeline import TimelineView
    from maus.ui.window import MainWindow

    if (
        sys.platform != 'win32'
        or not math.isfinite(duration)
        or not 1 <= duration <= 20
    ):
        raise ValueError('Full desktop trial requires Windows and 1..20 seconds')
    if rate not in (120, 150) or duration * rate > 3000:
        raise ValueError('Use 120 or 150 Hz with at most 3000 events')
    if diagnostic_notify and not diagnostic_cycles:
        raise ValueError('Notification diagnosis requires cycle accounting')
    hashes = source_hashes(desktop=True)
    cycles = CycleAccounting(windows_thread_clock()) if diagnostic_cycles else None
    if cycles is not None:
        cycles.active = False
    paint_regions: dict[str, dict[str, int]] = {}
    accounting = StageAccounting()
    thread_cpu: dict[str, float] = {}
    operation_cpu: defaultdict[str, float] = defaultdict(float)
    pending: dict[Point, Event] = {}
    errors: list[str] = []
    tag = secrets.randbits(31) | 1
    attribution = InputAttribution(tag)

    def location(event: Event) -> Point:
        return normalized_to_pixel(event.grid.x, event.grid.y, screen)

    class TimedBackend(WindowsBackend):
        def capture(
            self,
            emit: Callable[[RawMouseEvent], None],
            stop: threading.Event,
            duration_ms: int | None = None,
        ) -> None:
            @trace(cycles, 'hook.callback')
            def observed(raw: RawMouseEvent) -> None:
                accounting.observe(
                    'hook', (int(raw.x), int(raw.y)), time.perf_counter_ns()
                )
                emit(raw)

            start = time.thread_time()
            try:
                super().capture(observed, stop, duration_ms)
            finally:
                thread_cpu['native_hook_lifetime'] = time.thread_time() - start

    class TimedController(DesktopController):
        def _start_worker(self, work: Callable[[], None], name: str) -> None:
            def measured() -> None:
                start = time.thread_time()
                try:
                    work()
                finally:
                    thread_cpu['controller_worker_lifetime'] = (
                        time.thread_time() - start
                    )

            super()._start_worker(measured, name)

    class TimedJournal(RecordingJournal):
        @trace(cycles, 'journal.append')
        def append(self, event: Event) -> None:
            start = time.thread_time()
            super().append(event)
            accounting.observe('journal', location(event), time.perf_counter_ns())
            operation_cpu['journal_append_in_worker'] += time.thread_time() - start

    class TimedDesktop(DesktopApplication):
        @Slot(object)
        @trace(cycles, 'capture.callback')
        def _capture(self, batch: tuple[Event, ...]) -> None:
            start = time.thread_time()
            for event in batch:
                point = location(event)
                accounting.observe('ui', point, time.perf_counter_ns())
                pending[point] = event
            super()._capture(batch)
            operation_cpu['desktop_capture_callback_on_gui'] += (
                time.thread_time() - start
            )

    original_timeline_paint = TimelineView.paintEvent
    original_overlay_paint = BerryOverlay.paintEvent
    original_main_event = MainWindow.event
    original_overlay_event = BerryOverlay.event

    def record_region(
        label: str, view: TimelineView | BerryOverlay, event: QPaintEvent
    ) -> None:
        if cycles is None or not cycles.active:
            return
        rect = event.region().boundingRect().intersected(view.rect())
        ratio = view.devicePixelRatioF()
        pixels = round(rect.width() * rect.height() * ratio * ratio)
        row = paint_regions.setdefault(
            label,
            {
                'count': 0,
                'sum_bounding_pixels': 0,
                'max_bounding_pixels': 0,
                'full_widget_pixels': round(
                    view.width() * view.height() * ratio * ratio
                ),
            },
        )
        row['count'] += 1
        row['sum_bounding_pixels'] += pixels
        row['max_bounding_pixels'] = max(row['max_bounding_pixels'], pixels)

    def main_event(view: MainWindow, event: QEvent) -> bool:
        if event.type() != QEvent.Type.UpdateRequest:
            return original_main_event(view, event)
        assert cycles is not None
        with cycles.measure('main.update_request'):
            return original_main_event(view, event)

    def overlay_event(view: BerryOverlay, event: QEvent) -> bool:
        if event.type() != QEvent.Type.UpdateRequest:
            return original_overlay_event(view, event)
        assert cycles is not None
        with cycles.measure('overlay.update_request'):
            return original_overlay_event(view, event)

    @trace(cycles, 'timeline.paint')
    def timeline_paint(view: TimelineView, event: QPaintEvent) -> None:
        start = time.thread_time()
        original_timeline_paint(view, event)
        if diagnostic_cycles:
            record_region('timeline', view, event)
        if view.isVisible():
            now = time.perf_counter_ns()
            margin = view._node_size / 2 + 7
            viewport = QRectF(72 - margin, 36, view._span() + margin * 2, 180)
            for point, node in tuple(pending.items()):
                if (
                    view._offset <= node.time <= view._offset + view._window
                    and painted_node(view._node_point(node), event.region(), viewport)
                ):
                    accounting.observe('timeline', point, now)
                    pending.pop(point)
        operation_cpu['timeline_paint_on_gui'] += time.thread_time() - start

    @trace(cycles, 'overlay.paint')
    def overlay_paint(view: BerryOverlay, event: QPaintEvent) -> None:
        start = time.thread_time()
        original_overlay_paint(view, event)
        if diagnostic_cycles:
            record_region('overlay', view, event)
        if view.isVisible() and view._live:
            now = time.perf_counter_ns()
            for node in view._live_nodes.values():
                point = location(node)
                if point not in accounting.first['overlay'] and painted_node(
                    view._point(node.grid), event.region(), QRectF(view.rect())
                ):
                    accounting.observe('overlay', point, now)
        operation_cpu['overlay_paint_on_gui'] += time.thread_time() - start

    backend, user = TimedBackend(ignore_injected=False), window_api()
    backend._api = TaggedAPI(tag, attribution=attribution)
    displays = backend.displays()
    display = next((item for item in displays if item.primary), displays[0])
    screen: ScreenSpec = display.screen
    before = POINT()
    if not user.GetCursorPos(c.byref(before)):
        raise NativeError('Cannot preserve pointer; no stimulus sent')
    instance = QApplication.instance()
    if diagnostic_notify and instance is not None:
        raise NativeError(
            'Notification diagnosis requires a fresh QApplication process'
        )
    app_type = application_class(cycles if diagnostic_notify else None)
    app = instance if isinstance(instance, QApplication) else app_type([])
    if app.platformName() != 'windows':
        raise NativeError('Full desktop native trial requires QT_QPA_PLATFORM=windows')
    apply_theme(app)
    qt_events: list[tuple[str, int]] = []
    app.lastWindowClosed.connect(
        lambda: qt_events.append(('lastWindowClosed', time.perf_counter_ns()))
    )
    app.aboutToQuit.connect(
        lambda: qt_events.append(('aboutToQuit', time.perf_counter_ns()))
    )
    child: subprocess.Popen[str] | None = None
    started_cpu = started_wall = started_gui = None
    config: Path | None = None
    stopping = False
    loop_exit: dict[str, Any] = {}
    with (
        tempfile.TemporaryDirectory(prefix='maus-native-desktop-') as temporary,
        ExitStack() as scope,
    ):
        scope.enter_context(
            patch.object(controller_module, 'RecordingJournal', TimedJournal)
        )
        scope.enter_context(patch.object(TimelineView, 'paintEvent', timeline_paint))
        scope.enter_context(patch.object(BerryOverlay, 'paintEvent', overlay_paint))
        if diagnostic_cycles:
            scope.enter_context(patch.object(MainWindow, 'event', main_event))
            scope.enter_context(patch.object(BerryOverlay, 'event', overlay_event))
        controller = TimedController(backend, displays, Path(temporary) / 'recovery')
        desktop = TimedDesktop(controller)
        controller.errorOccurred.connect(errors.append)
        try:
            # Controlled target stacking only; the actual overlay remains above it.
            desktop.window.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
            qt_screen = next(
                (
                    item
                    for item in app.screens()
                    if item.name() in (display.identifier, display.name)
                ),
                app.primaryScreen(),
            )
            if qt_screen is None:
                raise NativeError('No Qt screen for the owned test window')
            available = qt_screen.availableGeometry()
            desktop.window.move(available.left() + 40, available.top() + 40)
            desktop.window.show()
            desktop.window.raise_()
            desktop.window.activateWindow()
            desktop.overlay.setVisible(True)
            settled = time.monotonic() + 0.2
            while time.monotonic() < settled:
                app.processEvents()
                time.sleep(0.005)
            points = _points(user, desktop.window, int(duration * rate))
            hwnd = int(desktop.window.winId())
            for point in points:
                if not screen.contains(*point):
                    raise NativeError(
                        'Owned window is outside the selected native display'
                        f': point={point}, screen={screen}'
                    )
                guard(user, hwnd, os.getpid(), point)
            controller.record()
            ready_until = time.monotonic() + 3
            while not backend._hook_refs and time.monotonic() < ready_until:
                app.processEvents()
                time.sleep(0.005)
            if not backend._hook_refs:
                raise NativeError(
                    'Controller native hook did not become ready: ' + '; '.join(errors)
                )
            config = Path(temporary) / 'stimulus.json'
            config.write_text(
                json.dumps(
                    {
                        'pid': os.getpid(),
                        'hwnd': hwnd,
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
            child = _launch(config)
            assert child.stdin is not None
            started_cpu, started_wall, started_gui = (
                time.process_time(),
                time.perf_counter(),
                time.thread_time(),
            )
            if cycles is not None:
                cycles.active = True
            attribution.begin(duration)
            child.stdin.write('GO\n')
            child.stdin.flush()
            timer = QTimer()
            timer.setInterval(10)
            loop = QEventLoop()
            stopping = False

            def poll() -> None:
                nonlocal stopping
                assert child is not None
                try:
                    if attribution.abort_if_foreign(child, controller.stop):
                        stopping = True
                        errors.append(
                            'Foreign low-level input invalidated measurement'
                        )
                except Exception as error:
                    errors.append(f'Owned stimulus cancellation failed: {error}')
                    loop.quit()
                    return
                if child.poll() is not None:
                    if not stopping:
                        stopping = True
                        controller.stop()
                    if (
                        not controller.busy
                        and controller._worker
                        and not controller._worker.is_alive()
                    ):
                        loop.quit()
                if time.perf_counter() - started_wall > duration + 5:
                    errors.append('Stimulus exceeded the bounded trial deadline')
                    controller.stop()
                    loop.quit()

            timer.timeout.connect(poll)
            timer.start()
            if cycles is None:
                loop.exec()
            else:
                with cycles.measure('gui.event_loop'):
                    loop.exec()
            timer.stop()
            loop_exit = {
                'elapsed_seconds': time.perf_counter() - started_wall,
                'state': controller.state,
                'stopping': stopping,
                'worker_alive': bool(
                    controller._worker and controller._worker.is_alive()
                ),
                'journal': str(controller._journal),
            }
            # End only this timed event loop. QApplication.quit would initiate
            # document close and correctly prompt to save the recording, outside
            # this timing experiment's scope. Detach close handling only now.
            desktop.window.removeEventFilter(desktop)
            controller.shutdown()
            attribution.end()
            controller.editor.mark_saved()
            app.processEvents()
            cpu_seconds, wall_seconds = (
                time.process_time() - started_cpu,
                time.perf_counter() - started_wall,
            )
            measurement_end_ns = time.perf_counter_ns()
            if cycles is not None:
                cycles.active = False
            thread_cpu['gui_measurement_window'] = time.thread_time() - started_gui
            if child.poll() is None:
                raise NativeError('Desktop stimulus or controller cleanup timed out')
            _, error = child.communicate(timeout=2)
            if child.returncode or errors:
                raise NativeError(
                    'Desktop recording failed: ' + error + '; '.join(errors)
                )
            if controller.busy or controller._journal is None:
                raise NativeError('Controller did not publish a completed recording')
            stimulus_result = json.loads(
                config.with_suffix('.result.json').read_text(encoding='utf-8')
            )
            sent = [tuple(item) for item in stimulus_result['sent']]
            recovery = read_recovery(controller._journal)
            if recovery.issues or recovery.session != controller.editor.session:
                raise NativeError(
                    'Controller journal recovery differs from final session'
                )
            report = summarize_desktop(
                sent,
                accounting,
                recorded=len(controller.editor.session.events),
                cpu_seconds=cpu_seconds,
                wall_seconds=wall_seconds,
                overlay_visible=desktop.overlay.isVisible(),
                stimulus_seconds=duration,
                cpu_denominator_seconds=duration,
            )
            report.update(
                mode='desktop',
                verified_at=datetime.now(UTC).isoformat(),
                source_sha256=hashes,
                source_stable=hashes == source_hashes(desktop=True),
                requested_rate_hz=rate,
                requested_duration_seconds=duration,
                measurement_wall_seconds=wall_seconds,
                post_stimulus_tail_seconds=(
                    measurement_end_ns - stimulus_result['completed_ns']
                )
                / 1e9,
                stimulus_timing=stimulus_result,
                cpu_denominator=(
                    'Intended stimulus duration; includes cleanup CPU overhead'
                ),
                thread_cpu_seconds=thread_cpu,
                nested_operation_cpu_seconds=dict(operation_cpu),
                journal_recovery_exact=True,
                journal_bytes=controller._journal.stat().st_size,
                overlay_geometry=[
                    desktop.overlay.x(),
                    desktop.overlay.y(),
                    desktop.overlay.width(),
                    desktop.overlay.height(),
                ],
                limitations=[
                    'Programmatic Windows loopback, not physical-device timing',
                    'Paint completion, not compositor or physical pixel measurement',
                    'Worker/hook CPU covers lifetimes; GUI CPU covers measured window',
                    'Nested operation CPU is part of thread totals, never added twice',
                    'Windows thread CPU clock is coarse; zero operation ticks are '
                    'below clock resolution and do not prove zero cost',
                    'Superseded overlay moves are recorded but not credited as painted',
                ],
            )
        except Exception as error:
            report = {
                'mode': 'desktop',
                'error': str(error),
                'gates': {'completed_without_error': False},
                'source_sha256': hashes,
                'source_stable': hashes == source_hashes(desktop=True),
                'verified_at': datetime.now(UTC).isoformat(),
                'stage_counts': {
                    key: len(value) for key, value in accounting.first.items()
                },
                'controller_state': controller.state,
                'worker_alive_at_failure': bool(
                    controller._worker and controller._worker.is_alive()
                ),
                'journal_path': str(controller._journal),
                'controller_errors': errors,
                'thread_cpu_seconds': thread_cpu,
                'nested_operation_cpu_seconds': dict(operation_cpu),
            }
            if started_cpu is not None and started_wall is not None:
                cpu_seconds = time.process_time() - started_cpu
                report.update(
                    process_cpu_seconds=cpu_seconds,
                    process_cpu_percent_one_core=cpu_seconds / duration * 100,
                    measurement_wall_seconds=time.perf_counter() - started_wall,
                )
            if config and config.with_suffix('.result.json').exists():
                report['stimulus_timing'] = json.loads(
                    config.with_suffix('.result.json').read_text(encoding='utf-8')
                )
        finally:
            if cycles is not None:
                cycles.active = False
            desktop.window.removeEventFilter(desktop)
            if child is not None and child.poll() is None:
                child.terminate()
                child.wait(timeout=2)
            worker_stopped = controller.shutdown()
            attribution.end()
            controller.editor.mark_saved()
            app.processEvents()
            backend.release_all()
            current = POINT()
            restored = bool(
                user.SetCursorPos(before.x, before.y)
                and user.GetCursorPos(c.byref(current))
                and (current.x, current.y) == (before.x, before.y)
            )
            controller.editor.mark_saved()
            desktop.window.close()
            desktop.overlay.close()
            app.processEvents()
    input_attribution = attribution.snapshot(expected_packets=int(duration * rate))
    report.update(
        requested_rate_hz=rate,
        requested_duration_seconds=duration,
        cpu_denominator_seconds=duration,
        input_attribution=input_attribution,
        attribution_notes=[
            'All low-level input from GO through explicit capture completion '
            'is counted '
            'before nonce filtering; foreign input invalidates timing and stops '
            'only the owned stimulus and recording. Input is never suppressed.',
            'First32 foreign samples retain time/message/flags/tag-match only. '
            'The planned deadline never ends monitoring. Setup and cursor restoration '
            'are excluded; CPU denominator remains requested '
            'duration. Earlier artifacts without this gate prove tagged delivery '
            'but cannot establish absence of unrelated GUI input.',
        ],
        event_loop_exit=loop_exit,
        qt_events=qt_events,
        pointer_restored=restored,
        capture_worker_stopped=worker_stopped,
        hook_removed=not backend._hook_refs,
        owned_input_released=not backend._owned_buttons
        and not backend._owned_modifiers,
    )
    report['gates']['no_unattributed_input'] = input_attribution[
        'no_unattributed_input'
    ]
    report['gates']['authored_input_count_matches'] = input_attribution[
        'authored_count_matches'
    ]
    report['acceptance_passed'] = all(report['gates'].values()) and all(
        report[key]
        for key in (
            'source_stable',
            'pointer_restored',
            'capture_worker_stopped',
            'hook_removed',
            'owned_input_released',
        )
    )
    if cycles is not None:
        report.update(
            diagnostic_only=True,
            diagnostic_notify=diagnostic_notify,
            acceptance_passed=False,
            cycle_accounting=cycles.snapshot(),
            paint_regions=paint_regions,
            cycle_interpretation=(
                'Raw per-thread CPU cycles, not seconds; UpdateRequest includes '
                'backing-store work. Its exclusive cycles exclude nested observed '
                'paint handlers, but do not isolate the native upload API itself. '
                'Probe overhead is retained. Instrumented results are not acceptance.'
                ' With notify instrumentation, notification exclusive cycles exclude '
                'nested measured work and GUI loop exclusive cycles are outside notify.'
            ),
        )
    return report
