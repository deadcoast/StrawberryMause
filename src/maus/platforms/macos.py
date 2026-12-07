"""Passive Quartz capture and owned input playback.

ScreenSpec and events use Quartz global logical desktop coordinates, down/right
from the main display's upper-left. Display.scale describes backing pixels only.
PyObjC owns CF objects; this adapter invalidates taps and their run-loop sources.
"""

from __future__ import annotations

import importlib
import sys
import time
from collections.abc import Callable
from threading import Event as StopEvent
from types import ModuleType

from maus.domain.capture import RawMouseEvent
from maus.domain.geometry import ScreenSpec, normalized_to_pixel
from maus.domain.session import Event
from maus.platforms.base import (
    Display,
    NativeError,
    NativeUnavailable,
    PermissionDenied,
)

_INJECTED_MARKER = 0x53545241574D4155
_MODIFIERS = {
    'shift': ('Shift', 56, 60),
    'ctrl': ('Control', 59, 62),
    'alt': ('Alternate', 58, 61),
    'cmd': ('Command', 55, 54),
}


class MacOSBackend:
    """One capture worker and one playback owner; imports safely on Windows."""

    def __init__(
        self,
        *,
        quartz: ModuleType | None = None,
        accessibility: ModuleType | None = None,
        poll_ms: int = 10,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if type(poll_ms) is not int or not 1 <= poll_ms <= 1000:
            raise ValueError('poll_ms must be an integer in 1..1000')
        self._quartz = quartz
        self._accessibility = accessibility
        self._poll_seconds = min(poll_ms / 1000, 0.05)
        self._clock = clock
        self._buttons: set[str] = set()
        self._keys: set[str] = set()
        self._position = (0, 0)

    def _api(self) -> ModuleType:
        if self._quartz is None:
            if sys.platform != 'darwin':
                raise NativeUnavailable(
                    'macOS capture requires macOS and PyObjC Quartz'
                )
            try:
                self._quartz = importlib.import_module('Quartz')
            except ImportError as exc:
                raise NativeUnavailable(
                    'The declared PyObjC Quartz package is missing'
                ) from exc
        return self._quartz

    def _listen_permission(self) -> None:
        if not self._api().CGPreflightListenEventAccess():
            raise PermissionDenied(
                'Enable Input Monitoring for this app in macOS Privacy & Security'
            )

    def _post_permission(self) -> None:
        q = self._api()
        if self._accessibility is None:
            try:
                self._accessibility = importlib.import_module('ApplicationServices')
            except ImportError as exc:
                raise NativeUnavailable(
                    'The declared PyObjC ApplicationServices package is missing'
                ) from exc
        if not (
            self._accessibility.AXIsProcessTrusted() and q.CGPreflightPostEventAccess()
        ):
            raise PermissionDenied(
                'Enable Accessibility for this app in macOS Privacy & Security'
            )

    def displays(self) -> tuple[Display, ...]:
        q = self._api()
        error, identifiers, count = q.CGGetActiveDisplayList(128, None, None)
        if error != 0 or not count:
            raise NativeError(f'Quartz display enumeration failed: {error}')
        if count >= 128:
            raise NativeError('Quartz display enumeration may be truncated')
        result = []
        for identifier in identifiers[:count]:
            bounds = q.CGDisplayBounds(identifier)
            mode = q.CGDisplayCopyDisplayMode(identifier)
            if mode is None:
                raise NativeError('Display changed during enumeration; retry selection')
            width = q.CGDisplayModeGetWidth(mode)
            backing = q.CGDisplayModeGetPixelWidth(mode)
            if width <= 0 or backing <= 0:
                raise NativeError('Quartz reported invalid display scale')
            result.append(
                Display(
                    str(identifier),
                    f'Display {identifier}',
                    ScreenSpec(
                        round(bounds.size.width),
                        round(bounds.size.height),
                        round(bounds.origin.x),
                        round(bounds.origin.y),
                        coordinate_space='logical-points',
                    ),
                    scale=backing / width,
                    primary=identifier == q.CGMainDisplayID(),
                )
            )
        return tuple(result)

    def _types(self) -> dict[int, tuple[str, str]]:
        q = self._api()
        result = {q.kCGEventMouseMoved: ('left', 'move')}
        for native, button in (
            ('Left', 'left'),
            ('Right', 'right'),
            ('Other', 'middle'),
        ):
            for suffix, kind in (
                ('Down', 'click'),
                ('Up', 'release'),
                ('Dragged', 'drag'),
            ):
                result[getattr(q, f'kCGEvent{native}Mouse{suffix}')] = (button, kind)
        return result

    def capture(
        self,
        emit: Callable[[RawMouseEvent], None],
        stop: StopEvent,
        duration_ms: int | None = None,
    ) -> None:
        if duration_ms is not None and (
            type(duration_ms) is not int or duration_ms < 0
        ):
            raise ValueError('duration_ms must be a nonnegative integer or None')
        if stop.is_set() or duration_ms == 0:
            return
        q = self._api()
        self._listen_permission()
        kinds = self._types()
        errors: list[BaseException] = []

        def callback(
            proxy: object, kind: int, event: object, context: object
        ) -> object:
            if stop.is_set() or errors:
                return event
            try:
                if kind in (
                    q.kCGEventTapDisabledByTimeout,
                    q.kCGEventTapDisabledByUserInput,
                ):
                    raise NativeError(
                        'Quartz capture tap was disabled; events may be missing'
                    )
                if kind not in kinds:
                    return event
                marker = q.CGEventGetIntegerValueField(event, q.kCGEventSourceUserData)
                if marker == _INJECTED_MARKER:
                    return event
                button, action = kinds[kind]
                if button == 'middle':
                    number = q.CGEventGetIntegerValueField(
                        event, q.kCGMouseEventButtonNumber
                    )
                    if number != 2:
                        return event  # Side buttons are outside .maus 1.0.
                location = q.CGEventGetLocation(event)
                flags = q.CGEventGetFlags(event)
                mods = tuple(
                    name
                    for name, (flag, _, _) in _MODIFIERS.items()
                    if flags & getattr(q, 'kCGEventFlagMask' + flag)
                )
                emit(
                    RawMouseEvent(
                        float(location.x),
                        float(location.y),
                        button,
                        action,
                        mods,
                        int(self._clock() * 1000),
                    )
                )
            except BaseException as exc:
                errors.append(exc)
            return event

        tap = q.CGEventTapCreate(
            q.kCGSessionEventTap,
            q.kCGHeadInsertEventTap,
            q.kCGEventTapOptionListenOnly,
            sum(1 << kind for kind in kinds),
            callback,
            None,
        )
        if tap is None:
            self._listen_permission()
            raise NativeError('Quartz could not create a passive capture tap')
        source = None
        loop = None
        failure: BaseException | None = None
        try:
            loop = q.CFRunLoopGetCurrent()
            source = q.CFMachPortCreateRunLoopSource(None, tap, 0)
            if source is None:
                raise NativeError('Quartz could not create the capture run-loop source')
            q.CFRunLoopAddSource(loop, source, q.kCFRunLoopDefaultMode)
            q.CGEventTapEnable(tap, True)
            deadline = (
                None if duration_ms is None else self._clock() + duration_ms / 1000
            )
            while not stop.is_set() and not errors:
                if deadline is not None and self._clock() >= deadline:
                    break
                if self.stop_requested():
                    break
                outcome = q.CFRunLoopRunInMode(
                    q.kCFRunLoopDefaultMode, self._poll_seconds, True
                )
                if (
                    not stop.is_set()
                    and not errors
                    and outcome in (q.kCFRunLoopRunFinished, q.kCFRunLoopRunStopped)
                ):
                    raise NativeError('Quartz capture run loop stopped unexpectedly')
            if errors:
                raise NativeError(f'Quartz capture failed: {errors[0]}') from errors[0]
        except BaseException as exc:
            failure = exc
            raise
        finally:
            cleanup: list[Callable[[], object]] = [
                lambda: q.CGEventTapEnable(tap, False)
            ]
            if source is not None:
                cleanup.extend(
                    [
                        lambda: q.CFRunLoopRemoveSource(
                            loop, source, q.kCFRunLoopDefaultMode
                        ),
                        lambda: q.CFRunLoopSourceInvalidate(source),
                    ]
                )
            cleanup.append(lambda: q.CFMachPortInvalidate(tap))
            cleanup_errors = []
            for release in cleanup:
                try:
                    release()
                except Exception as exc:
                    cleanup_errors.append(exc)
            if cleanup_errors:
                message = f'Quartz capture cleanup failed: {cleanup_errors[0]}'
                if failure is not None:
                    failure.add_note(message)
                else:
                    raise NativeError(message) from cleanup_errors[0]

    def _flags(self, modifiers: tuple[str, ...]) -> int:
        q = self._api()
        return sum(
            getattr(q, 'kCGEventFlagMask' + _MODIFIERS[name][0]) for name in modifiers
        )

    def _post(self, native: object) -> None:
        if native is None:
            raise NativeError('Quartz could not allocate an input event')
        self._post_permission()
        q = self._api()
        q.CGEventSetIntegerValueField(
            native, q.kCGEventSourceUserData, _INJECTED_MARKER
        )
        # CGEventPost is void: submission is not proof of target delivery.
        q.CGEventPost(q.kCGHIDEventTap, native)

    def _key(self, name: str, down: bool) -> None:
        q = self._api()
        native = q.CGEventCreateKeyboardEvent(None, _MODIFIERS[name][1], down)
        if native is None:
            raise NativeError('Quartz could not allocate a keyboard event')
        desired = self._keys | {name} if down else self._keys - {name}
        q.CGEventSetFlags(native, self._flags(tuple(desired)))
        self._post(native)
        if down:
            self._keys.add(name)
        else:
            self._keys.discard(name)

    def _mouse(
        self, kind: str, button: str, point: tuple[int, int], flags: int
    ) -> None:
        q = self._api()
        prefix = {'left': 'Left', 'right': 'Right', 'middle': 'Other'}[button]
        suffix = {'click': 'Down', 'release': 'Up', 'drag': 'Dragged'}
        code = (
            q.kCGEventMouseMoved
            if kind == 'move'
            else getattr(q, f'kCGEvent{prefix}Mouse{suffix[kind]}')
        )
        number = {'left': 0, 'right': 1, 'middle': 2}[button]
        native = q.CGEventCreateMouseEvent(None, code, point, number)
        if native is None:
            raise NativeError('Quartz could not allocate a mouse event')
        q.CGEventSetFlags(native, flags)
        self._post(native)
        self._position = point
        if kind == 'click':
            self._buttons.add(button)
        elif kind == 'release':
            self._buttons.discard(button)

    def dispatch(self, event: Event, screen: ScreenSpec) -> None:
        q = self._api()
        try:
            if self.stop_requested():
                raise NativeError('Playback cancelled by Escape')
            self._post_permission()
            desired = set(event.action.modifiers)
            for name in sorted(self._keys - desired):
                self._key(name, False)
            for name in sorted(desired - self._keys):
                _, left, right = _MODIFIERS[name]
                if not any(
                    q.CGEventSourceKeyState(q.kCGEventSourceStateHIDSystemState, key)
                    for key in (left, right)
                ):
                    self._key(name, True)
            point = normalized_to_pixel(event.grid.x, event.grid.y, screen)
            button, kind = event.action.button, event.action.type
            flags = self._flags(event.action.modifiers)
            if kind in ('click', 'drag') and button not in self._buttons:
                number = {'left': 0, 'right': 1, 'middle': 2}[button]
                if q.CGEventSourceButtonState(
                    q.kCGEventSourceStateHIDSystemState, number
                ):
                    raise NativeError(
                        'Playback cannot take ownership of a held mouse button'
                    )
                if kind == 'drag':
                    self._mouse('click', button, point, flags)
            if kind == 'release' and button not in self._buttons:
                kind = 'move'
            if kind == 'move' and self._buttons:
                raise NativeError(
                    'Free motion cannot run while playback holds a button'
                )
            self._mouse(kind, button, point, flags)
        except Exception as exc:
            try:
                self.release_all()
            except Exception as cleanup:
                exc.add_note(f'Owned input cleanup also failed: {cleanup}')
            raise

    def release_all(self) -> None:
        errors = []
        for button in sorted(self._buttons):
            try:
                self._mouse(
                    'release', button, self._position, self._flags(tuple(self._keys))
                )
            except Exception as exc:
                errors.append(exc)
        for name in sorted(self._keys):
            try:
                self._key(name, False)
            except Exception as exc:
                errors.append(exc)
        if errors:
            raise NativeError(
                f'Could not release all owned input: {errors[0]}'
            ) from errors[0]

    def stop_requested(self) -> bool:
        q = self._api()
        return bool(q.CGEventSourceKeyState(q.kCGEventSourceStateHIDSystemState, 53))
