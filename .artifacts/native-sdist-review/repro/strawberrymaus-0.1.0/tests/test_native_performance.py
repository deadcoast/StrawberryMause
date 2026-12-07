"""Pure reporting gates; these tests never dispatch desktop input."""

import ctypes as c
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scripts.native_performance import summarize


def test_input_attribution_bounds_time_samples_and_preserves_privacy() -> None:
    from scripts.native_performance import InputAttribution

    ticks = [100]
    attribution = InputAttribution(77, clock=lambda: ticks[0])
    attribution.observe(0x200, 0, 99)  # Setup is outside the measurement.
    attribution.begin(1)
    attribution.observe(0x200, 1, 77)
    for _ in range(40):
        attribution.observe(0x20A, 0, 99)
    ticks[0] += 1_000_000_000
    attribution.observe(0x200, 0, 99)  # Planned deadline is not actual completion.
    attribution.end()
    attribution.observe(0x200, 0, 99)  # Cleanup is outside the measurement.
    report = attribution.snapshot()
    assert report['authored'] == 1
    assert report['foreign'] == 41
    assert report['no_unattributed_input'] is False
    assert len(report['first_foreign_samples']) == 32
    assert report['first_foreign_samples'][0] == {
        'timestamp_ns': 100, 'native_message': 0x20A,
        'injected_flags': 0, 'authored_tag_match': False,
    }


def test_attribution_includes_late_foreign_input_until_explicit_end() -> None:
    from scripts.native_performance import InputAttribution

    ticks = [100]
    attribution = InputAttribution(77, clock=lambda: ticks[0])
    attribution.begin(1)
    ticks[0] = 1_000_000_101
    attribution.observe(0x20A, 0, 99)
    attribution.end()
    original = attribution.snapshot()
    assert original['foreign'] == 1
    assert not original['no_unattributed_input']
    assert original['planned_end_ns'] == 1_000_000_100
    assert original['end_ns_exclusive'] == ticks[0]
    ticks[0] += 1000
    attribution.observe(0x200, 0, 99)
    attribution.end()  # End is idempotent and must not extend the interval.
    assert attribution.snapshot() == original


def test_attribution_requires_every_authored_packet_including_late_delivery() -> None:
    from scripts.native_performance import InputAttribution

    ticks = [100]
    attribution = InputAttribution(77, clock=lambda: ticks[0])
    attribution.begin(1)
    attribution.observe(0x200, 1, 77)
    assert not attribution.snapshot(expected_packets=2)['authored_count_matches']
    ticks[0] += 1_000_000_001
    attribution.observe(0x200, 1, 77)
    attribution.end()
    report = attribution.snapshot(expected_packets=2)
    assert report['authored_count_matches']
    assert report['no_unattributed_input']
    assert report['expected_packets'] == report['authored'] == 2
    assert not attribution.snapshot(expected_packets=3)['authored_count_matches']


def test_tagged_hook_observes_foreign_input_without_suppressing_chain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from collections.abc import Callable

    from maus.platforms.windows import MSLLHOOKSTRUCT, _Win32
    from scripts.native_performance import InputAttribution, TaggedAPI

    callbacks: list[Callable[[int, int, int], int]] = []
    chained: list[int] = []
    accepted: list[int] = []
    monkeypatch.setattr(_Win32, '__init__', lambda self: None)

    def install(
        self: _Win32, callback: Callable[[int, int, int], int],
    ) -> tuple[int, object]:
        callbacks.append(callback)
        return 1, callback

    def next_hook(self: _Win32, code: int, message: int, pointer: int) -> int:
        chained.append(message)
        return 29

    monkeypatch.setattr(_Win32, 'install_hook', install)
    monkeypatch.setattr(_Win32, 'next_hook', next_hook)
    attribution = InputAttribution(77, clock=lambda: 100)
    api = TaggedAPI(77, attribution=attribution)

    def receive(code: int, message: int, pointer: int) -> int:
        accepted.append(message)
        return api.next_hook(code, message, pointer)

    api.install_hook(receive)
    callback = callbacks[0]
    raw = MSLLHOOKSTRUCT()
    raw.dwExtraInfo = 77
    raw.flags = 1
    attribution.begin(1)
    assert callback(0, 0x200, c.addressof(raw)) == 29
    raw.dwExtraInfo = 99
    raw.flags = 0
    assert callback(0, 0x200, c.addressof(raw)) == 29
    assert callback(0, 0x20A, c.addressof(raw)) == 29
    assert callback(-1, 0x20A, 0) == 29  # Never dereference negative-code data.
    attribution.end()
    assert callback(0, 0x200, c.addressof(raw)) == 29
    assert accepted == [0x200]
    assert chained == [0x200, 0x200, 0x20A, 0x20A, 0x200]
    assert attribution.snapshot()['authored'] == 1
    assert attribution.snapshot()['foreign'] == 2


def test_foreign_input_stops_only_owned_child_and_controller_once() -> None:
    from scripts.native_performance import InputAttribution

    attribution = InputAttribution(77, clock=lambda: 100)
    stops: list[bool] = []
    child = subprocess.Popen(
        [sys.executable, '-c', 'import time; time.sleep(10)'],
        text=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    try:
        def stop() -> None:
            stops.append(True)
        assert not attribution.abort_if_foreign(child, stop)
        attribution.begin(1)
        attribution.observe(0x200, 1, 77)
        assert not attribution.abort_if_foreign(child, stop)
        assert child.poll() is None
        attribution.observe(0x20A, 0, 99)
        assert attribution.abort_if_foreign(child, stop)
        child.wait(timeout=3)
        assert not attribution.abort_if_foreign(child, stop)
        assert stops == [True]
        assert attribution.snapshot()['abort_requested'] is True
    finally:
        attribution.end()
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=3)


def test_attribution_requires_fresh_valid_measured_window() -> None:
    from scripts.native_performance import InputAttribution

    attribution = InputAttribution(77)
    assert not attribution.snapshot()['no_unattributed_input']
    for invalid in (0, -1, float('nan'), float('inf')):
        with pytest.raises(ValueError, match='positive finite'):
            attribution.begin(invalid)
    attribution.begin(1)
    with pytest.raises(ValueError, match='fresh'):
        attribution.begin(1)


def test_cycle_accounting_keeps_nested_exclusive_work_and_threads_separate() -> None:
    from scripts.native_cycle_accounting import CycleAccounting

    thread, clocks = [1], {1: 0, 2: 0}
    accounting = CycleAccounting(lambda: clocks[thread[0]], lambda: thread[0])
    with accounting.measure('window.update'):
        clocks[1] = 10
        with accounting.measure('paint'):
            clocks[1] = 25
        clocks[1] = 30
        thread[0] = 2
        with accounting.measure('journal'):
            clocks[2] = 7
        thread[0] = 1
        clocks[1] = 40
    rows = accounting.snapshot()
    assert rows['1']['window.update'] == {
        'count': 1,
        'inclusive_cycles': 40,
        'exclusive_cycles': 25,
        'maximum_inclusive_cycles': 40,
    }
    assert rows['1']['paint']['exclusive_cycles'] == 15
    assert rows['2']['journal']['exclusive_cycles'] == 7
    assert sum(row['exclusive_cycles'] for row in rows['1'].values()) == 40


def test_cycle_accounting_unwinds_exceptions_and_accumulates_repeated_calls() -> None:
    from scripts.native_cycle_accounting import CycleAccounting

    ticks = iter((0, 4, 10, 15))
    accounting = CycleAccounting(lambda: next(ticks), lambda: 1)
    with pytest.raises(RuntimeError, match='controlled'):
        with accounting.measure('paint'):
            raise RuntimeError('controlled')
    with accounting.measure('paint'):
        pass
    assert accounting.snapshot()['1']['paint'] == {
        'count': 2,
        'inclusive_cycles': 9,
        'exclusive_cycles': 9,
        'maximum_inclusive_cycles': 5,
    }


def test_cycle_accounting_rejects_impossible_counter_order() -> None:
    from scripts.native_cycle_accounting import CycleAccounting

    ticks = iter((10, 9))
    accounting = CycleAccounting(lambda: next(ticks), lambda: 1)
    with pytest.raises(ValueError, match='counter'):
        with accounting.measure('paint'):
            pass


def test_disabled_cycles_preserve_callable_and_do_not_read_clock() -> None:
    from scripts.native_cycle_accounting import CycleAccounting, trace

    def identity(value: int) -> int:
        return value

    assert trace(None, 'disabled')(identity) is identity
    accounting = CycleAccounting(lambda: pytest.fail('inactive clock read'))
    accounting.active = False
    assert trace(accounting, 'inactive')(identity)(7) == 7
    assert accounting.snapshot() == {}


def test_diagnostic_cli_is_explicitly_desktop_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import native_performance

    monkeypatch.setattr('sys.argv', ['native_performance', '--diagnostic-cycles'])
    with pytest.raises(SystemExit) as result:
        native_performance.main()
    assert result.value.code == 2


def test_notify_event_buckets_are_stable_and_custom_types_are_bounded() -> None:
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication

    from scripts.native_cycle_accounting import application_class, event_bucket

    assert application_class(None) is QApplication
    assert event_bucket(int(QEvent.Type.MetaCall)) == 'notify.MetaCall[43]'
    assert event_bucket(int(QEvent.Type.MouseMove)) == 'notify.MouseMove[5]'
    assert event_bucket(int(QEvent.Type.HoverMove)) == 'notify.HoverMove[129]'
    assert event_bucket(int(QEvent.Type.LayoutRequest)) == 'notify.LayoutRequest[76]'
    assert event_bucket(12345) == event_bucket(65432) == 'notify.User'
    assert event_bucket(-1) == 'notify.Other'


def test_notify_subclass_preserves_real_delivery_and_nested_scopes() -> None:
    code = """
import itertools
from PySide6.QtCore import QObject, QEvent, QCoreApplication
from scripts.native_cycle_accounting import CycleAccounting, application_class
ticks = itertools.count()
accounting = CycleAccounting(lambda: next(ticks))
accounting.active = False
app = application_class(accounting)([])
class Receiver(QObject):
    def event(self, event):
        with accounting.measure('receiver.work'):
            return True
receiver = Receiver()
accounting.active = True
with accounting.measure('loop'):
    assert QCoreApplication.sendEvent(receiver, QEvent(QEvent.Type.User))
accounting.active = False
rows = next(iter(accounting.snapshot().values()))
assert rows['notify.User']['count'] == 1
assert rows['receiver.work']['count'] == 1
assert rows['notify.User']['inclusive_cycles'] == 3
assert rows['notify.User']['exclusive_cycles'] == 2
assert rows['loop']['inclusive_cycles'] == 5
assert rows['loop']['exclusive_cycles'] == 2
"""
    result = subprocess.run(
        [sys.executable, '-c', code],
        env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'},
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_cleanup_tail_cannot_dilute_cpu_acceptance() -> None:
    report = summarize(
        sent=[(1, 1, 0), (2, 1, 5_000_000)],
        hooks={(1, 1): 1000, (2, 1): 5_001_000},
        paints={(1, 1): 2000, (2, 1): 5_002_000},
        recorded=2,
        cpu_seconds=0.06,
        wall_seconds=2,
        stimulus_seconds=0.01,
        cpu_denominator_seconds=1,
    )
    assert report['measured_wall_seconds'] == 2
    assert report['cpu_denominator_seconds'] == 1
    assert report['capture_cpu_percent_one_core'] == 6
    assert not report['gates']['cpu_under_5_percent']


@pytest.mark.parametrize(
    'startup', ['import time; time.sleep(10)', "print('INVALID', flush=True); input()"]
)
def test_child_startup_timeout_or_invalid_ready_terminates_child(startup: str) -> None:
    from maus.platforms.base import NativeError
    from scripts.native_performance import await_ready

    child = subprocess.Popen(
        [getattr(sys, '_base_executable', sys.executable), '-u', '-c', startup],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    started = time.monotonic()
    try:
        with pytest.raises(NativeError, match='startup deadline'):
            await_ready(child, timeout=0.1)
        assert time.monotonic() - started < 2
        assert child.poll() is not None
    finally:
        if child.poll() is None:
            child.terminate()
        child.communicate(timeout=2)


@pytest.mark.parametrize(
    'times',
    [
        [index * 1000 for index in range(120)],
        [
            index * 6_666_667 + (10_000_000 if index >= 75 else 0)
            for index in range(150)
        ],
    ],
)
def test_short_bursts_and_catchup_gaps_do_not_prove_sustained_capture(
    times: list[int],
) -> None:
    report = summarize(
        sent=[(index, 0, when) for index, when in enumerate(times)],
        hooks={(index, 0): when + 1000 for index, when in enumerate(times)},
        paints={(index, 0): when + 2000 for index, when in enumerate(times)},
        recorded=len(times),
        cpu_seconds=0.001,
        wall_seconds=1,
    )
    assert report['observed_capture_hz'] > 120
    assert report['gates']['send_to_paint_under_10ms']
    assert not report['gates']['sustained_120hz']


def test_cli_writes_failed_acceptance_and_returns_nonzero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import native_performance

    output = tmp_path / 'failed.json'
    monkeypatch.setattr('sys.argv', ['native_performance', '--output', str(output)])
    monkeypatch.setattr(
        native_performance,
        'check',
        lambda *args: {
            'acceptance_passed': False,
            'gates': {'cpu_under_5_percent': False},
        },
    )
    with pytest.raises(SystemExit) as stopped:
        native_performance.main()
    assert stopped.value.code == 1
    assert json.loads(output.read_text())['acceptance_passed'] is False


def test_paint_credit_requires_node_center_in_dirty_region_and_viewport() -> None:
    from PySide6.QtCore import QPointF, QRect, QRectF
    from PySide6.QtGui import QRegion

    from scripts.native_desktop_performance import painted_node

    dirty = QRegion(QRect(10, 10, 20, 20)) | QRegion(QRect(70, 10, 20, 20))
    viewport = QRectF(0, 0, 80, 80)
    assert painted_node(QPointF(20, 20), dirty, viewport)
    assert painted_node(QPointF(75, 20), dirty, viewport)
    # A bounding rectangle would incorrectly count the unpainted gap.
    assert not painted_node(QPointF(50, 20), dirty, viewport)
    assert not painted_node(QPointF(85, 20), dirty, viewport)
    assert not painted_node(QPointF(20, 50), dirty, viewport)
    assert not painted_node(QPointF(20, 20), QRegion(), viewport)


def test_desktop_accounting_requires_visible_overlay_and_uses_slower_paint() -> None:
    from scripts.native_desktop_performance import StageAccounting, summarize_desktop

    accounting = StageAccounting()
    for stage, when in (
        ('hook', 1),
        ('journal', 2),
        ('ui', 3),
        ('timeline', 4),
        ('overlay', 11_000_000),
    ):
        accounting.observe(stage, (10, 20), when)
    report = summarize_desktop(
        [(10, 20, 0)],
        accounting,
        recorded=1,
        cpu_seconds=0.01,
        wall_seconds=1,
        overlay_visible=True,
    )
    assert report['timeline']['send_to_paint_ms']['max'] == 0.000004
    assert report['overlay']['send_to_paint_ms']['max'] == 11.0
    assert report['combined']['send_to_paint_ms']['max'] == 11.0
    assert not report['gates']['send_to_paint_under_10ms']


def test_desktop_accounting_accepts_complete_ordered_delivery_and_later_repaints() -> (
    None
):
    from scripts.native_desktop_performance import StageAccounting, summarize_desktop

    accounting = StageAccounting()
    sent = [(10 + index, 20, index * 5_000_000) for index in range(3)]
    for x, y, when in sent:
        for index, stage in enumerate(
            ('hook', 'journal', 'ui', 'timeline', 'overlay'), 1
        ):
            accounting.observe(stage, (x, y), when + index * 1_000_000)
    accounting.observe('overlay', (10, 20), 200_000_000)
    report = summarize_desktop(
        sent,
        accounting,
        recorded=3,
        cpu_seconds=0.0001,
        wall_seconds=0.015,
        overlay_visible=True,
    )
    assert all(report['gates'].values())
    assert report['combined']['send_to_paint_ms']['max'] == 5.0
    assert report['stages']['overlay']['unique'] == 3
    assert report['stages']['overlay']['observations'] == 4


def test_desktop_accounting_does_not_credit_superseded_overlay_samples() -> None:
    from scripts.native_desktop_performance import StageAccounting, summarize_desktop

    accounting = StageAccounting()
    for point in ((10, 20), (11, 20)):
        for stage in ('hook', 'journal', 'ui', 'timeline'):
            accounting.observe(stage, point, 2_000_000)
    accounting.observe('overlay', (11, 20), 3_000_000)
    report = summarize_desktop(
        [(10, 20, 0), (11, 20, 1_000_000)],
        accounting,
        recorded=2,
        cpu_seconds=0.01,
        wall_seconds=1,
        overlay_visible=True,
    )
    assert report['combined']['missing_paint_coordinates'] == [[10, 20]]
    assert report['stages']['journal']['unique'] == 2
    assert not report['gates']['complete_delivery']


def test_desktop_accounting_rejects_duplicate_delivery_and_backward_stages() -> None:
    from scripts.native_desktop_performance import StageAccounting, summarize_desktop

    accounting = StageAccounting()
    for stage, when in (
        ('hook', 2),
        ('journal', 1),
        ('ui', 3),
        ('timeline', 4),
        ('overlay', 5),
        ('journal', 6),
    ):
        accounting.observe(stage, (10, 20), when)
    report = summarize_desktop(
        [(10, 20, 0)],
        accounting,
        recorded=1,
        cpu_seconds=0.01,
        wall_seconds=1,
        overlay_visible=False,
    )
    assert report['stages']['journal']['duplicates'] == [[10, 20]]
    assert not report['stage_order_valid']
    assert not report['gates']['complete_delivery']
    assert not report['gates']['overlay_visible']


def test_native_report_keeps_strict_targets_and_missing_observations() -> None:
    report = summarize(
        sent=[(1, 1, 0), (2, 1, 5_000_000)],
        hooks={(1, 1): 1_000_000, (2, 1): 6_000_000},
        paints={(1, 1): 9_999_999, (2, 1): 15_000_000},
        recorded=2,
        cpu_seconds=0.05,
        wall_seconds=1.0,
        stimulus_seconds=0.01,
    )
    assert report['send_to_paint_ms']['max'] == 10.0
    assert report['callback_to_paint_ms']['max'] == 9.0
    assert report['capture_cpu_percent_one_core'] == 5.0
    assert report['gates'] == {
        'complete_delivery': True,
        'sustained_120hz': True,
        'cpu_under_5_percent': False,
        'send_to_paint_under_10ms': False,
    }


def test_lost_events_cannot_appear_as_low_latency_acceptance() -> None:
    report = summarize(
        sent=[(1, 1, 0), (2, 1, 5_000_000)],
        hooks={(1, 1): 1_000_000},
        paints={(1, 1): 2_000_000},
        recorded=1,
        cpu_seconds=0.01,
        wall_seconds=1.0,
    )
    assert report['missing_hook_coordinates'] == [[2, 1]]
    assert report['missing_paint_coordinates'] == [[2, 1]]
    assert not report['gates']['complete_delivery']
    assert not report['gates']['sustained_120hz']
    assert not report['gates']['send_to_paint_under_10ms']


def test_impossible_negative_latency_is_rejected_as_measurement_error() -> None:
    report = summarize(
        sent=[(1, 1, 2_000_000)],
        hooks={(1, 1): 3_000_000},
        paints={(1, 1): 1_000_000},
        recorded=1,
        cpu_seconds=0.01,
        wall_seconds=1.0,
    )
    assert not report['gates']['send_to_paint_under_10ms']
    assert report['clock_order_valid'] is False
