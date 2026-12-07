"""Virtualized 60-pixel mouse-button tracks with atomic editing gestures."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Sequence
from itertools import islice

from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QPixmap,
    QWheelEvent,
)
from PySide6.QtWidgets import QApplication, QWidget

from maus.domain.packed import PackedEventBuilder
from maus.domain.session import Event, MausDataMap
from maus.ui.event_index import EventLookup, EventTimes
from maus.ui.theme import (
    BACKGROUND,
    LEAF,
    MUTED,
    STRAWBERRY,
    TEXT,
    draw_event_node,
    draw_event_path,
)

ZOOM_WINDOWS = (1000, 5000, 10000, 30000, 60000, 300000)
_TRACKS = ('left', 'right', 'middle')
_GUTTER = 72
_RULER = 36
_TRACK_HEIGHT = 60


class TimelineView(QWidget):
    selectionChanged = Signal(object)
    # Python integer payloads preserve .maus times beyond Qt's 32-bit int signals.
    shiftRequested = Signal(object, object)
    seekRequested = Signal(object)
    viewChanged = Signal(object, object)
    propertiesRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(360, 260)
        self.setAccessibleName('BerryTimeline mouse event editor')
        self.setToolTip(
            'Tab and arrows navigate events. Ctrl+arrows: 1 ms; Shift+arrows: '
            '100 ms. Enter: properties; Escape: cancel gesture.'
        )
        self.setAccessibleDescription(self.toolTip())
        self._session: MausDataMap | None = None
        self._events: Sequence[Event] = ()
        self._times = EventTimes(self._events)
        self._duration = 0
        self._by_id = EventLookup(self._events)
        self._selection: frozenset[str] = frozenset()
        self._position = 0
        self._offset = 0
        self._window = 5000
        self.snap_ms = 10
        self._press: QPointF | None = None
        self._marquee: QRectF | None = None
        self._anchor: str | None = None
        self._drag_delta = 0
        self._minimum_time = 0
        self._high_contrast = False
        self._node_size = 12.0
        self._path_width = 1.0
        self._canvas = QPixmap()
        self._canvas_key: tuple | None = None
        self._canvas_previous: dict[str, Event] = {}
        self._canvas_has_events = False
        self._font_revision = 0

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.FontChange:
            self._font_revision = getattr(self, '_font_revision', 0) + 1
            self._canvas_key = None
        super().changeEvent(event)

    def set_high_contrast(self, enabled: bool) -> None:
        self._high_contrast = enabled
        self.update()

    def set_node_size(self, pixels: float) -> None:
        if not 8 <= pixels <= 20:
            raise ValueError('Node size must be within 8..20 logical pixels')
        self._node_size = pixels
        self.update()

    def set_path_width(self, pixels: float) -> None:
        if not 1 <= pixels <= 4:
            raise ValueError('Path width must be within 1..4 logical pixels')
        self._path_width = pixels
        self.update()

    def set_session(self, session: MausDataMap) -> None:
        self._canvas_key = None
        self._session = session
        self._events = session.events
        self._times = EventTimes(self._events)
        self._duration = session.header.duration
        self._offset = min(self._offset, max(0, self._duration - self._window))
        self._position = min(self._position, self._duration)
        self._by_id = EventLookup(self._events)
        self._selection = frozenset(
            key for key in self._selection if key in self._by_id
        )
        self.viewChanged.emit(self._offset, self._window)
        self.update()

    def append_events(self, batch: tuple[Event, ...], duration_ms: int) -> None:
        """Append monotonic captured batches without rebuilding the full session."""
        old_view = (self._offset, max(self._offset, self._duration - self._window))
        previous = self._times[-1] if self._times else 0
        seen: set[str] = set()
        for node in batch:
            if node.id in self._by_id or node.id in seen or node.time < previous:
                raise ValueError(
                    'Capture batches must have unique IDs and ordered time'
                )
            seen.add(node.id)
            previous = node.time
        if not isinstance(self._events, PackedEventBuilder):
            self._events = PackedEventBuilder(self._events)
            self._times = EventTimes(self._events)
            self._by_id = EventLookup(self._events)
        # Live recording is a bounded preview. The recording worker retains every
        # event in the complete session and journal; stopping restores that full
        # immutable sequence to the timeline without copies.
        if len(self._events) > 50000:
            self._canvas_key = None
            previous_events = self._events
            self._events = PackedEventBuilder(
                previous_events[index]
                for index in range(len(previous_events) - 25000, len(previous_events))
            )
            self._times = EventTimes(self._events)
            self._by_id = EventLookup(self._events)
        for node in batch:
            self._events.append(node)
        self._duration = max(self._duration, duration_ms, previous)
        if self._duration > self._offset + self._window:
            self._offset = self._duration // self._window * self._window
        dirty = self._append_canvas(batch)
        new_view = (self._offset, max(self._offset, self._duration - self._window))
        if old_view != new_view:
            self.viewChanged.emit(self._offset, self._window)
        if dirty is None:
            self.update()
        else:
            self.update(dirty)

    @property
    def duration_ms(self) -> int:
        return self._duration

    def set_selection(self, identifiers: Iterable[str]) -> None:
        self._selection = frozenset(key for key in identifiers if key in self._by_id)
        self._describe_selection()
        self.update()

    def _describe_selection(self) -> None:
        if len(self._selection) == 1:
            identifier = next(iter(self._selection))
            node = self._by_id[identifier]
            self.setAccessibleName(
                f'BerryTimeline: {node.action.button} {node.action.type}, '
                f'{node.time} milliseconds, event {self._by_id.index(identifier) + 1} '
                f'of {len(self._events)}'
            )
        else:
            self.setAccessibleName(
                f'BerryTimeline mouse event editor: {len(self._selection)} selected'
            )

    def set_position(self, milliseconds: int) -> None:
        previous_x = self._x(self._position)
        self._position = max(0, milliseconds)
        current_x = self._x(self._position)
        for x in (previous_x, current_x):
            if _GUTTER - 3 <= x <= self.width() - 13:
                self.update(QRect(round(x) - 3, 28, 7, _RULER + 184))

    def set_zoom(self, window_ms: int) -> None:
        if window_ms <= 0:
            raise ValueError('Timeline window must be positive')
        self._window = window_ms
        self.viewChanged.emit(self._offset, self._window)
        self.update()

    def set_offset(self, milliseconds: int) -> None:
        self._offset = max(0, milliseconds)
        self.viewChanged.emit(self._offset, self._window)
        self.update()

    def _x(self, milliseconds: int) -> float:
        return _GUTTER + (milliseconds - self._offset) * self._span() / self._window

    def _span(self) -> int:
        return max(1, self.width() - _GUTTER - 16)

    def _time(self, x: float) -> int:
        return max(0, round(self._offset + (x - _GUTTER) / self._span() * self._window))

    def event_point(self, identifier: str) -> QPointF:
        event = self._by_id[identifier]
        return self._node_point(event, preview=True)

    def _node_point(self, event: Event, *, preview: bool = False) -> QPointF:
        delta = self._drag_delta if preview and event.id in self._selection else 0
        return QPointF(
            self._x(event.time + delta),
            _RULER + (_TRACKS.index(event.action.button) + 0.5) * _TRACK_HEIGHT,
        )

    def _visible(self) -> tuple[int, int]:
        padding = round((self._node_size / 2 + 7) * self._window / self._span())
        return (
            bisect_left(self._times, self._offset - padding),
            bisect_right(self._times, self._offset + self._window + padding),
        )

    def _hit(self, position: QPointF) -> str | None:
        radius = max(10, self._node_size / 2 + 4)
        tolerance = max(1, round(radius * self._window / self._span()))
        time = self._time(position.x())
        start, end = (
            bisect_left(self._times, time - tolerance),
            bisect_right(self._times, time + tolerance),
        )
        candidates = self._events[start : min(end, start + 256)]
        for event in reversed(candidates):
            distance = self.event_point(event.id) - position
            if distance.x() ** 2 + distance.y() ** 2 <= radius ** 2:
                return event.id
        return None

    def _paint_background(self, painter: QPainter) -> None:
        background = '#000000' if self._high_contrast else BACKGROUND
        label = '#FFFFFF' if self._high_contrast else MUTED
        grid_alpha = 110 if self._high_contrast else 18
        painter.fillRect(self.rect(), QColor(background))
        painter.setPen(QColor(label))
        for index, name in enumerate(_TRACKS):
            y = _RULER + index * _TRACK_HEIGHT
            painter.drawText(
                QRectF(8, y, _GUTTER - 12, _TRACK_HEIGHT),
                Qt.AlignmentFlag.AlignVCenter,
                name.capitalize(),
            )
            painter.setPen(QColor(255, 255, 255, grid_alpha))
            painter.drawLine(
                _GUTTER, y + _TRACK_HEIGHT, self.width() - 16, y + _TRACK_HEIGHT
            )
            painter.setPen(QColor(label))
        for index in range(11):
            x = _GUTTER + index * self._span() / 10
            timestamp = self._offset + index * self._window / 10
            painter.setPen(QColor(255, 255, 255, grid_alpha))
            painter.drawLine(QPointF(x, _RULER), QPointF(x, _RULER + 3 * _TRACK_HEIGHT))
            painter.setPen(QColor(label))
            painter.drawText(
                QRectF(x - 30, 4, 60, 24),
                Qt.AlignmentFlag.AlignCenter,
                f'{timestamp / 1000:g}s',
            )
    def _paint_nodes(
        self, painter: QPainter, nodes: Iterable[Event], previous: dict[str, Event],
        *, preview: bool = False,
    ) -> None:
        painter.save()
        margin = self._node_size / 2 + 7
        painter.setClipRect(
            QRectF(_GUTTER - margin, _RULER, self._span() + margin * 2, 180)
        )
        for node in nodes:
            before = previous.get(node.action.button)
            if before is not None and (
                node.action.type == 'drag' or before.action.type == 'drag'
            ):
                path_color = '#FFFFFF' if self._high_contrast else LEAF
                painter.setPen(
                    QPen(QColor(path_color), self._path_width, Qt.PenStyle.DashLine)
                )
                draw_event_path(
                    painter, self._node_point(before, preview=preview),
                    self._node_point(node, preview=preview),
                    node_size=self._node_size,
                )
            self._draw_node(painter, node, selected=False, preview=preview)
            previous[node.action.button] = node
        painter.restore()

    def _visible_nodes(self) -> Sequence[Event]:
        start, end = self._visible()
        stride = max(1, (end - start + 2999) // 3000)
        return self._events[start:end:stride]

    def _cache_key(self) -> tuple:
        return (
            self.width(), self.height(), self.devicePixelRatioF(), self._offset,
            self._window, self._high_contrast, self._font_revision,
            self._node_size, self._path_width,
        )

    def _ensure_canvas(self) -> None:
        key = self._cache_key()
        if self._canvas_key == key:
            return
        # Drop the old backing store before allocation: retain at most one image.
        self._canvas = QPixmap()
        ratio = self.devicePixelRatioF()
        self._canvas = QPixmap(
            round(self.width() * ratio), round(self.height() * ratio)
        )
        self._canvas.setDevicePixelRatio(ratio)
        painter = QPainter(self._canvas)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setFont(self.font())
        self._paint_background(painter)
        self._canvas_previous = {}
        self._paint_nodes(painter, self._visible_nodes(), self._canvas_previous)
        painter.end()
        self._canvas_key = key
        self._canvas_has_events = bool(self._events)

    def _append_canvas(self, batch: tuple[Event, ...]) -> QRect | None:
        if self._canvas_key != self._cache_key() or not self._canvas_has_events:
            self._canvas_key = None
            return None
        if not batch:
            return QRect()
        margin = self._node_size / 2 + 7
        padding = round(margin * self._window / self._span())
        visible = tuple(
            node for node in batch
            if self._offset - padding <= node.time
            <= self._offset + self._window + padding
        )
        if not visible:
            return QRect()
        left = min(
            [self._x(node.time) for node in visible]
            + [self._x(node.time) for node in self._canvas_previous.values()]
        )
        right = max(self._x(node.time) for node in visible)
        painter = QPainter(self._canvas)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._paint_nodes(painter, visible, self._canvas_previous)
        painter.end()
        return QRectF(
            left - margin, _RULER, right - left + margin * 2, 180
        ).toAlignedRect()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._drag_delta:
            self._paint_background(painter)
            self._paint_nodes(painter, self._visible_nodes(), {}, preview=True)
        else:
            self._ensure_canvas()
            painter.drawPixmap(0, 0, self._canvas)
        label = '#FFFFFF' if self._high_contrast else MUTED
        if self._selection:
            painter.save()
            margin = self._node_size / 2 + 7
            painter.setClipRect(
                QRectF(_GUTTER - margin, _RULER, self._span() + margin * 2, 180)
            )
            for identifier in islice(self._selection, 3000):
                if identifier in self._by_id:
                    self._draw_node(painter, self._by_id[identifier], selected=True,
                                    preview=True)
            painter.restore()
        if not self._events:
            painter.setPen(QColor(TEXT))
            painter.drawText(
                QRectF(_GUTTER, _RULER + 50, self._span(), 80),
                Qt.AlignmentFlag.AlignCenter,
                'Record a mouse gesture to begin.\nOr open a .maus session.',
            )
        x = self._x(self._position)
        dirty = event.rect()
        if (
            _GUTTER <= x <= self.width() - 16
            and dirty.left() - 2 <= x <= dirty.right() + 2
        ):
            painter.setPen(QPen(QColor(LEAF), 1.5))
            painter.drawLine(QPointF(x, 30), QPointF(x, _RULER + 180))
        if self._marquee is not None:
            painter.setPen(QPen(QColor(LEAF), 1, Qt.PenStyle.DashLine))
            painter.setBrush(QColor(78, 205, 196, 25))
            painter.drawRect(self._marquee)
        if self.hasFocus() and (
            dirty.left() <= 3 or dirty.top() <= 3
            or dirty.right() >= self.width() - 4
            or dirty.bottom() >= self.height() - 4
        ):
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(label), 2, Qt.PenStyle.DotLine))
            painter.drawRect(self.rect().adjusted(2, 2, -3, -3))
        if dirty.bottom() >= self.height() - 31:
            painter.setPen(QColor(label))
            painter.drawText(
                QRectF(_GUTTER, self.height() - 31, self._span(), 22),
                Qt.AlignmentFlag.AlignRight,
                f'{len(self._selection)} selected   {self._window / 1000:g}s window',
            )

    def _draw_node(
        self, painter: QPainter, node: Event, *, selected: bool = False,
        preview: bool = False,
    ) -> None:
        point = self._node_point(node, preview=preview)
        color = QColor(LEAF if node.action.type == 'drag' else STRAWBERRY)
        if node.action.type == 'move':
            color = QColor(MUTED)
        draw_event_node(
            painter, point, node.action.type, color,
            selected=selected,
            high_contrast=self._high_contrast,
            node_size=self._node_size,
        )

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self.setFocus()
        self._press = event.position()
        self._drag_delta = 0
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self._marquee = QRectF(self._press, self._press)
            return
        self._anchor = self._hit(event.position())
        if self._anchor is None:
            self.seekRequested.emit(self._time(event.position().x()))
            return
        toggle = event.modifiers() & (
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier
        )
        if toggle:
            self._selection ^= {self._anchor}
            if self._anchor not in self._selection:
                self._anchor = None
        elif self._anchor not in self._selection:
            self._selection = frozenset({self._anchor})
        self._minimum_time = min(
            (self._by_id[key].time for key in self._selection), default=0
        )
        self._describe_selection()
        self.selectionChanged.emit(self._selection)
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._press is None:
            return
        if self._marquee is not None:
            self._marquee = QRectF(self._press, event.position()).normalized()
        elif self._anchor is not None and self._selection:
            if (
                event.position() - self._press
            ).manhattanLength() < QApplication.startDragDistance():
                self._drag_delta = 0
                self.update()
                return
            delta = round(
                (event.position().x() - self._press.x()) * self._window / self._span()
            )
            if self.snap_ms:
                original = self._by_id[self._anchor].time
                delta = (
                    (original + delta + self.snap_ms // 2) // self.snap_ms
                ) * self.snap_ms - original
            self._drag_delta = max(-self._minimum_time, delta)
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self._press is None:
            return
        self.mouseMoveEvent(event)
        if self._marquee is not None:
            start, end = self._visible()
            self._selection |= {
                node.id
                for node in self._events[start:end]
                if self._marquee.contains(self.event_point(node.id))
            }
            self._describe_selection()
            self.selectionChanged.emit(self._selection)
        elif self._anchor is not None and self._drag_delta:
            self.shiftRequested.emit(self._selection, self._drag_delta)
        self._press = self._marquee = self._anchor = None
        self._drag_delta = 0
        self.update()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right) and self._events:
            forward = event.key() == Qt.Key.Key_Right
            modifiers = event.modifiers()
            fine = modifiers & Qt.KeyboardModifier.ControlModifier
            coarse = modifiers & Qt.KeyboardModifier.ShiftModifier
            if fine or coarse:
                if self._selection:
                    step = 1 if fine else 100
                    minimum = min(self._by_id[key].time for key in self._selection)
                    delta = step if forward else max(-minimum, -step)
                    if delta:
                        self.shiftRequested.emit(self._selection, delta)
            else:
                self._navigate(forward, leave_at_boundary=False)
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if len(self._selection) == 1:
                self.propertiesRequested.emit()
        elif event.key() == Qt.Key.Key_Escape:
            self._press = self._marquee = self._anchor = None
            self._drag_delta = 0
            self.update()
        elif event.key() in (Qt.Key.Key_Plus, Qt.Key.Key_Equal, Qt.Key.Key_Minus):
            index = min(
                range(len(ZOOM_WINDOWS)),
                key=lambda i: abs(ZOOM_WINDOWS[i] - self._window),
            )
            index += 1 if event.key() == Qt.Key.Key_Minus else -1
            self.set_zoom(ZOOM_WINDOWS[max(0, min(len(ZOOM_WINDOWS) - 1, index))])
        else:
            super().keyPressEvent(event)

    def focusNextPrevChild(self, next: bool) -> bool:
        if self.hasFocus() and self._navigate(next, leave_at_boundary=True):
            return True
        return super().focusNextPrevChild(next)

    def _navigate(self, forward: bool, *, leave_at_boundary: bool) -> bool:
        if not self._events:
            return False
        selected = [self._by_id.index(key) for key in self._selection]
        index = (
            (max(selected) + 1 if forward else min(selected) - 1)
            if selected
            else (0 if forward else len(self._events) - 1)
        )
        if leave_at_boundary and not 0 <= index < len(self._events):
            return False
        node = self._events[max(0, min(len(self._events) - 1, index))]
        self._selection = frozenset({node.id})
        self._describe_selection()
        if not self._offset <= node.time <= self._offset + self._window:
            self.set_offset(max(0, node.time - self._window // 2))
        self.selectionChanged.emit(self._selection)
        self.seekRequested.emit(node.time)
        self.update()
        return True

    def wheelEvent(self, event: QWheelEvent) -> None:
        self.set_offset(
            self._offset - round(event.angleDelta().y() / 120 * self._window / 10)
        )
        event.accept()
