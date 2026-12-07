"""Opt-in native input proof, guarded to a window owned by this process.

This is deliberately outside automatic pytest discovery. It shows a target,
verifies ownership before dispatch, restores the pointer, and never replays an
external session. Hook observations are filtered to the known target rectangle.
"""

from __future__ import annotations

import argparse
import ctypes as c
import json
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

from maus.application.playback import PlaybackControl, PlaybackEngine, PlaybackOptions
from maus.application.recording import record_session
from maus.application.storage import load_session, save_session
from maus.domain.geometry import ScreenSpec, pixel_to_normalized
from maus.domain.session import Action, Event, Grid, MausDataMap
from maus.domain.timeline import TimelineEditor
from maus.platforms.base import Display, NativeError
from maus.platforms.windows import WindowsBackend


class Target(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle('StrawberryMaus native acceptance target')
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        self.setGeometry(120, 120, 420, 220)
        self.setMouseTracking(True)
        self.received: list[str] = []
        layout = QVBoxLayout(self)
        label = QLabel(
            'StrawberryMaus native input check\nThis window owns every test target.'
        )
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(label)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.received.append('click')
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self.received.append('release')
        super().mouseReleaseEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self.received.append('drag' if event.buttons() else 'move')
        super().mouseMoveEvent(event)


class POINT(c.Structure):
    _fields_ = [('x', c.c_long), ('y', c.c_long)]


def pump(app: QApplication, seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.002)


def check(output: Path) -> dict[str, object]:
    backend = WindowsBackend(ignore_injected=False)
    displays = backend.displays()
    instance = QApplication.instance()
    app = instance if isinstance(instance, QApplication) else QApplication([])
    user = c.WinDLL('user32', use_last_error=True)
    user.GetCursorPos.argtypes = [c.POINTER(POINT)]
    user.GetCursorPos.restype = c.c_int
    user.SetCursorPos.argtypes = [c.c_int, c.c_int]
    user.SetCursorPos.restype = c.c_int
    user.WindowFromPoint.argtypes = [POINT]
    user.WindowFromPoint.restype = c.c_void_p
    user.GetAncestor.argtypes = [c.c_void_p, c.c_uint]
    user.GetAncestor.restype = c.c_void_p
    before = POINT()
    if not user.GetCursorPos(c.byref(before)):
        raise NativeError('Cannot preserve the original pointer position')
    target = Target()
    target.show()
    target.raise_()
    target.activateWindow()
    pump(app, 0.25)
    top = target.mapToGlobal(QPoint(0, 0))
    screen = ScreenSpec(target.width(), target.height(), top.x(), top.y())
    display = Display('owned-window', 'Owned acceptance window', screen)
    point_a = (top.x() + 100, top.y() + 110)
    point_b = (top.x() + 250, top.y() + 110)
    for x, y in (point_a, point_b):
        window = user.WindowFromPoint(POINT(x, y))
        if user.GetAncestor(window, 2) != int(target.winId()):
            target.close()
            raise NativeError('Target ownership cannot be proven; no input was sent')
    stop = threading.Event()
    captured: list[MausDataMap] = []
    errors: list[str] = []

    def capture() -> None:
        try:
            session, _ = record_session(backend, display, None, stop=stop)
            captured.append(session)
        except Exception as error:
            errors.append(str(error))

    worker = threading.Thread(target=capture, name='owned-native-capture')
    worker.start()
    try:
        pump(app, 0.15)

        def dispatch(kind: str, point: tuple[int, int], when: int) -> None:
            x, y = point
            if user.GetAncestor(user.WindowFromPoint(POINT(x, y)), 2) != int(
                target.winId()
            ):
                raise NativeError('Target ownership changed; native test aborted')
            backend.dispatch(
                Event(
                    kind,
                    when,
                    Grid(*pixel_to_normalized(x, y, screen)),
                    Action(kind, 'left', ()),
                ),
                screen,
            )
            pump(app, 0.04)

        dispatch('click', point_a, 0)
        dispatch('drag', point_b, 40)
        dispatch('release', point_b, 80)
        stop.set()
        worker.join(2)
        if worker.is_alive() or errors:
            raise NativeError('Capture cleanup failed: ' + '; '.join(errors))
        if not captured:
            raise NativeError('Native capture returned no session')
        session = captured[0]
        kinds = [event.action.type for event in session.events]
        assert 'click' in kinds and 'drag' in kinds and 'release' in kinds, kinds
        assert all(kind in target.received for kind in ('click', 'drag', 'release'))
        output.parent.mkdir(parents=True, exist_ok=True)
        path = output.with_suffix('.maus')
        save_session(path, session)
        editor = TimelineEditor(load_session(path))
        editor.shift([event.id for event in session.events], 10)
        editor.undo()
        assert editor.session == session
        editor.redo()
        save_session(path, editor.session)
        restored = load_session(path)
        before_count = target.received.count('click')
        result: list[object] = []

        class GuardedOutput:
            def displays(self) -> tuple[Display, ...]:
                return (display,)

            def capture(
                self,
                emit: Callable,
                stop: threading.Event,
                duration_ms: int | None = None,
            ) -> None:
                raise NativeError('Playback wrapper cannot record')

            def dispatch(self, event: Event, screen: ScreenSpec) -> None:
                from maus.domain.geometry import normalized_to_pixel

                x, y = normalized_to_pixel(event.grid.x, event.grid.y, screen)
                if user.GetAncestor(user.WindowFromPoint(POINT(x, y)), 2) != int(
                    target.winId()
                ):
                    raise NativeError('Playback target ownership changed')
                backend.dispatch(event, screen)

            def release_all(self) -> None:
                backend.release_all()

            def stop_requested(self) -> bool:
                return backend.stop_requested()

        def playback() -> None:
            try:
                result.append(
                    PlaybackEngine(GuardedOutput()).run(
                        restored, PlaybackOptions(), PlaybackControl(), screen=screen
                    )
                )
            except Exception as error:
                errors.append(str(error))

        player = threading.Thread(target=playback, name='owned-native-playback')
        player.start()
        while player.is_alive():
            pump(app, 0.02)
        player.join()
        pump(app, 0.05)
        assert result and not errors, errors
        assert target.received.count('click') > before_count
        assert not backend._api.key_down(1), 'Owned left button remains pressed'
        report: dict[str, object] = {
            'verified_at': datetime.now(UTC).isoformat(),
            'platform': sys.platform,
            'proof': (
                'real Windows SendInput -> passive hook -> normalization -> '
                'atomic save -> edit/undo/redo -> reopen -> scheduler -> '
                'owned Qt target'
            ),
            'monitors': len(displays),
            'capture_events': len(session.events),
            'capture_action_types': sorted(set(kinds)),
            'target_press_count': target.received.count('click'),
            'target_release_count': target.received.count('release'),
            'owned_input_released': True,
            'limitations': [
                'Programmatic native loopback, not physical-device timing proof',
                'macOS execution not exercised',
                'Performance budgets not measured by this check',
            ],
        }
        output.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
        return report
    finally:
        stop.set()
        worker.join(2)
        backend.release_all()
        user.SetCursorPos(before.x, before.y)
        target.close()
        app.processEvents()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--output', type=Path, default=Path('.PACER/evidence/windows-loopback.json')
    )
    args = parser.parse_args()
    if sys.platform != 'win32':
        parser.error('This explicit native check requires Windows')
    print(json.dumps(check(args.output), indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
