"""Complete-source lookup and revision authority for native presentation commands."""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Iterable

from maus.domain.session import Event, MausDataMap
from maus.ui.event_index import EventLookup, EventTimes
from maus.ui.windows import abi
from maus.ui.windows.packets import uint

_TRACK = {'left': 0, 'right': 1, 'middle': 2}


class DocumentView:
    """Share packed event storage; presentation revisions never replace source IDs."""

    def __init__(self, session: MausDataMap, document: int) -> None:
        self.document = uint(document)
        if not document:
            raise ValueError('Document token must be nonzero')
        self._document_session = session
        self.session = session
        self.preview = False
        self.edit_revision = 1
        self.view_revision = 1
        self.lookup = EventLookup(session.events)
        self.times = EventTimes(session.events)
        self._gesture: tuple[int, tuple[int, int, int], frozenset[str]] | None = None

    @property
    def identity(self) -> tuple[int, int, int]:
        return self.document, self.view_revision, self.edit_revision

    def _show(self, session: MausDataMap, *, preview: bool = False) -> None:
        self.session = session
        self.preview = preview
        self.view_revision = uint(self.view_revision + 1)
        self.lookup = EventLookup(session.events)
        self.times = EventTimes(session.events)
        self._gesture = None

    def set_document(self, session: MausDataMap, document: int) -> None:
        uint(document)
        if not document:
            raise ValueError('Document token must be nonzero')
        changed = document != self.document or session is not self._document_session
        if changed:
            self.edit_revision = uint(self.edit_revision + 1)
        if changed or self.preview:
            self.document, self._document_session = document, session
            self._show(session)

    def show_preview(self, session: MausDataMap) -> None:
        self._show(session, preview=True)

    def restore(self) -> None:
        self._show(self._document_session)

    def require(
        self, document: int, revision: int, edit: int, *, editable: bool = True
    ) -> None:
        if (document, revision, edit) != self.identity:
            raise ValueError('Native command belongs to a stale document or view')
        if editable and self.preview:
            raise ValueError('Playback preview is read-only')

    def event(self, index: int) -> Event:
        uint(index)
        if index >= len(self.session.events):
            raise ValueError('Native event index is outside the document')
        return self.session.events[index]

    def begin_gesture(self, gesture: int, selection: Iterable[str]) -> None:
        uint(gesture)
        if not gesture or self.preview:
            raise ValueError('An editable gesture needs a nonzero ID')
        chosen = frozenset(selection)
        if any(identifier not in self.lookup for identifier in chosen):
            raise ValueError('Native gesture selected an unknown event')
        if self._gesture is not None:
            if self._gesture == (gesture, self.identity, chosen):
                return
            raise ValueError('Finish or cancel the active native gesture first')
        self._gesture = gesture, self.identity, chosen

    def cancel_gesture(self) -> None:
        self._gesture = None

    def take_gesture(self, gesture: int) -> frozenset[str]:
        current = self._gesture
        if current is None or current[:2] != (gesture, self.identity):
            raise ValueError('Native gesture is missing or stale')
        self._gesture = None
        return current[2]

    @staticmethod
    def _geometry(request: abi.MausPickRequestV1) -> tuple[int, int]:
        rect = request.client_content_rect
        width, height = rect.right - rect.left, rect.bottom - rect.top
        if (
            width <= 0
            or height <= 0
            or any(
                not math.isfinite(value)
                for value in (
                    request.client_x,
                    request.client_y,
                    request.tolerance_px,
                )
            )
            or not 0 <= request.tolerance_px <= 4096
        ):
            raise ValueError('Native pick geometry is invalid')
        if (
            request.surface == abi.MAUS_SURFACE_TIMELINE
            and not request.viewport.span_ms
        ):
            raise ValueError('Native timeline span must be positive')
        if request.surface not in (abi.MAUS_SURFACE_TIMELINE, abi.MAUS_SURFACE_OVERLAY):
            raise ValueError('Native pick surface is unknown')
        return width, height

    def seek_time(self, request: abi.MausPickRequestV1) -> int:
        width, _ = self._geometry(request)
        # Round a relative delta before adding the integer origin. Adding the
        # origin to a float first loses individual milliseconds in long timelines.
        delta = round(
            (request.client_x - request.client_content_rect.left)
            * request.viewport.span_ms
            / width
        )
        return min(
            self.session.header.duration, max(0, request.viewport.start_ms + delta)
        )

    def pick(
        self,
        request: abi.MausPickRequestV1,
        *,
        position: int,
        selection: Iterable[str] = (),
    ) -> int | None:
        width, height = self._geometry(request)
        rect = request.client_content_rect
        radius = request.tolerance_px
        timeline = request.surface == abi.MAUS_SURFACE_TIMELINE
        if timeline:
            delta = round(
                (request.client_x - rect.left) * request.viewport.span_ms / width
            )
            center = request.viewport.start_ms + delta
            tolerance = math.ceil(radius * request.viewport.span_ms / width) + 1
            start, end = (
                bisect_left(self.times, center - tolerance),
                bisect_right(self.times, center + tolerance),
            )
        else:
            start, end = self.overlay_range(position)

        def inside(index: int) -> bool:
            event = self.session.events[index]
            if timeline:
                x = rect.left + (
                    (event.time - request.viewport.start_ms)
                    * width
                    / request.viewport.span_ms
                )
                y = rect.top + (_TRACK[event.action.button] + 0.5) * height / 3
            else:
                # Match normalized_to_pixel and the native raster exactly,
                # including ties-to-even and inclusive mathematical endpoints.
                x = rect.left + min(width - 1, round(event.grid.x * width))
                y = rect.top + min(height - 1, round(event.grid.y * height))
            return (x - request.client_x) ** 2 + (
                y - request.client_y
            ) ** 2 <= radius**2

        # Reverse full index range: no first-N sample, event slicing, ID expansion,
        # or dense-event copy. The last qualifying painted event owns the hit.
        result = next((i for i in range(end - 1, start - 1, -1) if inside(i)), None)
        if not timeline:
            for identifier in selection:
                index = self.lookup.index(identifier)
                if (result is None or index > result) and inside(index):
                    result = index
        return result

    def overlay_range(self, position: int) -> tuple[int, int]:
        uint(position)
        # The predecessor retains the last observed position when the nearby
        # time interval has no input. Presenter and picking share this interval.
        return (
            max(0, bisect_left(self.times, position - 1000) - 1),
            bisect_right(self.times, position + 1000),
        )

    def band(self, start: int, end: int, button_mask: int) -> frozenset[str]:
        uint(start)
        uint(end)
        if end < start or type(button_mask) is not int or not 0 <= button_mask <= 7:
            raise ValueError('Native selection band is invalid')
        return frozenset(
            self.session.events[i].id
            for i in range(
                bisect_left(self.times, start), bisect_right(self.times, end)
            )
            if button_mask & (1 << _TRACK[self.session.events[i].action.button])
        )

    def navigate(
        self, selection: Iterable[str], direction: int, *, leave_at_boundary: bool
    ) -> int | None:
        if type(direction) is not int or direction not in (-1, 1):
            raise ValueError('Native navigation direction must be -1 or +1')
        if not self.session.events:
            return None
        chosen = [self.lookup.index(identifier) for identifier in selection]
        index = (
            (max(chosen) + 1 if direction > 0 else min(chosen) - 1)
            if chosen
            else (0 if direction > 0 else len(self.session.events) - 1)
        )
        if leave_at_boundary and not 0 <= index < len(self.session.events):
            return None
        return max(0, min(len(self.session.events) - 1, index))
