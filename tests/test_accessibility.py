"""Keyboard and rendered accessibility behavior through real offscreen Qt events."""

from __future__ import annotations

import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QAccessible
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QVBoxLayout, QWidget

from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata
from maus.domain.timeline import TimelineEditor
from maus.ui.overlay import BerryOverlay
from maus.ui.timeline import TimelineView
from maus.ui.window import MainWindow


@pytest.fixture(scope='module')
def app() -> QApplication:
    instance = QApplication.instance()
    return instance if isinstance(instance, QApplication) else QApplication([])


@pytest.fixture
def session() -> MausDataMap:
    return MausDataMap(
        Header('1.0', '2026-09-14', 5000, (1000, 1000)),
        tuple(
            Event(str(i), i * 1000, Grid(i / 5, i / 5), Action(kind, 'left', ()))
            for i, kind in enumerate(('click', 'release', 'drag', 'move'), 1)
        ),
        Metadata((), '', ''),
    )


def test_tab_traverses_nodes_then_leaves_timeline(
    app: QApplication, session: MausDataMap
) -> None:
    container = QWidget()
    layout = QVBoxLayout(container)
    before, after = QPushButton('Before'), QPushButton('After')
    view = TimelineView()
    for widget in (before, view, after):
        layout.addWidget(widget)
    view.set_session(session)
    container.show()
    view.set_selection({'1'})
    view.setFocus()
    app.processEvents()
    selected = []
    view.selectionChanged.connect(selected.append)
    QTest.keyClick(view, Qt.Key.Key_Tab)
    assert selected[-1] == frozenset({'2'}) and view.hasFocus()
    accessible = QAccessible.queryAccessibleInterface(view)
    assert accessible is not None
    assert 'left release, 2000 milliseconds' in accessible.text(QAccessible.Text.Name)
    QTest.keyClick(view, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
    assert selected[-1] == frozenset({'1'}) and view.hasFocus()
    QTest.keyClick(view, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
    assert before.hasFocus()
    view.set_selection({'4'})
    view.setFocus()
    QTest.keyClick(view, Qt.Key.Key_Tab)
    assert after.hasFocus()
    container.close()


def test_modified_arrows_nudge_selection_and_escape_cancels_drag(
    app: QApplication, session: MausDataMap
) -> None:
    view = TimelineView()
    view.resize(720, 300)
    view.set_session(session)
    view.set_selection({'1', '2'})
    view.show()
    app.processEvents()
    shifts = []
    view.shiftRequested.connect(lambda ids, delta: shifts.append((ids, delta)))
    QTest.keyClick(view, Qt.Key.Key_Right, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClick(view, Qt.Key.Key_Left, Qt.KeyboardModifier.ShiftModifier)
    assert shifts == [(frozenset({'1', '2'}), 1), (frozenset({'1', '2'}), -100)]
    point = view.event_point('1').toPoint()
    QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=point)
    QTest.mouseMove(view, point + QPoint(60, 0))
    QTest.keyClick(view, Qt.Key.Key_Escape)
    QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=point + QPoint(60, 0))
    assert len(shifts) == 2
    assert view.event_point('1').toPoint() == point
    view.close()


def test_enter_opens_properties_and_escape_discards_draft(
    app: QApplication, session: MausDataMap
) -> None:
    window = MainWindow()
    window.update_session(session)
    window.set_selection({'1'})
    window.show()
    window.timeline.setFocus()
    app.processEvents()
    edits = []
    window.eventUpdated.connect(lambda key, values: edits.append((key, values)))
    QTest.keyClick(window.timeline, Qt.Key.Key_Return)
    assert window.time_spin.hasFocus()
    window.time_spin.selectAll()
    QTest.keyClicks(window.time_spin, '1500')
    QTest.keyClick(window.time_spin, Qt.Key.Key_Escape)
    assert window.timeline.hasFocus()
    assert window.time_spin.value() == 1000 and not edits
    window.close()


def test_keyboard_nudge_is_one_undoable_edit_and_properties_apply(
    app: QApplication, session: MausDataMap
) -> None:
    editor = TimelineEditor(session)
    window = MainWindow()
    window.update_session(session)

    def shifted(ids: frozenset[str], delta: int) -> None:
        editor.shift(ids, delta, snap_ms=0)
        window.update_session(editor.session)

    def updated(identifier: str, values: dict) -> None:
        editor.update(identifier, **values)
        window.update_session(editor.session)

    window.timeline.shiftRequested.connect(shifted)
    window.eventUpdated.connect(updated)
    window.set_selection({'1', '2'})
    window.show()
    window.timeline.setFocus()
    app.processEvents()
    QTest.keyClick(
        window.timeline, Qt.Key.Key_Right, Qt.KeyboardModifier.ControlModifier
    )
    assert [node.time for node in editor.session.events[:2]] == [1001, 2001]
    editor.undo()
    assert editor.session == session
    window.update_session(editor.session)
    window.set_selection({'1'})
    QTest.keyClick(window.timeline, Qt.Key.Key_Return)
    window.time_spin.selectAll()
    QTest.keyClicks(window.time_spin, '1500')
    window.apply_button.setFocus()
    QTest.keyClick(window.apply_button, Qt.Key.Key_Space)
    assert editor.session.events[0].time == 1500
    editor.undo()
    assert editor.session == session
    window.close()


def test_high_contrast_changes_rendered_views_and_retains_shape_cues(
    app: QApplication, session: MausDataMap
) -> None:
    view = TimelineView()
    view.resize(720, 300)
    view.set_session(session)
    view.show()
    overlay = BerryOverlay()
    overlay.resize(500, 500)
    overlay.set_session(session)
    overlay.set_position(2500)
    overlay.set_grid_visible(False)
    overlay.show()
    app.processEvents()
    normal = view.grab().toImage()
    view.set_high_contrast(True)
    overlay.set_high_contrast(True)
    contrast = view.grab().toImage()
    assert normal.pixelColor(5, 5) != contrast.pixelColor(5, 5)
    assert contrast.pixelColor(5, 5).name() == '#000000'
    # The filled press and hollow release remain distinguishable without hue.
    press = view.event_point('1').toPoint()
    release = view.event_point('2').toPoint()
    assert contrast.pixelColor(press).lightness() > 200
    assert contrast.pixelColor(release).lightness() < 40
    overlay_image = overlay.grab().toImage()
    assert overlay_image.pixelColor(200, 200).alpha() == 0
    assert overlay_image.pixelColor(200, 194).alpha() > 200
    view.close()
    overlay.close()


def test_high_contrast_menu_controls_timeline_and_opacity(
    app: QApplication, session: MausDataMap
) -> None:
    window = MainWindow()
    window.update_session(session)
    window.show()
    app.processEvents()
    changes = []
    window.highContrastChanged.connect(changes.append)
    window.high_contrast_action.trigger()
    assert changes == [True]
    assert not window.opacity_slider.isEnabled()
    assert window.timeline.grab().toImage().pixelColor(5, 5).name() == '#000000'
    window.high_contrast_action.trigger()
    assert changes == [True, False] and window.opacity_slider.isEnabled()
    window.close()


def test_overlay_escape_cancels_uncommitted_position(
    app: QApplication, session: MausDataMap
) -> None:
    overlay = BerryOverlay()
    overlay.resize(500, 500)
    overlay.set_session(session)
    overlay.set_selection({'1'})
    overlay.set_editing(True)
    overlay.show()
    app.processEvents()
    changes = []
    overlay.nodeMoved.connect(lambda key, grid: changes.append((key, grid)))
    QTest.mousePress(overlay, Qt.MouseButton.LeftButton, pos=QPoint(100, 100))
    QTest.mouseMove(overlay, QPoint(200, 200))
    QTest.keyClick(overlay, Qt.Key.Key_Escape)
    QTest.mouseRelease(overlay, Qt.MouseButton.LeftButton, pos=QPoint(200, 200))
    assert not changes
    overlay.close()


def test_space_activates_focused_control_and_still_plays_from_timeline(
    app: QApplication, session: MausDataMap
) -> None:
    window = MainWindow()
    window.update_session(session)
    window.show()
    window.overlay_check.setFocus()
    app.processEvents()
    plays = []
    window.playRequested.connect(lambda: plays.append(True))
    QTest.keyClick(window.overlay_check, Qt.Key.Key_Space)
    assert window.overlay_check.isChecked() and not plays
    window.timeline.setFocus()
    QTest.keyClick(window.timeline, Qt.Key.Key_Space)
    assert plays == [True]
    window.close()
