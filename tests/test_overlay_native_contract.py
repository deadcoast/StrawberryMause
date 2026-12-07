"""Qt regression contracts; OS hit testing is a separate owned-window probe."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid
from test_desktop_workflow import DISPLAY, NativeBoundary

from maus.application.controller import DesktopController
from maus.domain.geometry import ScreenSpec, normalized_to_pixel
from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata
from maus.ui.app import DesktopApplication
from maus.ui.overlay import BerryOverlay

pytestmark = pytest.mark.skipif(sys.platform != 'win32', reason='Windows contract')


@pytest.fixture(scope='module')
def app() -> QApplication:
    instance = QApplication.instance()
    return instance if isinstance(instance, QApplication) else QApplication([])


@pytest.fixture(autouse=True)
def drain_deleted_windows(app: QApplication) -> Iterator[None]:
    yield
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def session() -> MausDataMap:
    return MausDataMap(
        Header('1.0', '2026-09-14', 100, (1000, 1000)),
        (Event('press', 0, Grid(.2, .2), Action('click', 'left', ())),
         Event('release', 100, Grid(.6, .2), Action('release', 'left', ()))),
        Metadata((), '', ''),
    )


def test_spatial_edit_uses_capture_and_playback_denominator(app: QApplication) -> None:
    overlay = BerryOverlay()
    overlay.resize(1920, 1080)
    grid = overlay._normalized(QPointF(1200, 900))
    assert normalized_to_pixel(grid.x, grid.y, ScreenSpec(1920, 1080)) == (1200, 900)
    assert overlay._point(Grid(1, 1)) == QPointF(1919, 1079)
    overlay.close()


def test_explicit_native_extent_and_negative_origin_at_scaled_dpr(
    app: QApplication,
) -> None:
    class ScaledOverlay(BerryOverlay):
        def devicePixelRatioF(self) -> float:
            return 1.5

    overlay = ScaledOverlay()
    screen = app.primaryScreen()
    assert screen is not None
    spec = ScreenSpec(2560, 1440, -2560, -200)
    overlay.set_screen(screen, native_screen=spec)
    overlay.resize(1707, 960)
    point = QPointF(1200 / 1.5, 900 / 1.5)
    grid = overlay._normalized(point)
    assert normalized_to_pixel(grid.x, grid.y, spec) == (-1360, 700)
    assert overlay._point(grid) == point
    overlay.close()


def test_hit_surface_covers_hollow_nodes_and_halos_only_in_edit(
    app: QApplication,
) -> None:
    overlay = BerryOverlay()
    overlay.resize(500, 500)
    overlay.set_session(session())
    overlay.show()
    assert overlay._hit_surface is None
    overlay.set_editing(True)
    app.processEvents()
    surface = overlay._hit_surface
    assert surface is not None
    assert overlay.windowFlags() & Qt.WindowType.WindowTransparentForInput
    offset = surface.geometry().topLeft() - overlay.geometry().topLeft()
    for point in (QPoint(100, 100), QPoint(109, 100), QPoint(300, 100)):
        assert surface.mask().contains(point - offset)
    for point in (QPoint(32, 32), QPoint(200, 100), QPoint(120, 100)):
        assert not surface.mask().contains(point - offset)
    overlay.set_node_size(20)
    offset = surface.geometry().topLeft() - overlay.geometry().topLeft()
    assert surface.mask().contains(QPoint(112, 100) - offset)
    overlay.set_editing(False)
    assert overlay._hit_surface is None
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not isValid(surface)
    overlay.close()


def test_hit_surface_forwards_drag_and_narrow_keyboard_intents(
    app: QApplication,
) -> None:
    overlay = BerryOverlay()
    overlay.resize(500, 500)
    overlay.set_session(session())
    overlay.set_editing(True)
    overlay.show()
    app.processEvents()
    surface = overlay._hit_surface
    assert surface is not None
    moves, shortcuts, exits, selections = [], [], [], []
    overlay.nodeMoved.connect(lambda key, grid: moves.append((key, grid)))
    overlay.editingShortcutRequested.connect(shortcuts.append)
    overlay.editingExitRequested.connect(lambda: exits.append(True))
    overlay.selectionChanged.connect(selections.append)
    offset = surface.geometry().topLeft() - overlay.geometry().topLeft()
    start = QPoint(300, 100) - offset
    end = QPoint(350, 150) - offset
    QTest.mousePress(surface, Qt.MouseButton.LeftButton, pos=start)
    assert selections == [frozenset({'release'})]
    QTest.mouseMove(surface, end)
    QTest.mouseRelease(surface, Qt.MouseButton.LeftButton, pos=end)
    assert moves == [('release', Grid(.7, .3))]
    QTest.keyClick(surface, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClick(surface, Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClick(surface, Qt.Key.Key_Delete)
    QTest.keyClick(surface, Qt.Key.Key_Return)
    assert shortcuts == ['undo', 'redo', 'delete', 'properties']
    QTest.mousePress(surface, Qt.MouseButton.LeftButton, pos=start)
    QTest.keyClick(surface, Qt.Key.Key_Escape)
    assert not exits and overlay._drag_id is None
    QTest.mouseRelease(surface, Qt.MouseButton.LeftButton, pos=end)
    assert len(moves) == 1
    QTest.keyClick(surface, Qt.Key.Key_Escape)
    assert exits == [True]
    overlay.show_capture_batch((session().events[0],))
    assert overlay._hit_surface is None
    overlay.close()


def test_clicking_node_halo_preserves_position_and_drag_offset(
    app: QApplication,
) -> None:
    overlay = BerryOverlay()
    overlay.resize(500, 500)
    overlay.set_session(session())
    overlay.set_editing(True)
    overlay.show()
    app.processEvents()
    surface = overlay._hit_surface
    assert surface is not None
    offset = surface.geometry().topLeft() - overlay.geometry().topLeft()
    halo = QPoint(109, 100) - offset
    moves = []
    overlay.nodeMoved.connect(lambda key, grid: moves.append((key, grid)))
    QTest.mouseClick(surface, Qt.MouseButton.LeftButton, pos=halo)
    assert not moves
    QTest.mousePress(surface, Qt.MouseButton.LeftButton, pos=halo)
    QTest.mouseRelease(surface, Qt.MouseButton.LeftButton, pos=halo + QPoint(50, 0))
    assert moves == [('press', Grid(.3, .2))]
    overlay.close()


def test_desktop_overlay_keys_select_edit_and_return_focus(
    app: QApplication, tmp_path: Path,
) -> None:
    controller = DesktopController(NativeBoundary(), (DISPLAY,), tmp_path)
    desktop = DesktopApplication(controller)
    window, overlay = desktop.window, desktop.overlay
    try:
        window.show()
        controller.insert()
        window.overlay_check.setChecked(True)
        window.overlay_edit_check.setChecked(True)
        app.processEvents()
        surface = overlay._hit_surface
        assert surface is not None
        point = overlay._point(controller.editor.session.events[0].grid).toPoint()
        offset = surface.geometry().topLeft() - overlay.geometry().topLeft()
        QTest.mouseClick(surface, Qt.MouseButton.LeftButton, pos=point - offset)
        assert controller.editor.selection
        surface.activateWindow()
        surface.setFocus()
        app.processEvents()
        QTest.keyClick(surface, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        app.processEvents()
        assert len(controller.editor.session.events) == 0
        assert not window.overlay_edit_check.isChecked()
        assert window.timeline.hasFocus()
        QTest.keyClick(window.timeline, Qt.Key.Key_Y,
                       Qt.KeyboardModifier.ControlModifier)
        assert len(controller.editor.session.events) == 1
        window.overlay_edit_check.setChecked(True)
        app.processEvents()
        surface = overlay._hit_surface
        assert surface is not None
        point = overlay._point(controller.editor.session.events[0].grid).toPoint()
        offset = surface.geometry().topLeft() - overlay.geometry().topLeft()
        QTest.mouseClick(surface, Qt.MouseButton.LeftButton, pos=point - offset)
        QTest.keyClick(surface, Qt.Key.Key_Return)
        app.processEvents()
        assert window.time_spin.hasFocus()
        assert not window.overlay_edit_check.isChecked()
        window.overlay_edit_check.setChecked(True)
        app.processEvents()
        surface = overlay._hit_surface
        assert surface is not None
        QTest.keyClick(surface, Qt.Key.Key_Escape)
        app.processEvents()
        assert not window.overlay_edit_check.isChecked()
        assert window.timeline.hasFocus()
    finally:
        controller.editor.mark_saved()
        controller.shutdown()
        overlay.close()
        window.close()
