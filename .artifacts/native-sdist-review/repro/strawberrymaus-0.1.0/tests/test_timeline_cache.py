"""Real paint work stays incremental without changing stored events or gestures."""

from __future__ import annotations

import os
from dataclasses import replace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QInputDialog

from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata
from maus.ui.timeline import TimelineView
from maus.ui.window import MainWindow


class MeasuredTimeline(TimelineView):
    def __init__(self) -> None:
        super().__init__()
        self.nodes_drawn: list[str] = []

    def _draw_node(self, painter: QPainter, node: Event, **kwargs: bool) -> None:
        self.nodes_drawn.append(node.id)
        super()._draw_node(painter, node, **kwargs)


@pytest.fixture(scope='module')
def app() -> QApplication:
    instance = QApplication.instance()
    return instance if isinstance(instance, QApplication) else QApplication([])


def node(index: int, timestamp: int | None = None) -> Event:
    return Event(
        str(index), index * 10 if timestamp is None else timestamp,
        Grid(0.5, 0.5), Action('move', 'left', ()),
    )


def session() -> MausDataMap:
    return MausDataMap(
        Header('1.0', '2026-09-14', 1000, (1000, 1000)),
        tuple(node(index) for index in range(1, 101)), Metadata((), '', ''),
    )


def test_append_and_playhead_do_not_redraw_historical_nodes(app: QApplication) -> None:
    view = MeasuredTimeline()
    view.resize(720, 300)
    original = session()
    view.set_session(original)
    view.show()
    app.processEvents()
    view.nodes_drawn.clear()
    for index in range(101, 111):
        view.append_events((node(index),), index * 10)
        view.set_position(index * 10)
        app.processEvents()
    assert view.nodes_drawn == [str(index) for index in range(101, 111)]
    view.nodes_drawn.clear()
    view.set_position(1200)
    app.processEvents()
    assert view.nodes_drawn == []
    assert len(view._events) == 110
    assert tuple(view._events[:100]) == original.events
    view.close()


def test_live_page_stays_fixed_until_next_window(app: QApplication) -> None:
    view = TimelineView()
    view.set_session(session())
    view.resize(720, 300)
    view.show()
    app.processEvents()
    offsets = []
    view.viewChanged.connect(lambda offset, window: offsets.append(offset))
    view.append_events((node(501, 5001),), 5001)
    first_page = offsets[-1]
    view.append_events((node(502, 5008),), 5008)
    assert first_page == 5000 and offsets[-1] == 5000
    assert offsets == [5000]
    assert 72 <= view.event_point('502').x() <= view.width() - 16
    view.close()


def test_live_page_scrollbar_represents_the_visible_page(app: QApplication) -> None:
    window = MainWindow()
    window.update_session(session())
    window.timeline.append_events((node(501, 5001),), 5001)
    assert window.offset_scroll.value() == 5000
    assert window.offset_scroll.maximum() == 5000
    window.timeline.append_events((node(502, 5008),), 5008)
    assert window.offset_scroll.value() == 5000
    window.close()


def test_replacing_live_recording_resets_out_of_range_page(app: QApplication) -> None:
    from maus.application.controller import empty_session

    window = MainWindow()
    window.timeline.append_events((node(501, 5001),), 5001)
    assert window.offset_scroll.value() == 5000
    window.update_session(empty_session())
    assert window.timeline._offset == window.offset_scroll.value() == 0
    assert window.offset_scroll.maximum() == 0
    window.timeline.append_events((node(1, 10),), 10)
    assert 72 <= window.timeline.event_point('1').x() <= window.timeline.width() - 16
    window.close()


def test_cached_pixels_rebuild_for_edit_resize_and_contrast(app: QApplication) -> None:
    view = MeasuredTimeline()
    view.resize(720, 300)
    current = session()
    view.set_session(current)
    view.show()
    app.processEvents()
    before = view.grab().toImage()
    moved = replace(current.events[-1], time=4000)
    view.set_session(replace(current, events=(*current.events[:-1], moved),
                             header=replace(current.header, duration=4000)))
    after = view.grab().toImage()
    assert before != after
    point = view.event_point('100').toPoint()
    assert after.pixelColor(point) != after.pixelColor(point + QPoint(20, 0))
    view.set_selection({'100'})
    QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=point)
    QTest.mouseMove(view, point - QPoint(60, 0))
    QTest.keyClick(view, Qt.Key.Key_Escape)
    QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=point - QPoint(60, 0))
    assert view.event_point('100').toPoint() == point
    view.resize(850, 320)
    view.set_high_contrast(True)
    assert view.grab().toImage().pixelColor(5, 5).name() == '#000000'
    view.close()


def test_view_settings_dialogs_invalidate_pixels_and_keep_session(
    app: QApplication,
) -> None:
    window = MainWindow()
    original = session()
    window.update_session(original)
    window.show()
    app.processEvents()
    old = window.timeline.grab().toImage()
    node_sizes, path_widths = [], []
    window.nodeSizeChanged.connect(node_sizes.append)
    window.pathWidthChanged.connect(path_widths.append)

    def choose_size() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, QInputDialog)
        dialog.setDoubleValue(20)
        dialog.accept()

    def choose_width() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, QInputDialog)
        dialog.setDoubleValue(4)
        dialog.accept()

    QTimer.singleShot(0, choose_size)
    window.node_size_action.trigger()
    QTimer.singleShot(0, choose_width)
    window.path_width_action.trigger()
    assert node_sizes == [20.0] and path_widths == [4.0]
    assert window.timeline.grab().toImage() != old
    assert tuple(window.timeline._events) == original.events
    point = window.timeline.event_point('100').toPoint()
    selected = []
    window.timeline.selectionChanged.connect(selected.append)
    QTest.mouseClick(window.timeline, Qt.MouseButton.LeftButton,
                     pos=point + QPoint(0, 12))
    assert selected[-1] == frozenset({'100'})
    window.close()


def test_repeated_playhead_updates_reuse_single_backing_store(
    app: QApplication,
) -> None:
    view = MeasuredTimeline()
    view.set_session(session())
    view.show()
    app.processEvents()
    cache_key = view._canvas.cacheKey()
    view.nodes_drawn.clear()
    for position in range(100, 1000, 10):
        view.set_position(position)
        app.processEvents()
    assert view._canvas.cacheKey() == cache_key
    assert not view.nodes_drawn
    assert view._canvas.width() == round(view.width() * view.devicePixelRatioF())
    assert view._canvas.height() == round(view.height() * view.devicePixelRatioF())
    view.close()


def test_font_change_rebuilds_ruler_cache(app: QApplication) -> None:
    view = MeasuredTimeline()
    view.set_session(session())
    view.show()
    app.processEvents()
    original_key = view._canvas.cacheKey()
    view.nodes_drawn.clear()
    font = view.font()
    font.setPointSize(18)
    view.setFont(font)
    app.processEvents()
    assert view._canvas.cacheKey() != original_key
    assert len(view.nodes_drawn) == 100
    view.nodes_drawn.clear()
    view.set_position(1200)
    app.processEvents()
    assert not view.nodes_drawn
    view.close()
