"""Visible overlay damage stays local while preserving old/new marker pixels."""

from __future__ import annotations

import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtCore import QPoint, QRect
from PySide6.QtGui import QPaintEvent
from PySide6.QtWidgets import QApplication

from maus.domain.session import Action, Event, Grid
from maus.ui.overlay import BerryOverlay


class MeasuredOverlay(BerryOverlay):
    def __init__(self) -> None:
        super().__init__()
        self.painted: list[QRect] = []

    def paintEvent(self, event: QPaintEvent) -> None:
        self.painted.append(event.rect())
        super().paintEvent(event)


@pytest.fixture(scope='module')
def app() -> QApplication:
    instance = QApplication.instance()
    return instance if isinstance(instance, QApplication) else QApplication([])


def node(identifier: str, x: int, y: int, kind: str = 'move') -> Event:
    return Event(identifier, int(identifier), Grid(x / 400, y / 300),
                 Action(kind, 'left', ()))


def test_move_repaints_old_and_new_markers_without_full_display(
    app: QApplication,
) -> None:
    overlay = MeasuredOverlay()
    overlay.resize(400, 300)
    overlay.set_grid_visible(False)
    overlay.show()
    overlay.show_capture_batch((node('1', 83, 77),))
    app.processEvents()
    before = overlay.grab().toImage()
    assert before.pixelColor(83, 77).alpha() > 0
    overlay.painted.clear()
    overlay.show_capture_batch((node('2', 115, 79),))
    app.processEvents()
    assert overlay.painted
    damage = overlay.painted[-1]
    assert damage.contains(QPoint(83, 77)) and damage.contains(QPoint(115, 79))
    assert damage.width() * damage.height() < 400 * 300 / 10
    after = overlay.grab().toImage()
    assert after.pixelColor(83, 77).alpha() == 0
    assert after.pixelColor(115, 79).alpha() > 0
    overlay.close()


def test_grid_cache_is_bounded_and_keeps_global_alignment(app: QApplication) -> None:
    overlay = MeasuredOverlay()
    overlay.resize(1920, 1080)
    overlay.show()
    app.processEvents()
    image = overlay.grab().toImage()
    assert image.pixelColor(96, 96).alpha() > 0
    assert image.pixelColor(100, 100).alpha() == 0
    assert overlay._grid.width() * overlay._grid.height() <= 4096
    overlay.update(QRect(91, 91, 20, 20))
    app.processEvents()
    after = overlay.grab().toImage()
    assert after.pixelColor(96, 96) == image.pixelColor(96, 96)
    assert after.pixelColor(100, 100).alpha() == 0
    overlay.close()


def test_ripple_cap_eviction_clears_the_evicted_location(app: QApplication) -> None:
    overlay = MeasuredOverlay()
    overlay.resize(400, 300)
    overlay.show()
    old, recent = Grid(83 / 400, 77 / 300), Grid(315 / 400, 221 / 300)
    overlay.show_capture_point(old)
    overlay._timer.stop()
    app.processEvents()
    for _ in range(15):
        overlay.show_capture_point(recent)
        overlay._timer.stop()
    app.processEvents()
    overlay.painted.clear()
    overlay.show_capture_point(recent)
    overlay._timer.stop()
    app.processEvents()
    assert len(overlay._click_ripples) == 16
    assert all(point == recent for point, _ in overlay._click_ripples)
    assert overlay.painted[-1].contains(QPoint(83, 77))
    assert overlay.painted[-1].contains(QPoint(315, 221))
    overlay.close()
