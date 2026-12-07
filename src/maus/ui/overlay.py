"""BerryWindow: transparent display-local feedback and explicit spatial editing."""

from __future__ import annotations

import math
import sys
import weakref
from bisect import bisect_left, bisect_right
from collections import deque
from collections.abc import Iterable, Sequence
from itertools import islice

from PySide6.QtCore import QElapsedTimer, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QHideEvent,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QMoveEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    QRegion,
    QResizeEvent,
    QScreen,
    QShowEvent,
)
from PySide6.QtWidgets import QWidget

from maus.domain.geometry import ScreenSpec, normalized_to_pixel, pixel_to_normalized
from maus.domain.session import Event, Grid, MausDataMap
from maus.ui.event_index import EventLookup, EventTimes
from maus.ui.theme import LEAF, MUTED, STRAWBERRY, draw_event_node, draw_event_path


class _WindowsHitSurface(QWidget):
    """Edit-only masked input window; visual feedback stays click-through.

    Alpha-zero pixels in a Windows layered window pass input through, including
    hollow node centers. A nearly transparent fill supplies input across each
    masked disk without making painted grid/path pixels interactive. The window
    is cropped to the disks' bounds and destroyed when editing ends.
    """

    def __init__(self, overlay: BerryOverlay) -> None:
        super().__init__(overlay, Qt.WindowType.Tool
                         | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint)
        # Qt owns this child. A strong back-reference can destroy its parent
        # reentrantly when a deferred child deletion drops the last Python ref.
        self._overlay = weakref.ref(overlay)
        self.disposing = False
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName('BerryWindow node editing')
        self.setAccessibleDescription(
            'Drag nodes; Undo, Redo, Delete, Enter for Properties; '
            'Escape exits editing.'
        )

    @property
    def overlay(self) -> BerryOverlay:
        overlay = self._overlay()
        assert overlay is not None
        return overlay

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 1))

    def _forward(self, event: QMouseEvent) -> QMouseEvent:
        offset = self.geometry().topLeft() - self.overlay.geometry().topLeft()
        return QMouseEvent(
            event.type(), event.position() + QPointF(offset), event.globalPosition(),
            event.button(), event.buttons(), event.modifiers(), event.pointingDevice(),
        )

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.overlay.mousePressEvent(self._forward(event))

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self.overlay.mouseMoveEvent(self._forward(event))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self.overlay.mouseReleaseEvent(self._forward(event))

    def keyPressEvent(self, event: QKeyEvent) -> None:
        self.overlay.keyPressEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self.disposing:
            self.overlay.editingExitRequested.emit()
        super().closeEvent(event)


class BerryOverlay(QWidget):
    nodeMoved = Signal(str, object)
    selectionChanged = Signal(object)
    editingShortcutRequested = Signal(str)
    editingExitRequested = Signal()

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAccessibleName('BerryWindow display overlay')
        self._events: Sequence[Event] = ()
        self._times = EventTimes(self._events)
        self._by_id = EventLookup(self._events)
        self._selection: frozenset[str] = frozenset()
        self._visible: tuple[Event, ...] = ()
        self._position = 0
        self._editing = False
        self._native_screen: ScreenSpec | None = None
        self._hit_surface: _WindowsHitSurface | None = None
        self._high_contrast = False
        self._node_size = 12.0
        self._path_width = 1.0
        self._opacity = 0.75
        self._grid_visible = True
        self._grid = QPixmap()
        self._drag_id: str | None = None
        self._drag_point: Grid | None = None
        self._drag_origin = QPointF()
        self._ripple: Grid | None = None
        self._ripple_clock = QElapsedTimer()
        self._ripple_clock.start()
        self._click_ripples: deque[tuple[Grid, int]] = deque(maxlen=16)
        self._live = False
        self._live_paths: dict[str, deque[Grid]] = {}
        self._live_nodes: dict[str, Event] = {}
        self._live_held: set[str] = set()
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._animate)

    def set_session(self, session: MausDataMap) -> None:
        self._live = False
        self._live_paths.clear()
        self._live_nodes.clear()
        self._live_held.clear()
        self._drag_id = None
        self._drag_point = None
        self._click_ripples.clear()
        self._ripple = None
        self._timer.stop()
        self._events = session.events
        self._times = EventTimes(self._events)
        self._by_id = EventLookup(self._events)
        self._selection = frozenset(
            key for key in self._selection if key in self._by_id
        )
        self._refresh()

    def set_selection(self, identifiers: Iterable[str]) -> None:
        self._selection = frozenset(key for key in identifiers if key in self._by_id)
        self._refresh()

    def set_position(self, milliseconds: int) -> None:
        self._position = max(0, milliseconds)
        self._refresh()

    def _refresh(self) -> None:
        if self._live:
            self.update()
            return
        start = max(0, bisect_left(self._times, self._position - 1000) - 1)
        end = bisect_right(self._times, self._position + 1000)
        stride = max(1, (end - start + 1499) // 1500)
        chosen = {event.id: event for event in self._events[start:end:stride]}
        chosen.update((key, self._by_id[key]) for key in islice(self._selection, 1500))
        self._visible = tuple(sorted(chosen.values(), key=lambda event: event.time))
        self._sync_hit_surface()
        self.update()

    def set_screen(
        self, screen: QScreen, *, native_screen: ScreenSpec | None = None,
    ) -> None:
        self._native_screen = native_screen
        if self.windowHandle() is not None:
            self.windowHandle().setScreen(screen)
        self.setGeometry(screen.geometry())
        self._sync_hit_surface()

    def set_editing(self, enabled: bool) -> None:
        self._editing = enabled
        self.setFocusPolicy(
            Qt.FocusPolicy.StrongFocus if enabled else Qt.FocusPolicy.NoFocus
        )
        was_visible = self.isVisible()
        self.setWindowFlag(
            Qt.WindowType.WindowTransparentForInput,
            sys.platform == 'win32' or not enabled,
        )
        self._drag_id = None
        self._drag_point = None
        if was_visible:
            self.show()
        self._sync_hit_surface()

    def _dispose_hit_surface(self) -> None:
        surface, self._hit_surface = self._hit_surface, None
        if surface is not None:
            surface.disposing = True
            surface.close()
            surface.deleteLater()

    def _sync_hit_surface(self) -> None:
        if sys.platform != 'win32':
            return
        if not self._editing or self._live or not self.isVisible() or not self._visible:
            self._dispose_hit_surface()
            return
        radius = max(12, self._node_size / 2 + 6)
        region = QRegion()
        for node in self._visible:
            point = self._point(node.grid)
            bounds = QRect(
                math.floor(point.x() - radius), math.floor(point.y() - radius),
                math.ceil(radius * 2 + 1), math.ceil(radius * 2 + 1),
            )
            region |= QRegion(bounds, QRegion.RegionType.Ellipse)
        region &= QRegion(self.rect())
        if region.isEmpty():
            self._dispose_hit_surface()
            return
        bounds = region.boundingRect()
        if self._hit_surface is None:
            self._hit_surface = _WindowsHitSurface(self)
        surface = self._hit_surface
        surface.setGeometry(bounds.translated(self.geometry().topLeft()))
        surface.setMask(region.translated(-bounds.topLeft()))
        surface.show()
        surface.raise_()

    def set_opacity(self, opacity: float) -> None:
        if not 0.1 <= opacity <= 1.0:
            raise ValueError('Overlay opacity must be in 0.1..1.0')
        self._opacity = opacity
        self.update()

    def set_high_contrast(self, enabled: bool) -> None:
        self._high_contrast = enabled
        self._grid = QPixmap()
        self.update()

    def set_node_size(self, pixels: float) -> None:
        if not 8 <= pixels <= 20:
            raise ValueError('Node size must be within 8..20 logical pixels')
        self._node_size = pixels
        self._sync_hit_surface()
        self.update()

    def set_path_width(self, pixels: float) -> None:
        if not 1 <= pixels <= 4:
            raise ValueError('Path width must be within 1..4 logical pixels')
        self._path_width = pixels
        self.update()

    def set_grid_visible(self, visible: bool) -> None:
        self._grid_visible = visible
        self.update()

    def show_capture_point(self, point: Grid) -> None:
        """Compatibility trigger for one known press; batches filter by action."""
        margin = self._node_size / 2 + 28
        damage = self._damage((point,), margin)
        if len(self._click_ripples) == self._click_ripples.maxlen:
            damage |= self._damage((self._click_ripples[0][0],), margin)
        self._ripple = point
        self._click_ripples.append((point, self._ripple_clock.elapsed()))
        self._timer.start()
        self.update(damage)

    def _damage(self, points: Iterable[Grid], margin: float | None = None) -> QRect:
        positions = [self._point(point) for point in points]
        if not positions:
            return QRect()
        margin = self._node_size / 2 + 8 if margin is None else margin
        left = min(point.x() for point in positions) - margin
        top = min(point.y() for point in positions) - margin
        right = max(point.x() for point in positions) + margin
        bottom = max(point.y() for point in positions) + margin
        return QRectF(left, top, right - left + 1, bottom - top + 1).toAlignedRect()

    def show_capture_batch(self, batch: tuple[Event, ...]) -> None:
        """Preview actual input with three bounded path tails and press ripples.

        The complete recording belongs to the recording worker. This overlay keeps
        at most 256 observed points per button, three latest markers and 16 short
        ripples. A drag already underway starts at its first observed point; no
        missing press or release is manufactured.
        """
        if not batch:
            return
        was_live = self._live
        self._live = True
        self._dispose_hit_surface()
        damage = QRect()
        for node in batch:
            button, kind = node.action.button, node.action.type
            previous = self._live_nodes.get(button)
            damage |= self._damage(
                (previous.grid, node.grid) if previous else (node.grid,)
            )
            path = self._live_paths.get(button)
            if kind == 'click':
                if path:
                    damage |= self._damage(path)
                self._live_paths[button] = deque((node.grid,), maxlen=256)
                self._live_held.add(button)
                self.show_capture_point(node.grid)
            elif kind == 'drag':
                if button not in self._live_held:
                    if path:
                        damage |= self._damage(path)
                    self._live_paths[button] = deque(maxlen=256)
                elif path:
                    # Removing the oldest point changes the dashed path's phase;
                    # repaint that bounded tail, not just its new last segment.
                    damage |= self._damage(path if len(path) == path.maxlen
                                           else (path[-1], node.grid))
                self._live_paths[button].append(node.grid)
                self._live_held.add(button)
            elif kind == 'release':
                if button in self._live_held:
                    if path:
                        damage |= self._damage(path if len(path) == path.maxlen
                                               else (path[-1], node.grid))
                    self._live_paths[button].append(node.grid)
                self._live_held.discard(button)
            self._live_nodes[button] = node
        if was_live:
            self.update(damage)
        else:
            self.update()  # Clear the previous document preview on entry to capture.

    def _animate(self) -> None:
        damage = self._damage((point for point, _ in self._click_ripples),
                              self._node_size / 2 + 28)
        now = self._ripple_clock.elapsed()
        while self._click_ripples and now - self._click_ripples[0][1] >= 300:
            self._click_ripples.popleft()
        self._ripple = self._click_ripples[-1][0] if self._click_ripples else None
        if not self._click_ripples:
            self._timer.stop()
        self.update(damage)

    def _point(self, grid: Grid) -> QPointF:
        if sys.platform == 'win32':
            spec, scale = self._windows_geometry()
            x, y = normalized_to_pixel(grid.x, grid.y, spec)
            return QPointF((x - spec.origin_x) / scale, (y - spec.origin_y) / scale)
        return QPointF(
            grid.x * max(1, self.width() - 1), grid.y * max(1, self.height() - 1)
        )

    def _normalized(self, point: QPointF) -> Grid:
        if sys.platform == 'win32':
            spec, scale = self._windows_geometry()
            x = spec.origin_x + max(0.0, min(spec.width, point.x() * scale))
            y = spec.origin_y + max(0.0, min(spec.height, point.y() * scale))
            return Grid(*pixel_to_normalized(x, y, spec))
        return Grid(
            max(0.0, min(1.0, point.x() / max(1, self.width() - 1))),
            max(0.0, min(1.0, point.y() / max(1, self.height() - 1))),
        )

    def _windows_geometry(self) -> tuple[ScreenSpec, float]:
        scale = self.devicePixelRatioF()
        spec = self._native_screen
        if spec is None:
            spec = ScreenSpec(max(1, round(self.width() * scale)),
                              max(1, round(self.height() * scale)))
        return spec, scale

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setOpacity(1.0 if self._high_contrast else self._opacity)
        if self._grid_visible:
            ratio = self.devicePixelRatioF()
            tile_size = math.ceil(32 * ratio)
            tile_ratio = tile_size / 32  # Keep exactly32 logical pixels at custom DPI.
            if (self._grid.width() != tile_size
                    or self._grid.devicePixelRatio() != tile_ratio):
                self._grid = QPixmap(tile_size, tile_size)
                self._grid.setDevicePixelRatio(tile_ratio)
                self._grid.fill(Qt.GlobalColor.transparent)
                grid_painter = QPainter(self._grid)
                grid_painter.setPen(
                    QColor(255, 255, 255, 150 if self._high_contrast else 30)
                )
                grid_painter.drawPoint(0, 0)
                grid_painter.end()
            painter.drawTiledPixmap(event.rect(), self._grid, event.rect().topLeft())
        if self._live:
            self._paint_live(painter)
        else:
            self._paint_snapshot(painter)
        now = self._ripple_clock.elapsed()
        for point, started in self._click_ripples:
            fraction = min(1.0, (now - started) / 300)
            alpha = round(255 * (1 - fraction))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            radius = self._node_size / 2 + 25 * fraction
            if self._high_contrast:
                painter.setPen(QPen(QColor(0, 0, 0, alpha), 5))
                painter.drawEllipse(self._point(point), radius, radius)
            color = (255, 255, 255) if self._high_contrast else (255, 107, 107)
            painter.setPen(QPen(QColor(*color, alpha), 2))
            painter.drawEllipse(self._point(point), radius, radius)

    def _paint_live(self, painter: QPainter) -> None:
        for button, points in self._live_paths.items():
            if len(points) < 2:
                continue
            path = QPainterPath()
            for index, grid in enumerate(points):
                point = self._point(grid)
                path.moveTo(point) if index == 0 else path.lineTo(point)
            painter.save()
            marker = self._live_nodes[button]
            if marker.action.type == 'release':
                # A path must not fill the hollow release marker's center.
                clip = QPainterPath()
                clip.addRect(QRectF(self.rect()))
                radius = self._node_size / 2 + 3
                clip.addEllipse(self._point(marker.grid), radius, radius)
                clip.setFillRule(Qt.FillRule.OddEvenFill)
                painter.setClipPath(clip)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if self._high_contrast:
                painter.setPen(QPen(QColor('#000000'), self._path_width + 3,
                                    Qt.PenStyle.DashLine))
                painter.drawPath(path)
            painter.setPen(QPen(QColor('#FFFFFF' if self._high_contrast else LEAF),
                                self._path_width, Qt.PenStyle.DashLine))
            painter.drawPath(path)
            painter.restore()
        for node in self._live_nodes.values():
            color = MUTED if node.action.type == 'move' else (
                LEAF if node.action.type == 'drag' else STRAWBERRY
            )
            draw_event_node(
                painter, self._point(node.grid), node.action.type, QColor(color),
                high_contrast=self._high_contrast, node_size=self._node_size,
            )

    def _paint_snapshot(self, painter: QPainter) -> None:
        previous: dict[str, Event] = {}
        for node in self._visible:
            grid = self._drag_point if node.id == self._drag_id else node.grid
            point = self._point(grid or node.grid)
            before = previous.get(node.action.button)
            if before is not None and (
                (node.action.type == 'drag' and before.action.type in ('click', 'drag'))
                or (node.action.type == 'release' and before.action.type == 'drag')
            ):
                if self._high_contrast:
                    painter.setPen(
                        QPen(QColor('#000000'), self._path_width + 3,
                             Qt.PenStyle.DashLine)
                    )
                    draw_event_path(painter, self._point(before.grid), point,
                                    node_size=self._node_size)
                path_color = '#FFFFFF' if self._high_contrast else LEAF
                painter.setPen(
                    QPen(QColor(path_color), self._path_width, Qt.PenStyle.DashLine)
                )
                draw_event_path(painter, self._point(before.grid), point,
                                node_size=self._node_size)
            selected = node.id in self._selection
            color = QColor(LEAF if selected else STRAWBERRY)
            draw_event_node(
                painter, point, node.action.type, color,
                selected=selected, high_contrast=self._high_contrast,
                node_size=self._node_size,
            )
            previous[node.action.button] = node

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if (
            self._live or not self._editing
            or event.button() != Qt.MouseButton.LeftButton
        ):
            return
        focus_target = self._hit_surface or self
        focus_target.setFocus(Qt.FocusReason.MouseFocusReason)
        for node in reversed(self._visible):
            delta = self._point(node.grid) - event.position()
            radius = max(12, self._node_size / 2 + 6)
            if delta.x() ** 2 + delta.y() ** 2 <= radius ** 2:
                self._drag_id = node.id
                self._drag_point = node.grid
                self._drag_origin = event.position()
                self.selectionChanged.emit(frozenset({node.id}))
                break

    def _drag_grid(self, position: QPointF) -> Grid:
        assert self._drag_id is not None
        original = self._by_id[self._drag_id].grid
        delta = position - self._drag_origin
        if delta.isNull():
            return original
        return self._normalized(self._point(original) + delta)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_id is not None:
            self._drag_point = self._drag_grid(event.position())
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._drag_id is not None and event.button() == Qt.MouseButton.LeftButton:
            point = self._drag_grid(event.position())
            if point != self._by_id[self._drag_id].grid:
                self.nodeMoved.emit(self._drag_id, point)
            self._drag_id = None
            self._drag_point = None
            self.update()

    def hideEvent(self, event: QHideEvent) -> None:
        self._dispose_hit_surface()
        self._timer.stop()
        self._ripple = None
        self._click_ripples.clear()
        super().hideEvent(event)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._sync_hit_surface()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._sync_hit_surface()

    def moveEvent(self, event: QMoveEvent) -> None:
        super().moveEvent(event)
        self._sync_hit_surface()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self._editing and not self._live:
            if event.key() == Qt.Key.Key_Escape:
                if self._drag_id is not None:
                    self._drag_id = None
                    self._drag_point = None
                    self.update()
                else:
                    self.editingExitRequested.emit()
                event.accept()
                return
            actions = ((QKeySequence.StandardKey.Undo, 'undo'),
                       (QKeySequence.StandardKey.Redo, 'redo'),
                       (QKeySequence.StandardKey.Delete, 'delete'))
            action = next((name for key, name in actions if event.matches(key)), None)
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                action = 'properties'
            if action is not None:
                self.editingShortcutRequested.emit(action)
                event.accept()
                return
        super().keyPressEvent(event)
