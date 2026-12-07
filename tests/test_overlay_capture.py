"""Live overlay feedback follows observed presses and per-button drag geometry."""

from __future__ import annotations

import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata
from maus.ui.overlay import BerryOverlay


@pytest.fixture(scope='module')
def app() -> QApplication:
    instance = QApplication.instance()
    return instance if isinstance(instance, QApplication) else QApplication([])


def sample(identifier: str, kind: str, x: float, y: float,
           button: str = 'left', time: int = 0) -> Event:
    return Event(identifier, time, Grid(x, y), Action(kind, button, ()))


def snapshot(events: tuple[Event, ...] = ()) -> MausDataMap:
    return MausDataMap(
        Header('1.0', '2026-09-14', max((e.time for e in events), default=0),
               (1000, 1000)), events, Metadata((), '', ''),
    )


def test_only_observed_presses_start_or_extend_ripples(app: QApplication) -> None:
    overlay = BerryOverlay()
    overlay.resize(500, 500)
    overlay.set_session(snapshot())
    overlay.set_grid_visible(False)
    overlay.show()
    overlay.show_capture_batch((sample('move', 'move', .2, .2),
                                sample('release', 'release', .2, .2)))
    assert not overlay._timer.isActive() and overlay._ripple is None
    overlay.show_capture_batch((sample('press', 'click', .2, .2),))
    started = tuple(overlay._click_ripples)
    assert len(started) == 1 and overlay._timer.isActive()
    overlay.show_capture_batch((sample('drag', 'drag', .4, .2),
                                sample('up', 'release', .6, .2),
                                sample('free', 'move', .8, .2)))
    assert tuple(overlay._click_ripples) == started
    QTest.qWait(330)
    assert not overlay._timer.isActive() and overlay._ripple is None
    assert not overlay.grab().isNull()
    overlay.close()


def test_live_paths_handle_interleaved_buttons_without_cross_connections(
    app: QApplication,
) -> None:
    overlay = BerryOverlay()
    overlay.resize(501, 501)
    overlay.set_session(snapshot())
    overlay.set_grid_visible(False)
    overlay.set_high_contrast(True)
    overlay.set_node_size(20)
    overlay.set_path_width(4)
    overlay.show()
    overlay.show_capture_batch((
        sample('lp', 'click', .1, .2), sample('rp', 'click', .1, .8, 'right'),
        sample('ld', 'drag', .4, .2), sample('rd', 'drag', .4, .8, 'right'),
        sample('lu', 'release', .7, .2), sample('rd2', 'drag', .7, .8, 'right'),
    ))
    assert len(overlay._click_ripples) == 2
    assert overlay._live_held == {'right'}
    image = overlay.grab().toImage()
    assert any(image.pixelColor(x, 100).alpha() > 200 for x in range(90, 300))
    assert any(image.pixelColor(x, 400).alpha() > 200 for x in range(90, 300))
    assert all(image.pixelColor(x, 250).alpha() == 0 for x in range(90, 300))
    previous = tuple(overlay._live_paths['left'])
    overlay.show_capture_batch((sample('free', 'move', .9, .5),))
    assert tuple(overlay._live_paths['left']) == previous
    overlay.close()


def test_live_preview_is_bounded_and_new_session_restores_selection(
    app: QApplication,
) -> None:
    overlay = BerryOverlay()
    overlay.resize(501, 501)
    overlay.set_session(snapshot())
    overlay.show_capture_batch((sample('start', 'click', .1, .1),))
    overlay.show_capture_batch(tuple(
        sample(str(i), 'drag', (i % 100) / 100, .3, time=i)
        for i in range(2000)
    ))
    assert len(overlay._live_paths['left']) == 256
    assert len(overlay._live_nodes) == 1 and not overlay._events
    old = sample('old', 'click', .2, .2)
    overlay.set_session(snapshot((old,)))
    overlay.set_selection({'old'})
    overlay.set_grid_visible(False)
    overlay.set_editing(True)
    overlay.show()
    app.processEvents()
    QTest.mousePress(overlay, Qt.MouseButton.LeftButton, pos=QPoint(100, 100))
    new = sample('new', 'click', .8, .8, time=10000)
    overlay.set_session(snapshot((new,)))
    assert not overlay._selection and not overlay._live_paths
    QTest.mouseRelease(overlay, Qt.MouseButton.LeftButton, pos=QPoint(150, 150))
    overlay.set_selection({'new'})
    assert [event.id for event in overlay._visible] == ['new']
    moves = []
    overlay.nodeMoved.connect(lambda identifier, grid: moves.append((identifier, grid)))
    QTest.mousePress(overlay, Qt.MouseButton.LeftButton,
                     pos=overlay._point(new.grid).toPoint())
    QTest.mouseRelease(overlay, Qt.MouseButton.LeftButton, pos=QPoint(350, 350))
    assert moves == [('new', Grid(350 / 501, 350 / 501))]
    overlay.close()


def test_snapshot_paths_preserve_interleaved_button_geometry(app: QApplication) -> None:
    overlay = BerryOverlay()
    overlay.resize(501, 501)
    overlay.set_grid_visible(False)
    overlay.set_high_contrast(True)
    overlay.set_path_width(4)
    overlay.set_session(snapshot((
        sample('lp', 'click', .1, .2), sample('rp', 'click', .1, .8, 'right'),
        sample('ld', 'drag', .7, .2), sample('rd', 'drag', .7, .8, 'right'),
    )))
    overlay.show()
    image = overlay.grab().toImage()
    assert any(image.pixelColor(x, 100).alpha() > 200 for x in range(90, 300))
    assert any(image.pixelColor(x, 400).alpha() > 200 for x in range(90, 300))
    assert all(image.pixelColor(x, 250).alpha() == 0 for x in range(90, 300))
    overlay.close()
