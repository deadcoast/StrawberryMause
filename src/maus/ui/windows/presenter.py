"""QtCore owner of native presentation, complete-source queries and UI commands."""

from __future__ import annotations

import ctypes as c
import math
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Sequence
from itertools import islice
from pathlib import Path
from typing import cast

from PySide6.QtCore import QCoreApplication, QObject, QTimer, SignalInstance

from maus.application.capture_view import LiveCapture, LiveCapturePrefix
from maus.application.controller import DesktopController, empty_session
from maus.application.playback import PlaybackOptions
from maus.domain.session import MAX_INTEGER, Action, Event, Grid, MausDataMap
from maus.ui.windows import abi
from maus.ui.windows.bridge import NativeBridge, NativeUpdateError
from maus.ui.windows.dialogs import DialogService, Field, Values
from maus.ui.windows.packets import Payload, Reader, Value, visible_event
from maus.ui.windows.view import DocumentView
from maus.ui.windows.workflows import NativeWorkflows

_TRANSPORT = {
    'idle': abi.MAUS_IDLE,
    'recording': abi.MAUS_RECORDING,
    'recording_pause_pending': abi.MAUS_RECORD_PAUSE_PENDING,
    'recording_paused': abi.MAUS_RECORD_PAUSED,
    'recording_resume_pending': abi.MAUS_RECORD_RESUME_PENDING,
    'playing': abi.MAUS_PLAYING,
    'paused': abi.MAUS_PLAY_PAUSED,
    'stopping': abi.MAUS_STOPPING,
    'exporting': abi.MAUS_EXPORTING,
}
_ACTIONS = {1: 'click', 2: 'drag', 3: 'release', 4: 'move'}
_BUTTONS = {1: 'left', 2: 'right', 3: 'middle'}
_MODIFIERS = ('shift', 'ctrl', 'alt', 'cmd')


class NativePresenter(QObject):
    """Keep document authority in Python and bounded drawing state in Win32.

    Construction stays hidden. Only show() enables native window visibility.
    Workers are stopped and joined before explicit native resource teardown.
    """

    def __init__(
        self,
        controller: DesktopController,
        *,
        bridge_factory: Callable[..., NativeBridge] = NativeBridge,
        quit_on_close: bool = True,
    ) -> None:
        super().__init__()
        self.controller = controller
        self.view = DocumentView(
            controller.editor.session, controller.document_generation
        )
        self.speed = 1.0
        self.loop = False
        self.playback_range: tuple[int, int] | None = None
        self.overlay_visible = False
        self.overlay_editing = False
        self.grid_visible = False
        self.high_contrast = False
        self.opacity = 0.75
        self.node_size = 12.0
        self.path_width = 1.0
        self.position = controller.position
        self.status = 'Open a session or record native mouse input'
        self.error = ''
        self.viewport = abi.MausViewportV1(0, 10000, 10, 1, 0)
        self._batch_identity = self.view.identity
        self._sequences: dict[int, int] = {}
        self._shown = False
        self._quit_on_close = quit_on_close
        self._pending_close = False
        self._closing = False
        self._presentation_failed = False
        self._emergency_session: MausDataMap | None = None
        self.recovery_path: Path | None = None
        self._capture_count = 0
        self._capture_active = False
        self._capture_source: LiveCapture | None = None
        self._capture_prefix: LiveCapturePrefix | None = None
        self._last_state = controller.state
        self._readout = QTimer(self)
        self._readout.setInterval(100)
        self._readout.timeout.connect(self._guard(self._capture_readout))
        self.bridge = bridge_factory(self.handle, self._native_failure)
        self._connections: list[tuple[SignalInstance, Callable[..., None]]] = []
        try:
            self.dialogs = DialogService(
                self.bridge, lambda: self.view.identity, self.show_error
            )
            self.workflows = NativeWorkflows(
                controller, self.dialogs, notify=self.notify, refresh=self.refresh
            )
            for signal, handler in (
                (controller.sessionChanged, self._session),
                (controller.selectionChanged, self._selection),
                (controller.stateChanged, self._state),
                (controller.positionChanged, self._position),
                (controller.playbackSessionChanged, self._preview),
                (controller.captureBatch, self._capture),
                (controller.captureStarted, self._capture_started),
                (controller.errorOccurred, self.show_error),
            ):
                callback = self._guard(handler)
                signal.connect(callback)
                self._connections.append((signal, callback))
            self.refresh()
            self._displays()
        except BaseException:
            self._disconnect_controller()
            self.bridge.close()
            raise

    def _disconnect_controller(self) -> None:
        for signal, callback in self._connections:
            signal.disconnect(callback)
        self._connections.clear()

    @property
    def closed(self) -> bool:
        return self.bridge.closed

    def _apply(self, kind: int, payload: bytes, *, request: int = 0) -> None:
        if self._presentation_failed:
            return
        try:
            self.bridge.apply(
                kind,
                payload,
                document=self.view.document,
                revision=self.view.view_revision,
                request=request,
            )
        except Exception as error:
            if (
                kind == abi.MAUS_UPDATE_PICK_RESULT
                and isinstance(error, NativeUpdateError)
                and error.result == abi.MAUS_E_STALE
            ):
                # Cancellation or new geometry may expire a queued pick before
                # its reply arrives. Keep newer gestures and presentation alive.
                return
            self._native_failure(str(error))
            raise

    def _guard(self, handler: Callable[..., None]) -> Callable[..., None]:
        def deliver(*args: object) -> None:
            if self.closed:
                return
            try:
                handler(*args)
            except Exception as error:
                self._native_failure(str(error))

        return deliver

    def _flags(self) -> int:
        editor = self.controller.editor
        return sum(
            flag
            for condition, flag in (
                (editor.dirty, abi.MAUS_DIRTY),
                (editor.can_undo, abi.MAUS_CAN_UNDO),
                (editor.can_redo, abi.MAUS_CAN_REDO),
                (self.playback_range is not None, abi.MAUS_RANGE_SET),
                (self.loop, abi.MAUS_LOOP),
                (self.overlay_visible and self._shown, abi.MAUS_OVERLAY_VISIBLE),
                (
                    self.overlay_editing and not self.controller.busy,
                    abi.MAUS_OVERLAY_EDITING,
                ),
                (self.grid_visible, abi.MAUS_GRID_VISIBLE),
                (self.high_contrast, abi.MAUS_HIGH_CONTRAST),
                (self.view.preview, abi.MAUS_PREVIEW_ONLY),
            )
            if condition
        )

    def _state_packet(self) -> None:
        if self.closed:
            return
        editor = self.controller.editor
        duration = (
            self.position if self._capture_active else self.view.session.header.duration
        )
        count = (
            self._capture_count
            if self._capture_active
            else len(self.view.session.events)
        )
        fixed = abi.MausStateV1()
        fixed.edit_revision = self.view.edit_revision
        fixed.duration_ms, fixed.event_count = duration, count
        fixed.selection_count = 0 if self.view.preview else len(editor.selection)
        fixed.position_ms = min(self.position, duration)
        fixed.range_start_ms, fixed.range_end_ms = self.playback_range or (0, 0)
        fixed.transport = _TRANSPORT[self.controller.state]
        fixed.flags = self._flags()
        fixed.speed, fixed.overlay_opacity = self.speed, self.opacity
        fixed.node_size_dip, fixed.path_width_dip = self.node_size, self.path_width
        payload = Payload(fixed)
        name = self.controller.path.name if self.controller.path else 'Untitled'
        fixed.title = payload.text(
            f'{name}{" *" if editor.dirty else ""} · StrawberryMaus'
        )
        # Native labels have a bounded presentation budget. Full error text is
        # retained in Python; domain strings travel through dialog blob tokens.
        fixed.status = payload.text(
            (self.error or self.status).replace('\0', '\\0')[:8192]
        )
        self._apply(abi.MAUS_UPDATE_STATE, payload.finish())

    def show(self) -> None:
        self._shown = True
        fixed = abi.MausArrayV1()
        payload = Payload(fixed)
        title = abi.MausControlV1(
            abi.MAUS_CONTROL_TITLE, abi.MAUS_CONTROL_ENABLED | abi.MAUS_CONTROL_VISIBLE
        )
        title.label = payload.text('StrawberryMaus')
        array = payload.array([title], abi.MausControlV1)
        c.memmove(c.addressof(fixed), c.addressof(array), c.sizeof(fixed))
        self._apply(abi.MAUS_UPDATE_CONTROLS, payload.finish())
        self._state_packet()
        self._overlay()

    def _displays(self) -> None:
        fixed = abi.MausArrayV1()
        payload = Payload(fixed)
        records = []
        for index, display in enumerate(self.controller.displays):
            screen = display.screen
            record = abi.MausDisplayV1(
                index + 1,
                screen.origin_x,
                screen.origin_y,
                screen.width,
                screen.height,
                display.scale,
                int(display.primary),
                int(display == self.controller.display),
            )
            record.identifier = payload.text(display.identifier)
            record.name = payload.text(
                f'{display.name} · {screen.width}×{screen.height}'
            )
            records.append(record)
        array = payload.array(records, abi.MausDisplayV1)
        c.memmove(c.addressof(fixed), c.addressof(array), c.sizeof(fixed))
        self._apply(abi.MAUS_UPDATE_DISPLAYS, payload.finish())

    def _overlay(self) -> None:
        header = self.view.session.header
        display = self.controller.display
        if display:
            screen = display.screen
            origin, resolution, scale = (
                (screen.origin_x, screen.origin_y),
                (screen.width, screen.height),
                display.scale,
            )
        else:
            origin, resolution, scale = (
                header.origin,
                header.resolution,
                1.0,
            )
        self._apply(
            abi.MAUS_UPDATE_OVERLAY,
            bytes(
                abi.MausOverlayV1(
                    *origin,
                    *resolution,
                    scale,
                    self.opacity,
                    self.node_size,
                    self.path_width,
                    self.position,
                    self._flags()
                    & (
                        abi.MAUS_OVERLAY_VISIBLE
                        | abi.MAUS_OVERLAY_EDITING
                        | abi.MAUS_GRID_VISIBLE
                        | abi.MAUS_HIGH_CONTRAST
                        | abi.MAUS_PREVIEW_ONLY
                        | abi.MAUS_VIEW_REBUILDING
                    ),
                    0,
                )
            ),
        )

    def _batch(
        self,
        indices: Iterable[int],
        total: int,
        target: int,
        *,
        events: Sequence[Event] | None = None,
        capture: bool = False,
        source_count: int | None = None,
        base_index: int = 0,
        append: bool | None = None,
    ) -> None:
        if self._batch_identity != self.view.identity:
            self._batch_identity = self.view.identity
            self._sequences.clear()
        sequence = self._sequences.get(target, 0) + 1
        self._sequences[target] = sequence
        source = events if events is not None else self.view.session.events
        count = len(source) if source_count is None else source_count
        duration = (
            self.position if self._capture_active else self.view.session.header.duration
        )
        iterator, offset = iter(indices), 0
        selection = (
            frozenset() if self.view.preview else self.controller.editor.selection
        )
        while True:
            chunk = list(islice(iterator, abi.MAUS_MAX_EVENT_BATCH))
            flags = target | (abi.MAUS_BATCH_FIRST if offset == 0 else 0)
            flags |= abi.MAUS_BATCH_LAST if offset + len(chunk) == total else 0
            flags |= (
                abi.MAUS_BATCH_APPEND if (capture if append is None else append) else 0
            )
            fixed = abi.MausEventBatchV1(
                self.view.edit_revision,
                sequence,
                (chunk[0] + base_index) if chunk else 0,
                count,
                duration,
                total,
                offset,
                flags,
                0,
            )
            payload = Payload(fixed)
            records = []
            for index in chunk:
                event = source[index]
                records.append(
                    visible_event(
                        event,
                        index + base_index,
                        flags=abi.MAUS_EVENT_SELECTED if event.id in selection else 0,
                    )
                )
            fixed.events = payload.array(records, abi.MausVisibleEventV1)
            self._apply(
                abi.MAUS_UPDATE_CAPTURE if capture else abi.MAUS_UPDATE_EVENTS,
                payload.finish(),
            )
            offset += len(chunk)
            if offset == total:
                break
            if not chunk:
                raise ValueError(
                    'Native presentation source ended before its declared count'
                )

    def _timeline(self) -> None:
        times = self.view.times
        # Viewport width is physical pixels; node/focus radii are DIP. The v1
        # viewport omits DPI, so cover native's accepted 48..768 DPI (up to 8x),
        # plus one pixel for rounding. Padding is at most 113 pixels per edge
        # against the reported width. Native acknowledges a differing width
        # asynchronously, then we rebuild; dense intervals use bounded batches.
        padding_px = math.ceil((self.node_size / 2 + 4) * 8) + 1
        width = max(1, self.viewport.physical_width)
        margin = (self.viewport.span_ms * padding_px + width - 1) // width
        low = max(0, self.viewport.start_ms - margin)
        high = self.viewport.start_ms + self.viewport.span_ms + margin
        if self._capture_active and self._capture_prefix is not None:
            prefix = self._capture_prefix
            start, end = prefix.bounds(low, high)
            self._batch(
                range(start, end), end - start, abi.MAUS_BATCH_TIMELINE, events=prefix
            )
        else:
            start, end = bisect_left(times, low), bisect_right(times, high)
            self._batch(range(start, end), end - start, abi.MAUS_BATCH_TIMELINE)

    def _overlay_events(self) -> None:
        if self._capture_active and self._capture_prefix is not None:
            # Live native tails, held-button state and ripple timestamps survive
            # geometry/style reconfiguration. Replaying a short window here
            # would lose older held buttons and restart historical clicks.
            return
        start, end = self.view.overlay_range(self.position)
        outside = sorted(
            self.view.lookup.index(identifier)
            for identifier in self.controller.editor.selection
            if not self.view.preview
            and identifier in self.view.lookup
            and not start <= self.view.lookup.index(identifier) < end
        )
        # Only selected outliers are materialized; the complete dense interval
        # streams in fixed-size chunks with its original source indices.
        split = bisect_left(outside, start)

        def indices() -> Iterable[int]:
            yield from outside[:split]
            yield from range(start, end)
            yield from outside[split:]

        self._batch(indices(), end - start + len(outside), abi.MAUS_BATCH_OVERLAY)

    def _property(self) -> None:
        selected = self.controller.editor.selection
        if len(selected) != 1 or self.view.preview:
            return
        identifier = next(iter(selected))
        index = self.view.lookup.index(identifier)
        fixed = abi.MausPropertyEventV1(
            self.view.edit_revision, visible_event(self.view.event(index), index)
        )
        payload = Payload(fixed)
        # The actual identifier remains Python-owned; the control displays its
        # index and details without imposing a maximum source identifier length.
        fixed.original_id = payload.text(f'Event {index + 1}')
        self._apply(abi.MAUS_UPDATE_PROPERTY_EVENT, payload.finish())

    def refresh(self) -> None:
        if self.closed:
            return
        self._state_packet()
        self._apply(abi.MAUS_UPDATE_VIEWPORT, bytes(self.viewport))
        self._overlay()
        self._timeline()
        self._overlay_events()
        self._property()

    def notify(self, message: str) -> None:
        self.status = message
        if not message:
            self.error = ''
        self._state_packet()

    def show_error(self, message: str) -> None:
        self.error = message
        self._state_packet()

    def _native_failure(self, message: str) -> None:
        # Stop remains independent of presentation health and input ownership.
        if self._presentation_failed:
            return
        self._presentation_failed = True
        self.controller.stop()
        self.error = f'Native presentation failed: {message}'
        self._readout.stop()
        # A rejected update can leave the host operational. Send one bounded
        # failure notice using its actual identity; never recurse on failure.
        try:
            info = self.bridge.diagnostics()
            fixed = abi.MausCommandResultV1(0, abi.MAUS_E_NATIVE, 0)
            payload = Payload(fixed)
            fixed.message = payload.text(
                (self.error + ' · Close to preserve recovery and restart.').replace(
                    '\0', '\\0'
                )[:8192]
            )
            self.bridge.apply(
                abi.MAUS_UPDATE_COMMAND_RESULT,
                payload.finish(),
                document=info.document_token,
                revision=info.view_revision,
            )
        except Exception:
            pass

    def _session(self, session: MausDataMap) -> None:
        previous = self.view.identity
        replacement = self.controller.document_generation != self.view.document
        if replacement or self.view.preview or session is not self.view.session:
            self.dialogs.cancel_all()
        self.view.set_document(session, self.controller.document_generation)
        self._capture_active = False
        self._capture_source, self._capture_prefix = None, None
        self.position = min(self.controller.position, session.header.duration)
        if replacement:
            self.playback_range = None
            self.viewport.start_ms = 0
        elif self.playback_range and self.playback_range[1] > session.header.duration:
            self.playback_range = None
        if previous != self.view.identity:
            self.refresh()
        else:
            self._state_packet()

    def _selection(self, selected: frozenset[str]) -> None:
        if self._capture_active or self.closed:
            return
        # Do not resend VIEWPORT or change identity: an active drag has frozen
        # this selection and must survive its selected-node repaint.
        self._state_packet()
        self._timeline()
        self._overlay_events()
        self._property()

    def _preview(self, session: MausDataMap) -> None:
        self.dialogs.cancel_all()
        if session is self.controller.editor.session:
            self.view.set_document(session, self.controller.document_generation)
        else:
            self.view.show_preview(session)
        self.position = min(self.controller.position, session.header.duration)
        self.refresh()

    def _state(self, state: str, message: str) -> None:
        previous, self._last_state = self._last_state, state
        self.status = message
        if state != 'idle':
            self.overlay_editing = False
        if state == 'recording' and previous == 'idle':
            self._capture_active, self._capture_count, self.position = True, 0, 0
            self.dialogs.cancel_all()
            self.view.show_preview(empty_session(self.controller.display))
            self.viewport.start_ms = 0
            self.refresh()
        elif state == 'idle' and self._capture_active:
            self._readout.stop()
            self._session(self.controller.editor.session)
        else:
            self._state_packet()
            self._overlay()
        if state == 'idle' and self._pending_close:
            self._pending_close = False
            QTimer.singleShot(0, self.request_close)

    def _position(self, position: int) -> None:
        self.position = min(max(0, position), self.view.session.header.duration)
        self._state_packet()
        if self.controller.state in ('playing', 'paused') and not (
            self.viewport.start_ms
            <= self.position
            <= self.viewport.start_ms + self.viewport.span_ms
        ):
            self.viewport.start_ms = (
                self.position // self.viewport.span_ms * self.viewport.span_ms
            )
            self._apply(abi.MAUS_UPDATE_VIEWPORT, bytes(self.viewport))
            self._timeline()
        self._overlay()
        self._overlay_events()

    def _capture_started(self, source: LiveCapture) -> None:
        if self._capture_active:
            self._capture_source = source
            self._capture_prefix = source.prefix(0)

    def _capture(self, batch: tuple[Event, ...]) -> None:
        if not batch or not self._capture_active:
            return
        previous = self._capture_count
        self._capture_count += len(batch)
        if self._capture_source is None:
            self._native_failure('Capture events arrived before their read model')
            return
        prefix = self._capture_source.prefix(self._capture_count)
        self._capture_prefix = prefix
        self.position = prefix.duration_ms
        reordered = prefix.reordered_since(previous)
        pan = self.position > self.viewport.start_ms + self.viewport.span_ms
        if pan:
            self.viewport.start_ms = (
                self.position // self.viewport.span_ms * self.viewport.span_ms
            )
            self._apply(abi.MAUS_UPDATE_VIEWPORT, bytes(self.viewport))
        if pan or reordered:
            self._timeline()
        else:
            self._batch(
                range(previous, self._capture_count),
                len(batch),
                abi.MAUS_BATCH_TIMELINE,
                events=prefix,
                capture=True,
                source_count=self._capture_count,
            )
        if reordered:
            # Reconstruct full per-button history only after rare reordering.
            self._batch(
                range(len(prefix)),
                len(prefix),
                abi.MAUS_BATCH_OVERLAY,
                events=prefix,
                capture=True,
                append=False,
            )
        else:
            self._batch(
                range(previous, self._capture_count),
                len(batch),
                abi.MAUS_BATCH_OVERLAY,
                events=prefix,
                capture=True,
                source_count=self._capture_count,
            )
        if not self._readout.isActive():
            self._readout.start()

    def _capture_readout(self) -> None:
        if self._capture_active:
            self._state_packet()
        else:
            self._readout.stop()

    def _idle(self) -> None:
        if self.controller.busy:
            raise ValueError('Stop the current operation before editing the session.')

    def play(self) -> None:
        start, end = self.playback_range or (self.controller.position, None)
        if (
            self.playback_range is None
            and start >= self.controller.editor.session.header.duration
        ):
            start = 0
        self.controller.play(PlaybackOptions(self.speed, start, end, self.loop))

    def set_range(self) -> None:
        self._idle()
        duration = self.controller.editor.session.header.duration
        start, end = self.playback_range or (0, duration)

        def accept(values: Values) -> None:
            self._idle()
            low, high = cast(int, values['start']), cast(int, values['end'])
            if high < low:
                raise ValueError('Range end must not precede its start')
            self.playback_range = (low, high)
            self._state_packet()

        self.dialogs.form(
            'Playback range',
            (
                Field('start', 'Start (ms)', start, minimum=0, maximum=duration),
                Field('end', 'End (ms)', end, minimum=0, maximum=duration),
            ),
            accept,
            explanation='Both boundary events are included.',
        )

    def _value_command(self, kind: int, value: Value) -> None:
        if kind == abi.MAUS_COMMAND_SEEK:
            if type(value) is not int:
                raise ValueError('Seek requires exact integer milliseconds')
            self._idle()
            self.controller.seek(value)
            return
        if kind == abi.MAUS_COMMAND_EXPORT:
            if not isinstance(value, str):
                raise ValueError('Export requires a named format')
            self.workflows.export(value)
            return
        if kind == abi.MAUS_COMMAND_DISPLAY:
            if not isinstance(value, str):
                raise ValueError('Display requires its native identifier')
            self.controller.select_display(value)
            self._displays()
            self._overlay()
            self._overlay_events()
            return
        boolean = {
            abi.MAUS_COMMAND_LOOP: 'loop',
            abi.MAUS_COMMAND_OVERLAY_VISIBLE: 'overlay_visible',
            abi.MAUS_COMMAND_OVERLAY_EDITING: 'overlay_editing',
            abi.MAUS_COMMAND_GRID: 'grid_visible',
            abi.MAUS_COMMAND_CONTRAST: 'high_contrast',
        }
        numeric = {
            abi.MAUS_COMMAND_SPEED: ('speed', 0.25, 4.0),
            abi.MAUS_COMMAND_OPACITY: ('opacity', 0.1, 1.0),
            abi.MAUS_COMMAND_NODE_SIZE: ('node_size', 8.0, 20.0),
            abi.MAUS_COMMAND_PATH_WIDTH: ('path_width', 1.0, 4.0),
        }
        if kind in boolean:
            if type(value) is not bool:
                raise ValueError('This preference requires a boolean')
            if kind in (abi.MAUS_COMMAND_LOOP, abi.MAUS_COMMAND_OVERLAY_EDITING):
                self._idle()
            setattr(self, boolean[kind], value)
        elif kind in numeric:
            attribute, low, high = numeric[kind]
            if (
                type(value) not in (int, float)
                or not math.isfinite(cast(float, value))
                or not low <= cast(float, value) <= high
            ):
                raise ValueError(
                    f'This preference requires a number from {low} to {high}'
                )
            if kind == abi.MAUS_COMMAND_SPEED:
                self._idle()
            setattr(self, attribute, float(cast(float, value)))
        else:
            raise ValueError('Unknown native value command')
        self._state_packet()
        self._overlay()
        if kind in (abi.MAUS_COMMAND_CONTRAST, abi.MAUS_COMMAND_NODE_SIZE):
            self._timeline()
        if not self._capture_active:
            self._overlay_events()

    def _select(self, value: abi.MausSelectionV1) -> None:
        selected = self.controller.editor.selection
        if value.mode == abi.MAUS_SELECT_CLEAR:
            chosen = frozenset()
        elif value.mode == abi.MAUS_SELECT_BAND:
            chosen = self.view.band(value.start_ms, value.end_ms, value.button_mask)
        else:
            identifier = self.view.event(value.event_index).id
            if value.mode == abi.MAUS_SELECT_REPLACE:
                chosen = frozenset({identifier})
            elif value.mode == abi.MAUS_SELECT_TOGGLE:
                chosen = selected ^ {identifier}
            elif value.mode == abi.MAUS_SELECT_ADD:
                chosen = selected | {identifier}
            elif value.mode == abi.MAUS_SELECT_REMOVE:
                chosen = selected - {identifier}
            else:
                raise ValueError('Unknown native selection mode')
        self.controller.select(chosen)

    def _edit_event(self, value: abi.MausEventEditV1) -> None:
        if value.reserved or value.changed_fields & ~63:
            raise ValueError('Unknown event edit fields')
        original = self.view.event(value.event_index)
        fields = value.changed_fields
        if not fields:
            return
        if value.context.gesture_id:
            selection = self.view.take_gesture(value.context.gesture_id)
            if original.id not in selection:
                raise ValueError('Edited event is outside the frozen gesture selection')
        elif self.controller.editor.selection != {original.id}:
            raise ValueError('Property edit no longer matches the current selection')
        kind = (
            _ACTIONS[value.action]
            if fields & abi.MAUS_EDIT_ACTION
            else original.action.type
        )
        button = (
            _BUTTONS[value.button]
            if fields & abi.MAUS_EDIT_BUTTON
            else original.action.button
        )
        if fields & abi.MAUS_EDIT_MODIFIERS and value.modifiers & ~15:
            raise ValueError('Unknown event modifiers')
        modifiers = (
            tuple(
                name for i, name in enumerate(_MODIFIERS) if value.modifiers & (1 << i)
            )
            if fields & abi.MAUS_EDIT_MODIFIERS
            else original.action.modifiers
        )
        self.controller.edit(
            self.controller.editor.update,
            original.id,
            time=value.time_ms if fields & abi.MAUS_EDIT_TIME else original.time,
            grid=Grid(
                value.normalized_x if fields & abi.MAUS_EDIT_X else original.grid.x,
                value.normalized_y if fields & abi.MAUS_EDIT_Y else original.grid.y,
            ),
            action=Action(kind, button, modifiers),
        )

    def _focus(self, target: int, index: int | None = None) -> None:
        fixed = abi.MausFocusV1(
            index or 0, target, abi.MAUS_FOCUS_HAS_INDEX if index is not None else 0
        )
        payload = Payload(fixed)
        description = 'BerryTimeline mouse event editor'
        if index is not None:
            event = self.view.event(index)
            description = (
                f'{event.action.button} {event.action.type}, '
                f'{event.time} milliseconds, '
                f'event {index + 1} of {len(self.view.session.events)}'
            )
        fixed.accessible_description = payload.text(description)
        fixed.help = payload.text(
            'Arrows select events; Control+arrows moves by 1 ms; '
            'Shift+arrows moves by 100 ms. Enter edits properties. '
            'Escape stops playback.'
        )
        self._apply(abi.MAUS_UPDATE_FOCUS, payload.finish())

    def _navigate(self, value: abi.MausNavigateV1) -> None:
        if (
            value.boundary not in (abi.MAUS_NAV_CLAMP, abi.MAUS_NAV_LEAVE)
            or value.reserved0
            or value.reserved1
        ):
            raise ValueError('Invalid native navigation')
        index = self.view.navigate(
            self.controller.editor.selection,
            value.direction,
            leave_at_boundary=value.boundary == abi.MAUS_NAV_LEAVE,
        )
        if index is None:
            self._focus(
                abi.MAUS_FOCUS_NEXT_CONTROL
                if value.direction > 0
                else abi.MAUS_FOCUS_PREVIOUS_CONTROL
            )
            return
        event = self.view.event(index)
        if (
            not self.viewport.start_ms
            <= event.time
            <= self.viewport.start_ms + self.viewport.span_ms
        ):
            self.viewport.start_ms = max(0, event.time - self.viewport.span_ms // 2)
            self._apply(abi.MAUS_UPDATE_VIEWPORT, bytes(self.viewport))
        self.controller.select([event.id])
        self.controller.seek(event.time)
        self._focus(abi.MAUS_FOCUS_NODE, index)

    def handle(self, header: abi.MausPacketV1, reader: Reader) -> None:
        if self.closed:
            return
        kind = header.kind
        try:
            # Stop and close cannot be disabled by a stale view or bad packet.
            if kind == abi.MAUS_COMMAND_STOP:
                self.controller.stop()
                return
            if kind == abi.MAUS_COMMAND_CLOSE:
                self.request_close()
                return
            if self._presentation_failed:
                return
            if self.dialogs.handle(header, reader):
                return
            context = reader.record(abi.MausCommandContextV1)
            non_edit = kind in (
                abi.MAUS_COMMAND_PLAY_PAUSE,
                abi.MAUS_COMMAND_RECORD_PAUSE,
                abi.MAUS_COMMAND_RECORD_TOGGLE,
                abi.MAUS_COMMAND_HELP,
                abi.MAUS_COMMAND_OVERLAY_VISIBLE,
                abi.MAUS_COMMAND_GRID,
                abi.MAUS_COMMAND_CONTRAST,
                abi.MAUS_COMMAND_OPACITY,
                abi.MAUS_COMMAND_NODE_SIZE,
                abi.MAUS_COMMAND_PATH_WIDTH,
                abi.MAUS_COMMAND_GESTURE_CANCEL,
                abi.MAUS_COMMAND_VIEWPORT,
            )
            self.view.require(
                header.document_token,
                header.view_revision,
                context.edit_revision,
                editable=not non_edit,
            )
            self.error = ''
            if kind == abi.MAUS_COMMAND_GESTURE_CANCEL:
                self.view.cancel_gesture()
            elif kind == abi.MAUS_COMMAND_GESTURE_BEGIN:
                self._idle()
                self.view.begin_gesture(
                    context.gesture_id, self.controller.editor.selection
                )
            elif kind == abi.MAUS_COMMAND_SELECT:
                self._idle()
                self._select(reader.record(abi.MausSelectionV1))
                if context.gesture_id:
                    self.view.begin_gesture(
                        context.gesture_id, self.controller.editor.selection
                    )
            elif kind == abi.MAUS_COMMAND_SHIFT:
                self._idle()
                value = reader.record(abi.MausShiftV1)
                selected = (
                    self.view.take_gesture(context.gesture_id)
                    if context.gesture_id
                    else self.controller.editor.selection
                )
                earliest = min(
                    (self.view.lookup[identifier].time for identifier in selected),
                    default=0,
                )
                self.controller.edit(
                    self.controller.editor.shift,
                    selected,
                    max(-earliest, value.delta_ms),
                    snap_ms=0,
                )
            elif kind == abi.MAUS_COMMAND_EVENT_EDIT:
                self._idle()
                self._edit_event(reader.record(abi.MausEventEditV1))
            elif kind == abi.MAUS_COMMAND_VIEWPORT:
                value = reader.record(abi.MausViewportCommandV1).viewport
                if (
                    value.flags
                    or not 0 < value.span_ms <= MAX_INTEGER
                    or value.start_ms > MAX_INTEGER - value.span_ms
                    or value.snap_ms > MAX_INTEGER
                ):
                    raise ValueError('Invalid timeline viewport')
                if context.source == abi.MAUS_SOURCE_SYSTEM:
                    # The host acknowledges accepted width asynchronously.
                    # A newer zoom/scroll may already supersede its other fields.
                    self.viewport.physical_width = value.physical_width
                    value = self.viewport
                self.viewport = value
                self._apply(abi.MAUS_UPDATE_VIEWPORT, bytes(value))
                self._timeline()
            elif kind == abi.MAUS_COMMAND_PICK:
                self._idle()
                value = reader.record(abi.MausPickRequestV1)
                index = self.view.pick(
                    value,
                    position=self.position,
                    selection=self.controller.editor.selection,
                )
                result = abi.MausPickResultV1(
                    value.context.gesture_id, value.geometry_revision, value.surface
                )
                if index is not None:
                    result.flags = abi.MAUS_PICK_HIT
                    event = self.view.event(index)
                    result.event = visible_event(
                        event,
                        index,
                        flags=abi.MAUS_EVENT_SELECTED
                        if event.id in self.controller.editor.selection
                        else 0,
                    )
                elif value.flags & abi.MAUS_PICK_NO_HIT_SEEK:
                    result.flags, result.seek_time_ms = (
                        abi.MAUS_PICK_SEEK,
                        self.view.seek_time(value),
                    )
                self._apply(abi.MAUS_UPDATE_PICK_RESULT, bytes(result))
            elif kind == abi.MAUS_COMMAND_NAVIGATE:
                self._idle()
                self._navigate(reader.record(abi.MausNavigateV1))
            elif abi.MAUS_COMMAND_SEEK <= kind <= abi.MAUS_COMMAND_EXPORT:
                self._value_command(
                    kind, reader.value(reader.record(abi.MausValueCommandV1).value)
                )
            else:
                self._action(kind)
        except Exception as error:
            self.view.cancel_gesture()
            self.show_error(str(error))
            fixed = abi.MausCommandResultV1(header.request_id, abi.MAUS_E_ARGUMENT, 0)
            payload = Payload(fixed)
            fixed.message = payload.text(self.error.replace('\0', '\\0')[:8192])
            self._apply(abi.MAUS_UPDATE_COMMAND_RESULT, payload.finish())

    def _action(self, kind: int) -> None:
        editor, workflow = self.controller.editor, self.workflows
        actions: dict[int, Callable[[], object]] = {
            abi.MAUS_COMMAND_NEW: workflow.new,
            abi.MAUS_COMMAND_OPEN: workflow.open,
            abi.MAUS_COMMAND_SAVE: workflow.save,
            abi.MAUS_COMMAND_SAVE_AS: lambda: workflow.save(save_as=True),
            abi.MAUS_COMMAND_RECOVER: workflow.recover,
            abi.MAUS_COMMAND_REPAIR: workflow.repair,
            abi.MAUS_COMMAND_MIGRATE: workflow.migrate,
            abi.MAUS_COMMAND_SAVE_VERSION: workflow.version,
            abi.MAUS_COMMAND_RECORD_TOGGLE: workflow.record,
            abi.MAUS_COMMAND_RECORD_PAUSE: self.controller.pause_recording,
            abi.MAUS_COMMAND_PLAY_PAUSE: self.play,
            abi.MAUS_COMMAND_SET_RANGE: self.set_range,
            abi.MAUS_COMMAND_CLEAR_RANGE: self.clear_range,
            abi.MAUS_COMMAND_UNDO: lambda: self.controller.edit(editor.undo),
            abi.MAUS_COMMAND_REDO: lambda: self.controller.edit(editor.redo),
            abi.MAUS_COMMAND_INSERT: self.controller.insert,
            abi.MAUS_COMMAND_DELETE: lambda: self.controller.edit(
                editor.delete, editor.selection
            ),
            abi.MAUS_COMMAND_SCALE: workflow.scale,
            abi.MAUS_COMMAND_SPACE: workflow.space,
            abi.MAUS_COMMAND_METADATA: workflow.metadata,
            abi.MAUS_COMMAND_MERGE: workflow.merge,
            abi.MAUS_COMMAND_LOAD_PLUGIN: workflow.load_plugin,
            abi.MAUS_COMMAND_MANAGE_PLUGIN: workflow.plugins,
            abi.MAUS_COMMAND_PLUGIN_EXPORT: workflow.plugin_export,
            abi.MAUS_COMMAND_ANALYZE_PATTERNS: workflow.patterns,
            abi.MAUS_COMMAND_HELP: workflow.help,
            abi.MAUS_COMMAND_PROPERTIES: lambda: self._focus(abi.MAUS_FOCUS_PROPERTIES),
        }
        action = actions.get(kind)
        if action is None:
            raise ValueError(f'Unknown native command {kind}')
        action()

    def clear_range(self) -> None:
        self._idle()
        self.playback_range = None
        self._state_packet()

    def request_close(self) -> None:
        if self.closed or self._closing:
            return
        if self.controller.busy:
            self._pending_close = True
            self.controller.stop()
            return
        if self._presentation_failed:
            if (
                self.controller.editor.dirty
                and self._emergency_session is not self.controller.editor.session
            ):
                try:
                    recovery = self.workflows.emergency_recovery()
                    self.recovery_path = recovery
                    self._emergency_session = self.controller.editor.session
                    self.status = f'Preserved recovery: {recovery}'
                except Exception as error:
                    self.error += f'\nRecovery could not be saved: {error}'
                    return
            self.close_resources()
            return
        self.workflows.dirty(self.close_resources)

    def close_resources(self) -> None:
        if self.closed:
            return
        self._closing = True
        self._readout.stop()
        if not self.controller.shutdown(timeout=0):
            QTimer.singleShot(25, self.close_resources)
            return
        self.dialogs.cancel_all()
        try:
            self.bridge.close()
        except Exception as error:
            self._closing = False
            self._native_failure(str(error))
            self.error += f'\nNative resources remain open; retry Close: {error}'
            return
        self._disconnect_controller()
        if self._quit_on_close:
            QCoreApplication.quit()
