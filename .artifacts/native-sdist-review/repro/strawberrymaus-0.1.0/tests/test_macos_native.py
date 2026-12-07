"""Quartz boundary tests on any OS; these are not native macOS acceptance."""

from threading import Event as StopEvent
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from maus.domain.geometry import ScreenSpec
from maus.domain.session import Action, Event, Grid
from maus.platforms.base import NativeError, PermissionDenied
from maus.platforms.macos import MacOSBackend

pytestmark = pytest.mark.macos_legacy


@pytest.fixture
def quartz() -> MagicMock:
    q = MagicMock()
    constants = (
        'LeftMouseDown',
        'LeftMouseUp',
        'RightMouseDown',
        'RightMouseUp',
        'MouseMoved',
        'LeftMouseDragged',
        'RightMouseDragged',
        'OtherMouseDown',
        'OtherMouseUp',
        'OtherMouseDragged',
    )
    for value, name in enumerate(constants, 1):
        setattr(q, f'kCGEvent{name}', value)
    for value, name in enumerate(('Shift', 'Control', 'Alternate', 'Command')):
        setattr(q, f'kCGEventFlagMask{name}', 1 << value)
    q.kCGEventTapDisabledByTimeout = -1
    q.kCGEventTapDisabledByUserInput = -2
    q.kCGMouseButtonLeft = 0
    q.kCGMouseButtonRight = 1
    q.kCGMouseButtonCenter = 2
    q.kCGMouseEventButtonNumber = 3
    q.kCGEventSourceUserData = 42
    q.CGPreflightListenEventAccess.return_value = True
    q.CGPreflightPostEventAccess.return_value = True
    q.CGEventSourceKeyState.return_value = False
    q.CGEventSourceButtonState.return_value = False
    q.CGEventGetLocation.side_effect = lambda event: event.location
    q.CGEventGetFlags.side_effect = lambda event: event.flags
    q.CGEventGetIntegerValueField.side_effect = lambda event, key: event.fields.get(
        key, 0
    )
    q.CGEventCreateMouseEvent.side_effect = lambda *args: SimpleNamespace(args=args)
    q.CGEventCreateKeyboardEvent.side_effect = lambda *args: SimpleNamespace(args=args)
    q.CGGetActiveDisplayList.return_value = (0, (7,), 1)
    q.CGMainDisplayID.return_value = 7
    q.CGDisplayBounds.return_value = SimpleNamespace(
        origin=SimpleNamespace(x=-1440, y=100),
        size=SimpleNamespace(width=1440, height=900),
    )
    q.CGDisplayModeGetWidth.return_value = 1440
    q.CGDisplayModeGetPixelWidth.return_value = 2880
    return q


def backend(quartz: MagicMock) -> MacOSBackend:
    trust = MagicMock()
    trust.AXIsProcessTrusted.return_value = True
    return MacOSBackend(quartz=quartz, accessibility=trust, clock=lambda: 12.345)


def native_event(button: int = 0) -> SimpleNamespace:
    return SimpleNamespace(
        location=SimpleNamespace(x=-12.25, y=120.5), flags=3, fields={3: button}
    )


def event(kind: str, button: str = 'left', mods: tuple[str, ...] = ()) -> Event:
    return Event('e', 0, Grid(0.5, 0.5), Action(kind, button, mods))


def test_displays_keep_global_logical_origin_and_backing_scale(
    quartz: MagicMock,
) -> None:
    (display,) = backend(quartz).displays()
    assert display.screen == ScreenSpec(
        1440, 900, -1440, 100, coordinate_space='logical-points'
    )
    assert display.scale == 2.0 and display.primary


def test_passive_capture_translates_middle_and_preserves_precision(
    quartz: MagicMock,
) -> None:
    stop = StopEvent()
    received = []

    def pump(*args: object) -> None:
        callback = quartz.CGEventTapCreate.call_args.args[4]
        callback(None, quartz.kCGEventOtherMouseDown, native_event(2), None)
        stop.set()

    quartz.CFRunLoopRunInMode.side_effect = pump
    backend(quartz).capture(received.append, stop)
    (raw,) = received
    assert (raw.x, raw.y, raw.button, raw.type) == (-12.25, 120.5, 'middle', 'click')
    assert raw.modifiers == ('shift', 'ctrl') and raw.timestamp_ms == 12345
    args = quartz.CGEventTapCreate.call_args.args
    assert args[0] == quartz.kCGSessionEventTap
    assert args[2] == quartz.kCGEventTapOptionListenOnly
    quartz.CFRunLoopRemoveSource.assert_called_once()
    quartz.CFMachPortInvalidate.assert_called_once()


@pytest.mark.parametrize('notification', [-1, -2])
def test_disabled_tap_reports_loss_and_cleans_up(
    quartz: MagicMock, notification: int
) -> None:
    def pump(*args: object) -> None:
        quartz.CGEventTapCreate.call_args.args[4](None, notification, None, None)

    quartz.CFRunLoopRunInMode.side_effect = pump
    with pytest.raises(NativeError, match='disabled'):
        backend(quartz).capture(lambda raw: None, StopEvent())
    quartz.CFMachPortInvalidate.assert_called_once()


def test_callback_error_surfaces_after_cleanup(quartz: MagicMock) -> None:
    def fail(raw: object) -> None:
        raise ValueError('consumer failed')

    def pump(*args: object) -> None:
        quartz.CGEventTapCreate.call_args.args[4](None, 1, native_event(), None)

    quartz.CFRunLoopRunInMode.side_effect = pump
    with pytest.raises(NativeError, match='consumer failed'):
        backend(quartz).capture(fail, StopEvent())
    quartz.CFMachPortInvalidate.assert_called_once()


def test_permission_denials_never_emit_or_post(quartz: MagicMock) -> None:
    quartz.CGPreflightListenEventAccess.return_value = False
    with pytest.raises(PermissionDenied, match='Input Monitoring'):
        backend(quartz).capture(lambda raw: pytest.fail('fabricated'), StopEvent())
    quartz.CGEventTapCreate.assert_not_called()
    quartz.CGPreflightPostEventAccess.return_value = False
    with pytest.raises(PermissionDenied, match='Accessibility'):
        backend(quartz).dispatch(event('click'), ScreenSpec(100, 100))
    quartz.CGEventPost.assert_not_called()


def test_drag_ownership_release_and_modifiers(quartz: MagicMock) -> None:
    native = backend(quartz)
    native.dispatch(event('drag', 'right', ('shift',)), ScreenSpec(100, 100, -100, 0))
    created = quartz.CGEventCreateMouseEvent.call_args_list
    assert [call.args[1] for call in created] == [3, 7]
    assert created[-1].args[2] == (-50, 50)
    native.release_all()
    assert quartz.CGEventCreateMouseEvent.call_args.args[1] == 4
    assert quartz.CGEventCreateKeyboardEvent.call_args.args[2] is False
    posts = quartz.CGEventPost.call_count
    native.release_all()
    assert quartz.CGEventPost.call_count == posts


def test_does_not_release_physically_held_modifier(quartz: MagicMock) -> None:
    quartz.CGEventSourceKeyState.side_effect = lambda source, key: key == 56
    native = backend(quartz)
    native.dispatch(event('click', mods=('shift',)), ScreenSpec(100, 100))
    native.release_all()
    quartz.CGEventCreateKeyboardEvent.assert_not_called()


def test_escape_is_global_state_and_precancel_avoids_tap(quartz: MagicMock) -> None:
    quartz.CGEventSourceKeyState.side_effect = lambda source, key: key == 53
    assert backend(quartz).stop_requested()
    stop = StopEvent()
    stop.set()
    backend(quartz).capture(lambda raw: pytest.fail('cancelled capture'), stop)
    quartz.CGEventTapCreate.assert_not_called()


def test_tap_cleanup_continues_when_disabling_raises(quartz: MagicMock) -> None:
    stop = StopEvent()
    quartz.CFRunLoopRunInMode.side_effect = lambda *args: stop.set()

    def enable(tap: object, enabled: bool) -> None:
        if not enabled:
            raise RuntimeError('disable failed')

    quartz.CGEventTapEnable.side_effect = enable
    with pytest.raises(NativeError, match='cleanup'):
        backend(quartz).capture(lambda raw: None, stop)
    quartz.CFRunLoopRemoveSource.assert_called_once()
    quartz.CFRunLoopSourceInvalidate.assert_called_once()
    quartz.CFMachPortInvalidate.assert_called_once()


def test_run_loop_source_failure_still_invalidates_tap(quartz: MagicMock) -> None:
    quartz.CFMachPortCreateRunLoopSource.return_value = None
    with pytest.raises(NativeError, match='run-loop source'):
        backend(quartz).capture(lambda raw: None, StopEvent())
    quartz.CFMachPortInvalidate.assert_called_once()


def test_capture_excludes_own_injected_events_and_side_buttons(
    quartz: MagicMock,
) -> None:
    native = backend(quartz)
    native.dispatch(event('move'), ScreenSpec(100, 100))
    marker = quartz.CGEventSetIntegerValueField.call_args.args[2]
    injected = native_event()
    injected.fields[42] = marker
    received = []
    stop = StopEvent()

    def pump(*args: object) -> None:
        callback = quartz.CGEventTapCreate.call_args.args[4]
        callback(None, 1, injected, None)
        callback(None, 8, native_event(4), None)
        callback(None, 5, native_event(), None)
        stop.set()

    quartz.CFRunLoopRunInMode.side_effect = pump
    native.capture(received.append, stop)
    assert [raw.type for raw in received] == ['move']


def test_output_failure_releases_successfully_owned_modifier(quartz: MagicMock) -> None:
    quartz.CGEventCreateMouseEvent.return_value = None
    quartz.CGEventCreateMouseEvent.side_effect = None
    with pytest.raises(NativeError, match='allocate a mouse'):
        backend(quartz).dispatch(event('click', mods=('ctrl',)), ScreenSpec(100, 100))
    assert [
        call.args[2] for call in quartz.CGEventCreateKeyboardEvent.call_args_list
    ] == [
        True,
        False,
    ]


def test_unmatched_release_does_not_release_someone_elses_button(
    quartz: MagicMock,
) -> None:
    backend(quartz).dispatch(event('release'), ScreenSpec(100, 100))
    assert quartz.CGEventCreateMouseEvent.call_args.args[1] == quartz.kCGEventMouseMoved


def test_escape_prevents_output(quartz: MagicMock) -> None:
    quartz.CGEventSourceKeyState.side_effect = lambda source, key: key == 53
    with pytest.raises(NativeError, match='Escape'):
        backend(quartz).dispatch(event('click'), ScreenSpec(100, 100))
    quartz.CGEventPost.assert_not_called()


def test_null_tap_is_explicit_failure(quartz: MagicMock) -> None:
    quartz.CGEventTapCreate.return_value = None
    with pytest.raises(NativeError, match='create a passive'):
        backend(quartz).capture(lambda raw: pytest.fail('fabricated'), StopEvent())


def test_capture_duration_uses_monotonic_deadline(quartz: MagicMock) -> None:
    ticks = iter((1.0, 1.001, 1.051))
    native = MacOSBackend(quartz=quartz, clock=lambda: next(ticks))
    native.capture(lambda raw: None, StopEvent(), duration_ms=50)
    quartz.CFRunLoopRunInMode.assert_called_once()
    quartz.CFMachPortInvalidate.assert_called_once()


def test_accessibility_is_checked_independently_of_listen_permission(
    quartz: MagicMock,
) -> None:
    trust = MagicMock()
    trust.AXIsProcessTrusted.return_value = False
    native = MacOSBackend(quartz=quartz, accessibility=trust)
    with pytest.raises(PermissionDenied, match='Accessibility'):
        native.dispatch(event('click'), ScreenSpec(100, 100))
    quartz.CGEventPost.assert_not_called()
