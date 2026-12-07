"""Pure fail-closed guard/report tests; never show windows or dispatch input."""

from __future__ import annotations

import ctypes as c
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from maus.platforms.base import NativeError
from scripts import native_overlay_check as probe


@pytest.mark.parametrize('change', [
    {'hwnd': 0}, {'root_hwnd': 11}, {'owner_pid': 21},
    {'title': 'foreign nonce'}, {'expected_title': ''},
])
def test_guard_rejects_wrong_window_process_or_nonce(change: dict[str, Any]) -> None:
    values: dict[str, Any] = dict(
        hwnd=10, root_hwnd=10, owner_pid=20, expected_hwnd=10,
        expected_pid=20, title='unique trial', expected_title='unique trial',
    )
    probe.validate_hit(**values)
    values.update(change)
    with pytest.raises(NativeError, match='no packet sent'):
        probe.validate_hit(**values)


def good_report() -> dict[str, Any]:
    return {'source_stable': True, 'native_monitor_count': 2,
            'native_monitor_identifiers': ['a', 'b'],
            'monitors': [{'aligned': True, 'projection_matches': True,
                          'native_identifier': identifier}
                         for identifier in ('a', 'b')],
            'hits': [{'matched': True, 'mode': mode, 'point': point}
                     for mode in ('record', 'edit') for point in probe.HIT_POINTS],
            'stimulus_requested': False, 'cleanup_passed': True}


@pytest.mark.parametrize('defect', ['source', 'monitor', 'projection', 'count',
                                   'missing_hit', 'wrong_hit', 'stimulus', 'error',
                                   'duplicate_hit', 'cleanup', 'cursor'])
def test_missing_or_failed_native_evidence_cannot_pass(defect: str) -> None:
    report = good_report()
    assert probe.summarize(report)
    if defect == 'source':
        report['source_stable'] = False
    elif defect == 'monitor':
        report['monitors'][0]['aligned'] = False
    elif defect == 'projection':
        report['monitors'][1]['projection_matches'] = False
    elif defect == 'count':
        report['monitors'].pop()
    elif defect == 'missing_hit':
        report['hits'].pop()
    elif defect == 'wrong_hit':
        report['hits'][7]['matched'] = False
    elif defect == 'stimulus':
        report['stimulus_requested'] = True
    elif defect == 'duplicate_hit':
        report['hits'][1] = report['hits'][0]
    elif defect == 'cleanup':
        report['cleanup_passed'] = False
    elif defect == 'cursor':
        report['stimulus_requested'] = True
        report['stimulus'] = {'passed': True}
        report['cursor_restored'] = False
    else:
        report['error'] = 'Cleanup failed'
    assert not probe.summarize(report)


def test_cli_preserves_failure_report_and_does_not_enable_stimulus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / 'failed.json'
    calls = []

    def failed_check(*, stimulus: bool) -> dict[str, Any]:
        calls.append(stimulus)
        return {'acceptance_passed': False, 'error': 'Controlled failure'}

    monkeypatch.setattr(probe, 'check', failed_check)
    monkeypatch.setattr('sys.argv', ['probe', '--output', str(path)])
    assert probe.main() == 1
    assert calls == [False]
    assert json.loads(path.read_text())['error'] == 'Controlled failure'


def test_cli_preserves_early_native_initialization_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failed_check(*, stimulus: bool) -> dict[str, Any]:
        raise NativeError('Unavailable owned desktop')

    path = tmp_path / 'failed.json'
    monkeypatch.setattr(probe, 'check', failed_check)
    monkeypatch.setattr('sys.argv', ['probe', '--output', str(path)])
    assert probe.main() == 1
    report = json.loads(path.read_text())
    assert not report['acceptance_passed'] and report['source_sha256']
    assert report['error'] == 'NativeError: Unavailable owned desktop'


def test_delivery_wait_pumps_until_observed_without_a_resend_api() -> None:
    observations = []

    def process_events() -> None:
        observations.append('processed')

    elapsed = probe.await_delivery(process_events, lambda: len(observations) == 3)
    assert len(observations) == 3 and elapsed >= 0


def test_missing_delivery_has_a_bounded_failure() -> None:
    with pytest.raises(NativeError, match='delivery timed out'):
        probe.await_delivery(lambda: None, lambda: False, timeout=.005)


def test_native_trace_records_only_owned_hwnds_without_consuming_message() -> None:
    from typing import cast

    native = cast(probe.NativeWindows, SimpleNamespace(
        user=SimpleNamespace(GetMessageExtraInfo=lambda: 1234)))
    trace = probe.NativeTrace(native, {10: 'owned nonce'})
    msg = probe._Message()
    msg.hwnd, msg.message, msg.wParam, msg.lParam = 10, 0x201, 1, 0
    assert trace.nativeEventFilter(b'windows_generic_MSG', c.addressof(msg)) is False
    assert trace.events[0]['message'] == 'WM_LBUTTONDOWN'
    assert trace.events[0]['message_extra_info'] == 1234
    msg.hwnd = 11
    assert trace.nativeEventFilter(b'windows_generic_MSG', c.addressof(msg)) is False
    assert len(trace.events) == 1


def test_activation_options_require_explicit_stimulus(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr('sys.argv', ['probe', '--foreground', 'sentinel'])
    with pytest.raises(SystemExit) as stopped:
        probe.main()
    assert stopped.value.code == 2


@pytest.mark.parametrize('change', [
    {'pid': 21}, {'parent_pid': 31}, {'token': 'wrong'}, {'hwnd': 0},
    {'hwnd': '10'}, {'title': 'wrong'}, {'script_hash': 'changed'}, {'kind': 'input'},
])
def test_child_handshake_requires_exact_process_nonce_and_source(
    change: dict[str, Any],
) -> None:
    ready = dict(kind='ready', pid=20, parent_pid=30, token='token', hwnd=10,
                 title='Maus owned child sentinel token', script_hash='hash')
    probe.validate_child_ready(ready, pid=20, parent_pid=30, token='token',
                               script_hash='hash')
    ready.update(change)
    with pytest.raises(NativeError, match='Child sentinel'):
        probe.validate_child_ready(ready, pid=20, parent_pid=30, token='token',
                                   script_hash='hash')


def test_invalid_child_startup_is_reaped_without_showing_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from PySide6.QtWidgets import QApplication

    original = subprocess.Popen
    launched: list[subprocess.Popen[str]] = []

    def helper(
        command: list[str], *, stdin: int, stdout: int, stderr: int, text: bool,
        creationflags: int, env: dict[str, str],
    ) -> subprocess.Popen[str]:
        # Replace only the helper executable: real IPC/lifecycle, no Qt window.
        assert text and '--sentinel-child' in command
        process = original(
            [getattr(sys, '_base_executable', sys.executable), '-u', '-c',
             'print("{}", flush=True); input()'], stdin=stdin, stdout=stdout,
            stderr=stderr, text=True, creationflags=creationflags, env=env,
        )
        launched.append(process)
        return process

    monkeypatch.setattr(probe.subprocess, 'Popen', helper)
    app = cast(QApplication, SimpleNamespace(processEvents=lambda: None))
    with pytest.raises(NativeError, match='Child sentinel'):
        probe.SentinelProcess(app, 'x' * 32, [0, 0, 100, 100])
    assert len(launched) == 1 and launched[0].poll() == 0


def test_native_receipts_keep_nonce_and_match_once_in_order() -> None:
    matcher = probe.NativeButtonMatcher()
    events = [
        {'hwnd': 10, 'message': 'WM_LBUTTONDOWN', 'message_extra_info': 1234,
         'lparam': (30 << 16) | 20},
        {'hwnd': 11, 'message': 'WM_LBUTTONDOWN', 'message_extra_info': 9999},
        {'hwnd': 10, 'message': 'WM_NCHITTEST', 'message_extra_info': 0},
    ]
    native = matcher.consume(events, 10, 'press', (20, 30), 'LeftButton')
    assert native is not None and native['message_extra_info'] == 1234
    assert matcher.consume(events, 10, 'press', (20, 30), 'LeftButton') is None
    assert matcher.consume(events, 10, 'release', (20, 30), 'LeftButton') is None
    events.append(dict(events[0], message='WM_LBUTTONUP'))
    assert matcher.consume(events, 10, 'release', (20, 30), 'LeftButton') is not None
    assert matcher.consume(events, 10, 'release', (20, 30), 'LeftButton') is None
    receipt = dict(action='press', nonce=1234, pid=20, hwnd=10, token='trial',
                   button='LeftButton', native_message=native,
                   physical_client_point=[20, 30], qt_callback_extra_info=0)
    probe.validate_child_input(receipt, action='press', nonce=1234, pid=20,
                               hwnd=10, token='trial')
    for invalid in (dict(receipt, native_message=None), dict(receipt, nonce=0),
                    dict(receipt, physical_client_point=[21, 30]),
                    dict(receipt, native_message=dict(native, message_extra_info=0))):
        with pytest.raises(NativeError, match='provenance'):
            probe.validate_child_input(invalid, action='press', nonce=1234, pid=20,
                                       hwnd=10, token='trial')


@pytest.mark.parametrize('action,point,button', [
    ('release', (20, 30), 'LeftButton'), ('press', (21, 30), 'LeftButton'),
    ('press', (20, 30), 'RightButton'),
])
def test_native_receipt_rejects_wrong_order_point_or_button(
    action: str, point: tuple[int, int], button: str,
) -> None:
    matcher = probe.NativeButtonMatcher()
    events = [{'hwnd': 10, 'message': 'WM_LBUTTONDOWN', 'message_extra_info': 1234,
               'lparam': (30 << 16) | 20}]
    assert matcher.consume(events, 10, action, point, button) is None


def test_repeated_activation_alternates_ten_times_and_persists_each_cycle() -> None:
    calls, saved = [], []

    def trial(preposition: bool) -> dict[str, Any]:
        calls.append(preposition)
        return {'acceptance_passed': True, 'source_stable': True}

    def persist(report: dict[str, Any]) -> None:
        saved.append(json.loads(json.dumps(report)))

    report = probe.activation_sequence(trial, persist, lambda: {'source': 'hash'})
    assert calls == [False, True] * 5
    assert report['acceptance_passed'] and report['completed_cycles'] == 10
    assert [row['cycle'] for row in report['cycles']] == list(range(1, 11))
    assert saved[0]['in_progress_cycle'] == 1 and saved[0]['completed_cycles'] == 0
    assert saved[-1]['acceptance_passed']


@pytest.mark.parametrize('reason', ['routing', 'exception', 'source_change'])
def test_repeated_activation_stops_first_failure_without_retry(reason: str) -> None:
    calls, saved = [], []

    def trial(preposition: bool) -> dict[str, Any]:
        calls.append(preposition)
        if len(calls) == 3 and reason == 'exception':
            raise NativeError('Controlled failed guard')
        return {'acceptance_passed': not (len(calls) == 3 and reason == 'routing'),
                'source_stable': True}

    def hashes() -> dict[str, str]:
        return {'source': 'changed' if len(calls) == 3 and reason == 'source_change'
                else 'hash'}

    report = probe.activation_sequence(
        trial, lambda value: saved.append(json.loads(json.dumps(value))), hashes,
    )
    assert calls == [False, True, False]
    assert not report['acceptance_passed'] and report['failure_cycle'] == 3
    assert len(report['cycles']) == 3 and saved[-1] == report


def test_evidence_replacement_failure_preserves_previous_cycles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = tmp_path / 'cycles.json'
    probe.write_evidence(output, {'completed_cycles': 2})

    def denied(source: Path, destination: Path) -> None:
        raise PermissionError('Controlled replacement failure')

    monkeypatch.setattr(probe.os, 'replace', denied)
    with pytest.raises(PermissionError):
        probe.write_evidence(output, {'completed_cycles': 3})
    assert json.loads(output.read_text()) == {'completed_cycles': 2}
    assert list(tmp_path.iterdir()) == [output]


@pytest.mark.parametrize(
    'defect', ['none', 'nonce', 'point', 'extra', 'order', 'button'],
)
def test_node_provenance_rejects_mismatched_or_extra_buttons(defect: str) -> None:
    native = [dict(hwnd=10, message=message, message_extra_info=1234,
                   lparam=(30 << 16) | 20, observed_at_ns=index * 10)
              for index, message in enumerate(('WM_LBUTTONDOWN', 'WM_LBUTTONUP'))]
    qt = [dict(hwnd=10, event=event, position=[20, 30], button='LeftButton',
               observed_at_ns=index * 10 + 1)
          for index, event in enumerate(('MouseButtonPress', 'MouseButtonRelease'))]
    if defect == 'nonce':
        native[0]['message_extra_info'] = 0
    elif defect == 'point':
        qt[0]['position'] = [21, 30]
    elif defect == 'extra':
        native.append(native[0])
    elif defect == 'order':
        native.reverse()
    elif defect == 'button':
        qt[0]['button'] = 'RightButton'
    assert probe.node_button_provenance(native, qt, hwnd=10, nonce=1234, scale=1) == (
        defect == 'none'
    )


def test_window_position_is_copied_while_pointer_is_live() -> None:
    position = probe.WINDOWPOS(10, 20, -300, 40, 500, 600, 0x13)
    copied = probe.copy_window_position(c.addressof(position))
    position.x = 99
    position.flags = 0
    assert copied == dict(hwnd=10, insert_after=20, x=-300, y=40,
                          width=500, height=600, flags=0x13)
    with pytest.raises(NativeError, match='null'):
        probe.copy_window_position(0)


class FakeMouseHook:
    def __init__(self) -> None:
        self.callback: Any = None
        self.removed: list[int] = []
        self.forwarded: list[tuple[int, int, int]] = []

    def install_hook(
        self, callback: Callable[[int, int, int], int],
    ) -> tuple[int, object]:
        self.callback = callback
        return 123, callback

    def unhook(self, handle: int) -> None:
        self.removed.append(handle)

    def next_hook(self, code: int, message: int, pointer: int) -> int:
        self.forwarded.append((code, message, pointer))
        return 71


def test_passive_mouse_trace_bounds_storage_and_redacts_outside_coordinates() -> None:
    api = FakeMouseHook()
    trace = probe.PassiveMouseTrace(cast(probe._Win32, api),
                                   [probe.ScreenSpec(100, 100, -20, 40)], 4321)
    trace.start()
    packet = probe.MSLLHOOKSTRUCT(probe.POINT(-10, 50), 0, 1, 777, 4321)
    pointer = c.addressof(packet)
    for _ in range(520):
        assert api.callback(0, 0x200, pointer) == 71
    packet.pt = probe.POINT(999, 888)
    assert api.callback(0, 0x200, pointer) == 71
    assert api.callback(-1, 0x200, 0) == 71
    assert trace.counts == dict(inside=520, outside=1, dropped=8, errors=0)
    assert len(trace.samples) == 512
    assert trace.samples[0]['point'] == [-10, 50]
    assert trace.samples[0]['native_time_ms'] == 777
    assert trace.samples[0]['injected'] and trace.samples[0]['authored']
    assert all(row['point'] == [-10, 50] for row in trace.samples)
    trace.close()
    trace.close()
    assert api.removed == [123] and trace.removed and trace.callback_ref is None
    assert len(api.forwarded) == 522


def test_passive_mouse_trace_always_forwards_errors_and_keeps_unhook_failures_alive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = FakeMouseHook()
    trace = probe.PassiveMouseTrace(cast(probe._Win32, api), [], 123)
    trace.start()
    assert api.callback(0, 0x200, 0) == 71
    assert trace.counts['errors'] == 1

    def denied(handle: int) -> None:
        raise NativeError('Controlled unhook failure')

    monkeypatch.setattr(api, 'unhook', denied)
    with pytest.raises(NativeError, match='unhook'):
        trace.close()
    assert not trace.removed and trace.callback_ref is not None
    assert trace in probe._failed_mouse_hooks
    monkeypatch.setattr(api, 'unhook', lambda handle: api.removed.append(handle))
    trace.close()
    assert trace.removed and trace not in probe._failed_mouse_hooks


def test_markers_retain_order_and_count_after_bound() -> None:
    markers = probe.CallMarkers()
    for index in range(140):
        markers.mark('surface.raise.before', index)
    assert len(markers.events) == 128 and markers.count == 140
    assert markers.events[0]['hwnd'] == 0 and markers.events[-1]['hwnd'] == 127
    assert markers.events[0]['observed_at_ns'] <= markers.events[-1]['observed_at_ns']


def test_native_trace_copies_position_and_omits_foreign_insert_after_handle() -> None:
    native = cast(probe.NativeWindows, SimpleNamespace(
        user=SimpleNamespace(GetMessageExtraInfo=lambda: 1234),
        snapshot=lambda windows: {'owned_z_order': list(windows)},
    ))
    trace = probe.NativeTrace(native, {10: 'owned nonce'})
    position = probe.WINDOWPOS(10, 999, -20, 40, 100, 100, 0x13)
    msg = probe._Message()
    msg.hwnd, msg.message, msg.lParam = 10, 0x46, c.addressof(position)
    assert trace.nativeEventFilter(b'windows_generic_MSG', c.addressof(msg)) is False
    position.x = 0
    entry = trace.events[0]
    assert entry['window_position']['x'] == -20
    assert entry['window_position']['flags'] == 0x13
    assert entry['window_position']['insert_after'] == 0
    assert entry['insert_after_is_other']
    assert entry['window_state']['owned_z_order'] == [10]
    assert trace.errors == 0


def test_native_capture_outside_owned_bounds_omits_coordinates() -> None:
    native = cast(probe.NativeWindows, SimpleNamespace(
        user=SimpleNamespace(GetMessageExtraInfo=lambda: 0),
        client_point=lambda hwnd, x, y: (100 + x, 100 + y),
    ))
    trace = probe.NativeTrace(native, {10: 'owned'},
                              [probe.ScreenSpec(100, 100, 100, 100)])
    msg = probe._Message()
    msg.hwnd, msg.message, msg.lParam = 10, 0x200, (20 << 16) | 10
    for _ in range(520):
        result = trace.nativeEventFilter(b'windows_generic_MSG', c.addressof(msg))
        assert result is False
    msg.lParam = (999 << 16) | 888
    assert trace.nativeEventFilter(b'windows_generic_MSG', c.addressof(msg)) is False
    assert len(trace.events) == 512 and trace.counts['WM_MOUSEMOVE'] == 521
    assert trace.outside_count == 1 and trace.errors == 0
    assert all(row['lparam'] == (20 << 16) | 10 for row in trace.events)


def test_passive_install_failure_has_no_callback_or_unhook_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = FakeMouseHook()

    def denied(callback: Callable[[int, int, int], int]) -> tuple[int, object]:
        raise NativeError('Controlled hook install failure')

    monkeypatch.setattr(api, 'install_hook', denied)
    trace = probe.PassiveMouseTrace(cast(probe._Win32, api), [], 123)
    with pytest.raises(NativeError, match='install'):
        trace.start()
    trace.close()
    assert trace.removed and trace.callback_ref is None and api.removed == []
