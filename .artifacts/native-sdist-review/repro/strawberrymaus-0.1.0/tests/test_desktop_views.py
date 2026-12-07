"""Offscreen Qt interaction tests; not native desktop acceptance."""

import os
from collections.abc import Iterator

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata
from maus.ui.overlay import BerryOverlay
from maus.ui.timeline import TimelineView
from maus.ui.window import MainWindow


@pytest.fixture(scope='module')
def app() -> Iterator[QApplication]:
    application = QApplication.instance() or QApplication([])
    assert isinstance(application, QApplication)
    yield application
    application.processEvents()


@pytest.fixture
def session() -> MausDataMap:
    return MausDataMap(
        Header('1.0', '2026-09-14', 5000, (1920, 1080)),
        (
            Event('one', 1000, Grid(0.25, 0.25), Action('click', 'left', ())),
            Event('two', 2000, Grid(0.5, 0.5), Action('release', 'left', ())),
            Event('three', 3000, Grid(0.75, 0.75), Action('click', 'right', ())),
        ),
        Metadata((), '', 'test'),
    )


def test_timeline_click_drag_and_keyboard_are_real_intents(
    app: QApplication, session: MausDataMap
) -> None:
    view = TimelineView()
    view.resize(720, 300)
    view.set_session(session)
    view.show()
    app.processEvents()
    selections, shifts, seeks = [], [], []
    view.selectionChanged.connect(selections.append)
    view.shiftRequested.connect(lambda ids, delta: shifts.append((ids, delta)))
    view.seekRequested.connect(seeks.append)
    point = view.event_point('one').toPoint()
    QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=point)
    assert selections[-1] == frozenset({'one'})
    destination = point + QPoint(64, 0)
    QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=point)
    QTest.mouseMove(view, destination)
    QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=destination)
    assert len(shifts) == 1 and shifts[0][0] == frozenset({'one'})
    assert shifts[0][1] > 0
    assert session.events[0].time == 1000
    QTest.keyClick(view, Qt.Key.Key_Right)
    assert selections[-1] == frozenset({'two'}) and seeks[-1] == 2000
    assert not view.grab().isNull()
    view.close()


def test_timeline_marquee_selects_multiple_and_ruler_seeks(
    app: QApplication, session: MausDataMap
) -> None:
    view = TimelineView()
    view.resize(720, 300)
    view.set_session(session)
    view.show()
    app.processEvents()
    selections, seeks = [], []
    view.selectionChanged.connect(selections.append)
    view.seekRequested.connect(seeks.append)
    start = view.event_point('one').toPoint() - QPoint(15, 15)
    end = view.event_point('two').toPoint() + QPoint(15, 15)
    QTest.mousePress(
        view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, start
    )
    QTest.mouseMove(view, end)
    QTest.mouseRelease(
        view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, end
    )
    assert selections[-1] == frozenset({'one', 'two'})
    QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=QPoint(400, 12))
    assert 0 < seeks[-1] < 5000
    view.close()


def test_overlay_edits_normalized_coordinates_only_on_release(
    app: QApplication, session: MausDataMap
) -> None:
    overlay = BerryOverlay()
    overlay.resize(400, 400)
    overlay.set_session(session)
    overlay.set_selection({'one'})
    overlay.set_editing(True)
    overlay.show()
    app.processEvents()
    moves = []
    overlay.nodeMoved.connect(lambda identifier, grid: moves.append((identifier, grid)))
    QTest.mousePress(overlay, Qt.MouseButton.LeftButton, pos=QPoint(100, 100))
    QTest.mouseMove(overlay, QPoint(200, 220))
    assert moves == []
    QTest.mouseRelease(overlay, Qt.MouseButton.LeftButton, pos=QPoint(200, 220))
    assert moves[0][0] == 'one'
    assert moves[0][1].x == pytest.approx(200 / 400)
    assert moves[0][1].y == pytest.approx(220 / 400)
    overlay.set_editing(False)
    assert overlay.windowFlags() & Qt.WindowType.WindowTransparentForInput
    overlay.close()


def test_window_state_and_property_edit_are_visible_intents(
    app: QApplication, session: MausDataMap
) -> None:
    window = MainWindow()
    window.update_session(session)
    window.set_selection({'one'})
    window.populate_displays([('screen-a', 'Main display')])
    window.show()
    app.processEvents()
    edits, recordings = [], []
    window.eventUpdated.connect(
        lambda identifier, values: edits.append((identifier, values))
    )
    window.recordRequested.connect(lambda: recordings.append(True))
    window.time_spin.setValue(1500)
    QTest.mouseClick(window.apply_button, Qt.MouseButton.LeftButton)
    assert edits[-1][0] == 'one' and edits[-1][1]['time'] == 1500
    QTest.mouseClick(window.record_button, Qt.MouseButton.LeftButton)
    assert recordings == [True]
    window.set_state('recording', 'Recording on Main display')
    assert 'Recording' in window.status_label.text()
    assert window.stop_button.isEnabled()
    assert not window.apply_button.isEnabled()
    assert not window.grab().isNull()
    window.close()


def test_incremental_capture_appends_without_replacing_existing_events(
    app: QApplication, session: MausDataMap
) -> None:
    view = TimelineView()
    view.set_session(session)
    node = Event('four', 4000, Grid(0.5, 0.5), Action('move', 'left', ()))
    view.append_events((node,), duration_ms=4500)
    view.resize(720, 300)
    view.show()
    selected = []
    view.selectionChanged.connect(selected.append)
    QTest.mouseClick(
        view, Qt.MouseButton.LeftButton, pos=view.event_point('four').toPoint()
    )
    assert selected[-1] == frozenset({'four'})
    assert view.event_point('one').x() < view.event_point('four').x()
    assert not view.grab().isNull()
    view.close()


def test_clicking_unsnapped_node_does_not_change_its_time(
    app: QApplication, session: MausDataMap
) -> None:
    from dataclasses import replace

    node = replace(session.events[0], time=1003)
    view = TimelineView()
    view.set_session(replace(session, events=(node, *session.events[1:])))
    view.resize(720, 300)
    view.show()
    shifts = []
    view.shiftRequested.connect(lambda ids, delta: shifts.append(delta))
    QTest.mouseClick(
        view, Qt.MouseButton.LeftButton, pos=view.event_point('one').toPoint()
    )
    assert shifts == []
    view.close()


def test_paused_playback_keeps_resume_and_stop_but_disables_edits(
    app: QApplication, session: MausDataMap
) -> None:
    window = MainWindow()
    window.update_session(session)
    window.populate_displays([('one', 'Main display')])
    window.set_selection({'one'})
    window.set_state('paused', 'Playback paused')
    assert window.play_button.text() == 'Resume' and window.play_button.isEnabled()
    assert window.stop_button.isEnabled()
    assert not window.record_button.isEnabled()
    assert not window.apply_button.isEnabled()
    assert not window.timeline.isEnabled()
    assert not window.speed_combo.isEnabled() and not window.loop_check.isEnabled()
    window.close()


def test_capture_ripple_expires_without_continuous_animation(app: QApplication) -> None:
    overlay = BerryOverlay()
    overlay.resize(100, 100)
    overlay.set_grid_visible(False)
    overlay.show()
    overlay.show_capture_point(Grid(0.5, 0.5))
    initial = overlay.grab().toImage()
    assert any(initial.pixelColor(x, 50).alpha() for x in range(100))
    QTest.qWait(350)
    final = overlay.grab().toImage()
    assert not any(final.pixelColor(x, 50).alpha() for x in range(100))
    overlay.close()
