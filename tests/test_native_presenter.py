"""Native command/domain integration without HWNDs or operating-system input."""

import ctypes as c
import os
import time
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from threading import Event as StopEvent
from types import SimpleNamespace
from typing import cast

import pytest
from PySide6.QtCore import QCoreApplication

from maus.application.capture_view import LiveCapture
from maus.application.controller import DesktopController
from maus.application.extensions import HookOperation, PluginManifest
from maus.application.recording_journal import read_recovery
from maus.cli import DryRunBackend
from maus.domain.capture import EventPipeline, RawMouseEvent
from maus.domain.geometry import ScreenSpec
from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata
from maus.platforms.base import Display
from maus.ui.windows import abi
from maus.ui.windows.bridge import NativeBridge
from maus.ui.windows.packets import Payload, Reader
from maus.ui.windows.presenter import NativePresenter


class Bridge:
    def __init__(self, *args: object, **kwargs: object) -> None:
        self.updates: list[tuple[int, bytes, dict[str, int]]] = []
        self.closed = False

    def apply(self, kind: int, payload: bytes, **identity: int) -> None:
        self.updates.append((kind, payload, identity))

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def presenter(tmp_path: Path) -> Iterator[NativePresenter]:
    app = QCoreApplication.instance() or QCoreApplication([])
    assert app
    controller = DesktopController(None, (), tmp_path)
    for i, timestamp in enumerate((10, 25, 80)):
        controller.edit(
            controller.editor.insert,
            Event(
                str(i), timestamp, Grid(0.123456789123, 0.5), Action('move', 'left', ())
            ),
        )
    controller.editor.mark_saved()
    result = NativePresenter(
        controller,
        bridge_factory=cast(Callable[..., NativeBridge], Bridge),
        quit_on_close=False,
    )
    yield result
    result.close_resources()


def context(presenter: NativePresenter, gesture: int = 0) -> abi.MausCommandContextV1:
    return abi.MausCommandContextV1(
        presenter.view.edit_revision, gesture, abi.MAUS_SOURCE_TIMELINE, 0
    )


def command(presenter: NativePresenter, kind: int, fixed: c.Structure) -> None:
    presenter.handle(
        abi.MausPacketV1(
            abi.MAUS_ABI_V1,
            40,
            1,
            presenter.view.document,
            presenter.view.view_revision,
            kind,
            0,
        ),
        Reader(bytes(fixed)),
    )


def test_group_drag_freezes_selection_clamps_once_and_keeps_spacing(
    presenter: NativePresenter,
) -> None:
    controller = presenter.controller
    ids = [event.id for event in controller.editor.session.events]
    controller.select(ids[:2])
    command(presenter, abi.MAUS_COMMAND_GESTURE_BEGIN, context(presenter, 9))
    controller.select([ids[-1]])
    command(
        presenter,
        abi.MAUS_COMMAND_SHIFT,
        abi.MausShiftV1(context(presenter, 9), -50, 10),
    )
    assert [e.time for e in controller.editor.session.events] == [0, 15, 80]
    controller.edit(controller.editor.undo)
    assert [e.time for e in controller.editor.session.events] == [10, 25, 80]


def test_property_edit_preserves_unchanged_exact_coordinates(
    presenter: NativePresenter,
) -> None:
    controller = presenter.controller
    original = controller.editor.session.events[0]
    controller.select([original.id])
    fixed = abi.MausEventEditV1()
    fixed.context = context(presenter)
    fixed.event_index = 0
    fixed.changed_fields = abi.MAUS_EDIT_TIME
    fixed.time_ms = 11
    fixed.normalized_x = 0.123456789  # Native display rounding is not an edit.
    command(presenter, abi.MAUS_COMMAND_EVENT_EDIT, fixed)
    assert controller.editor.session.events[0].grid == original.grid
    assert controller.editor.session.events[0].time == 11


def test_property_edit_rejects_selection_changed_after_command_was_queued(
    presenter: NativePresenter,
) -> None:
    controller = presenter.controller
    original = controller.editor.session
    controller.select([original.events[0].id])
    fixed = abi.MausEventEditV1()
    fixed.context = context(presenter)
    fixed.event_index = 0
    fixed.changed_fields = abi.MAUS_EDIT_TIME
    fixed.time_ms = 11
    controller.select([original.events[1].id])
    command(presenter, abi.MAUS_COMMAND_EVENT_EDIT, fixed)
    assert controller.editor.session is original
    assert 'selection' in presenter.error.lower()
    assert controller.editor.selection == {original.events[1].id}


def test_overlay_selection_freezes_drag_without_a_second_begin(
    presenter: NativePresenter,
) -> None:
    command(
        presenter,
        abi.MAUS_COMMAND_SELECT,
        abi.MausSelectionV1(context(presenter, 8), abi.MAUS_SELECT_REPLACE, 0, 1),
    )
    fixed = abi.MausEventEditV1()
    fixed.context = context(presenter, 8)
    fixed.event_index = 1
    fixed.changed_fields = abi.MAUS_EDIT_X | abi.MAUS_EDIT_Y
    fixed.normalized_x, fixed.normalized_y = 0.25, 0.75
    previous = presenter.controller.editor.session
    command(presenter, abi.MAUS_COMMAND_EVENT_EDIT, fixed)
    assert presenter.controller.editor.session.events[1].grid == Grid(0.25, 0.75)
    presenter.controller.edit(presenter.controller.editor.undo)
    assert presenter.controller.editor.session is previous


def test_explicit_accessibility_removal_is_idempotent(
    presenter: NativePresenter,
) -> None:
    presenter.controller.select([presenter.view.event(1).id])
    fixed = abi.MausSelectionV1(context(presenter), abi.MAUS_SELECT_REMOVE, 0, 1)
    fixed.context.source = abi.MAUS_SOURCE_ACCESSIBILITY
    for _ in range(2):
        command(presenter, abi.MAUS_COMMAND_SELECT, fixed)
    assert not presenter.controller.editor.selection
    # TOGGLE keeps its ordinary meaning regardless of request source.
    fixed.mode = abi.MAUS_SELECT_TOGGLE
    command(presenter, abi.MAUS_COMMAND_SELECT, fixed)
    assert presenter.controller.editor.selection == {presenter.view.event(1).id}


def test_failed_presentation_rejects_new_operations_but_accepts_stop(
    presenter: NativePresenter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = []
    monkeypatch.setattr(presenter.controller, 'record', lambda: calls.append('record'))
    monkeypatch.setattr(presenter.controller, 'play', lambda _: calls.append('play'))
    presenter._native_failure('controlled rendering failure')
    command(presenter, abi.MAUS_COMMAND_RECORD_TOGGLE, context(presenter))
    command(presenter, abi.MAUS_COMMAND_PLAY_PAUSE, context(presenter))
    assert calls == []
    assert 'controlled rendering failure' in presenter.error
    presenter.controller._state('paused', 'Paused')
    command(presenter, abi.MAUS_COMMAND_STOP, context(presenter))
    assert presenter.controller.state == 'stopping'
    presenter.controller._state('idle', 'Stopped')


@pytest.mark.parametrize(
    'surface', [abi.MAUS_SURFACE_TIMELINE, abi.MAUS_SURFACE_OVERLAY]
)
def test_expired_pick_reply_preserves_presentation_and_newer_gesture(
    presenter: NativePresenter,
    monkeypatch: pytest.MonkeyPatch,
    surface: int,
) -> None:
    bridge = cast(Bridge, presenter.bridge)
    apply = bridge.apply

    def reject_expired_pick(kind: int, payload: bytes, **identity: int) -> None:
        if kind == abi.MAUS_UPDATE_PICK_RESULT:
            # The production consumers return STALE after cancellation, a newer
            # pick, or geometry invalidation before this queued reply arrives.
            NativeBridge._check(
                cast(NativeBridge, SimpleNamespace(error_text=lambda: 'Stale pick')),
                abi.MAUS_E_STALE,
            )
        apply(kind, payload, **identity)

    monkeypatch.setattr(bridge, 'apply', reject_expired_pick)
    selected = frozenset({presenter.view.event(1).id})
    presenter.view.begin_gesture(12, selected)
    command(
        presenter,
        abi.MAUS_COMMAND_PICK,
        abi.MausPickRequestV1(
            context(presenter, 11),
            1,
            surface,
            abi.MAUS_SELECT_REPLACE,
            25,
            30,
            10,
            abi.MausViewportV1(0, 100, 10, 100, 0),
            abi.MausRectV1(0, 0, 100, 180),
            0,
            0,
        ),
    )
    assert not presenter._presentation_failed
    assert not presenter.error
    assert presenter.view.take_gesture(12) == selected
    command(
        presenter,
        abi.MAUS_COMMAND_SELECT,
        abi.MausSelectionV1(context(presenter), abi.MAUS_SELECT_REPLACE, 0, 2),
    )
    assert presenter.controller.editor.selection == {presenter.view.event(2).id}


@pytest.mark.parametrize(
    ('kind', 'result'),
    [
        (abi.MAUS_UPDATE_PICK_RESULT, abi.MAUS_E_ARGUMENT),
        (abi.MAUS_UPDATE_PICK_RESULT, abi.MAUS_E_NATIVE),
        (abi.MAUS_UPDATE_VIEWPORT, abi.MAUS_E_STALE),
    ],
)
def test_expected_pick_cancellation_does_not_hide_other_native_failures(
    presenter: NativePresenter,
    monkeypatch: pytest.MonkeyPatch,
    kind: int,
    result: int,
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        NativeBridge._check(
            cast(NativeBridge, SimpleNamespace(error_text=lambda: 'Update rejected')),
            result,
        )

    monkeypatch.setattr(presenter.bridge, 'apply', fail)
    with pytest.raises(RuntimeError, match=f'Update rejected \\({result}\\)'):
        presenter._apply(kind, b'')
    assert presenter._presentation_failed


@pytest.mark.parametrize('scale', [0.5, 1.0, 3.0, 8.0])
@pytest.mark.parametrize('node_size', [8.0, 12.0, 20.0])
def test_timeline_projection_keeps_nodes_visible_at_scaled_viewport_edges(
    presenter: NativePresenter, scale: float, node_size: float
) -> None:
    controller = presenter.controller
    radius = node_size / 2 * scale
    outside = int(radius) - 1
    for identifier, timestamp in (
        ('left-edge', 1000 - outside),
        ('right-edge', 2000 + outside),
        ('far-outside', 2500),
    ):
        controller.edit(
            controller.editor.insert,
            Event(identifier, timestamp, Grid(0.5, 0.5), Action('click', 'left', ())),
        )
    presenter.viewport = abi.MausViewportV1(1000, 1000, 10, 1000, 0)
    presenter.node_size = node_size
    bridge = cast(Bridge, presenter.bridge)
    bridge.updates.clear()
    presenter._timeline()
    submitted = set()
    for kind, raw, _ in bridge.updates:
        if kind == abi.MAUS_UPDATE_EVENTS:
            reader = Reader(raw)
            batch = reader.record(abi.MausEventBatchV1)
            if batch.flags & abi.MAUS_BATCH_TIMELINE:
                submitted.update(
                    event.event_index
                    for event in reader.array(batch.events, abi.MausVisibleEventV1)
                )
    assert presenter.view.lookup.index('left-edge') in submitted
    assert presenter.view.lookup.index('right-edge') in submitted
    assert presenter.view.lookup.index('far-outside') not in submitted
    # Native x() uses the accepted physical content width. The right circle
    # intersects the window by one pixel and full-source picking sees it.
    left, top = round(64 * scale), round(24 * scale)
    request = abi.MausPickRequestV1(
        context(presenter, 1),
        1,
        abi.MAUS_SURFACE_TIMELINE,
        abi.MAUS_SELECT_REPLACE,
        left + 999,
        round(54 * scale),
        max(7, node_size / 2 + 3) * scale,
        presenter.viewport,
        abi.MausRectV1(left, top, left + 1000, round(204 * scale)),
        0,
        0,
    )
    assert presenter.view.pick(request, position=0) == presenter.view.lookup.index(
        'right-edge'
    )


@pytest.mark.parametrize('newer_zoom', [False, True])
def test_accepted_width_rebuild_survives_an_older_queued_resize_after_edit(
    presenter: NativePresenter, monkeypatch: pytest.MonkeyPatch, newer_zoom: bool
) -> None:
    bridge = cast(Bridge, presenter.bridge)
    apply = bridge.apply
    actual_width = 5216
    presenter.viewport = abi.MausViewportV1(1000, 10000, 10, 15616, 0)
    presenter.node_size = 20
    pending: list[tuple[abi.MausPacketV1, Reader]] = []

    def queue(viewport: abi.MausViewportV1, identity: tuple[int, int, int]) -> None:
        document, revision, edit = identity
        pending.append(
            (
                abi.MausPacketV1(
                    abi.MAUS_ABI_V1,
                    40,
                    1,
                    document,
                    revision,
                    abi.MAUS_COMMAND_VIEWPORT,
                    0,
                ),
                Reader(
                    bytes(
                        abi.MausViewportCommandV1(
                            abi.MausCommandContextV1(
                                edit, 0, abi.MAUS_SOURCE_SYSTEM, 0
                            ),
                            viewport,
                        )
                    )
                ),
            )
        )

    # The resize was queued after an edit command at the old identity. Native
    # already has this width when Python processes the earlier edit below.
    queue(abi.MausViewportV1(1000, 10000, 10, actual_width, 0), presenter.view.identity)

    def acknowledge_width(kind: int, payload: bytes, **identity: int) -> None:
        apply(kind, payload, **identity)
        if kind == abi.MAUS_UPDATE_VIEWPORT:
            accepted = abi.MausViewportV1.from_buffer_copy(payload)
            if accepted.physical_width != actual_width:
                accepted.physical_width = actual_width
                queue(
                    accepted,
                    (
                        identity['document'],
                        identity['revision'],
                        presenter.view.edit_revision,
                    ),
                )

    monkeypatch.setattr(bridge, 'apply', acknowledge_width)
    presenter.controller.edit(
        presenter.controller.editor.insert,
        Event('edge', 11100, Grid(0.5, 0.5), Action('click', 'left', ())),
    )
    old_header, old_reader = pending.pop(0)
    presenter.handle(old_header, old_reader)
    assert 'stale' in presenter.error.lower()
    assert presenter.viewport.physical_width == 15616
    if newer_zoom:
        command(
            presenter,
            abi.MAUS_COMMAND_VIEWPORT,
            abi.MausViewportCommandV1(
                context(presenter),
                abi.MausViewportV1(1000, 20000, 10, actual_width, 0),
            ),
        )
    bridge.updates.clear()
    header, reader = pending.pop(0)
    assert (header.document_token, header.view_revision) == presenter.view.identity[:2]
    presenter.handle(header, reader)
    assert presenter.viewport.physical_width == actual_width
    assert (presenter.viewport.start_ms, presenter.viewport.span_ms) == (
        1000,
        20000 if newer_zoom else 10000,
    )
    assert not pending  # Equal accepted width is acknowledged without an echo.
    assert not presenter._presentation_failed
    projected = set()
    for kind, raw, _ in bridge.updates:
        if kind == abi.MAUS_UPDATE_EVENTS:
            batch_reader = Reader(raw)
            batch = batch_reader.record(abi.MausEventBatchV1)
            if batch.flags & abi.MAUS_BATCH_TIMELINE:
                projected.update(
                    event.event_index
                    for event in batch_reader.array(
                        batch.events, abi.MausVisibleEventV1
                    )
                )
    assert presenter.view.lookup.index('edge') in projected


def test_constructor_failure_closes_owned_bridge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = QCoreApplication.instance() or QCoreApplication([])
    assert app
    bridge = Bridge()

    def fail(*args: object, **kwargs: object) -> None:
        raise RuntimeError('workflow construction failed')

    monkeypatch.setattr('maus.ui.windows.presenter.NativeWorkflows', fail)
    with pytest.raises(RuntimeError, match='workflow construction failed'):
        NativePresenter(
            DesktopController(None, (), tmp_path),
            bridge_factory=lambda *args: cast(NativeBridge, bridge),
        )
    assert bridge.closed


def test_failed_presentation_close_preserves_unsaved_exact_document(
    presenter: NativePresenter,
) -> None:
    presenter.controller.edit(
        presenter.controller.editor.insert,
        Event('dirty', 90, Grid(0.33, 0.66), Action('move', 'left', ())),
    )
    original = presenter.controller.editor.session
    presenter._native_failure('rendering lost')
    presenter.request_close()
    assert presenter.closed
    paths = list(
        presenter.controller.recovery_directory.glob('presentation-*.maus-journal')
    )
    assert len(paths) == 1
    recovered = read_recovery(paths[0])
    assert recovered.session.events == original.events
    assert recovered.session.metadata == original.metadata
    assert presenter.controller.editor.dirty


def test_failed_emergency_save_keeps_document_and_resources_open(
    presenter: NativePresenter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    presenter.controller.insert()
    original = presenter.controller.editor.session

    def failed() -> Path:
        raise OSError('disk unavailable')

    monkeypatch.setattr(presenter.workflows, 'emergency_recovery', failed)
    presenter._native_failure('rendering lost')
    presenter.request_close()
    assert not presenter.closed
    assert presenter.controller.editor.session is original
    assert 'disk unavailable' in presenter.error


def test_failed_native_close_can_retry_without_duplicate_recovery(
    presenter: NativePresenter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    presenter.controller.insert()
    presenter._native_failure('presentation failed')
    original_close = presenter.bridge.close
    attempts = []

    def close() -> None:
        attempts.append(True)
        if len(attempts) == 1:
            raise RuntimeError('temporary native teardown failure')
        original_close()

    monkeypatch.setattr(presenter.bridge, 'close', close)
    presenter.request_close()
    assert not presenter.closed
    assert not presenter._closing
    presenter.request_close()
    assert presenter.closed
    assert (
        len(
            list(
                presenter.controller.recovery_directory.glob(
                    'presentation-*.maus-journal'
                )
            )
        )
        == 1
    )


def test_contrast_preference_rebuilds_existing_timeline(
    presenter: NativePresenter,
) -> None:
    bridge = cast(Bridge, presenter.bridge)
    bridge.updates.clear()
    fixed = abi.MausValueCommandV1(context(presenter))
    payload = Payload(fixed)
    fixed.value = payload.value(True)
    presenter.handle(
        abi.MausPacketV1(
            abi.MAUS_ABI_V1,
            40,
            1,
            presenter.view.document,
            presenter.view.view_revision,
            abi.MAUS_COMMAND_CONTRAST,
            0,
        ),
        Reader(payload.finish()),
    )
    assert presenter.high_contrast
    assert any(
        kind == abi.MAUS_UPDATE_EVENTS
        and Reader(body).record(abi.MausEventBatchV1).flags & abi.MAUS_BATCH_TIMELINE
        for kind, body, _ in bridge.updates
    )


def test_stale_mutation_and_preview_commands_preserve_document(
    presenter: NativePresenter,
) -> None:
    previous = presenter.view.identity
    controller = presenter.controller
    controller.new()
    clean = controller.editor.session
    presenter.handle(
        abi.MausPacketV1(
            abi.MAUS_ABI_V1, 40, 1, previous[0], previous[1], abi.MAUS_COMMAND_INSERT, 0
        ),
        Reader(bytes(abi.MausCommandContextV1(previous[2], 0, 1, 0))),
    )
    assert controller.editor.session is clean
    assert 'stale' in presenter.error.lower()
    presenter.view.show_preview(clean)
    command(presenter, abi.MAUS_COMMAND_INSERT, context(presenter))
    assert controller.editor.session is clean
    assert 'read-only' in presenter.error.lower()


def test_new_document_clears_range_but_edit_and_save_keep_it(
    presenter: NativePresenter, tmp_path: Path
) -> None:
    presenter.playback_range = (10, 25)
    presenter.controller.edit(
        presenter.controller.editor.insert,
        Event('new', 90, Grid(0.5, 0.5), Action('move', 'left', ())),
    )
    assert presenter.playback_range == (10, 25)
    presenter.controller.save(tmp_path / 'kept.maus')
    assert presenter.playback_range == (10, 25)
    presenter.controller.open(tmp_path / 'kept.maus')
    assert presenter.playback_range is None


def test_presentation_selection_keeps_identity_and_batches_complete(
    presenter: NativePresenter,
) -> None:
    before = presenter.view.identity
    presenter.controller.select([presenter.view.event(2).id])
    assert presenter.view.identity == before
    batches = [
        Reader(body).record(abi.MausEventBatchV1)
        for kind, body, _ in cast(Bridge, presenter.bridge).updates
        if kind == abi.MAUS_UPDATE_EVENTS
    ]
    assert batches
    assert all(batch.transaction_event_count == batch.events.count for batch in batches)
    assert any(batch.flags & abi.MAUS_BATCH_OVERLAY for batch in batches)


def test_stop_bypasses_stale_identity_and_busy_edit_rejected(
    presenter: NativePresenter,
) -> None:
    presenter.controller._state('paused', 'Paused')
    original = presenter.controller.editor.session
    command(presenter, abi.MAUS_COMMAND_DELETE, context(presenter))
    assert presenter.controller.editor.session is original
    presenter.handle(
        abi.MausPacketV1(abi.MAUS_ABI_V1, 40, 1, 0, 0, abi.MAUS_COMMAND_STOP, 0),
        Reader(b''),
    )
    assert presenter.controller.state == 'stopping'
    presenter.controller._state('idle', 'Stopped')


def test_native_value_type_failure_does_not_change_preference(
    presenter: NativePresenter,
) -> None:
    fixed = abi.MausValueCommandV1(context(presenter))
    payload = Payload(fixed)
    fixed.value = payload.value('2')
    presenter.handle(
        abi.MausPacketV1(
            abi.MAUS_ABI_V1,
            40,
            1,
            presenter.view.document,
            presenter.view.view_revision,
            abi.MAUS_COMMAND_SPEED,
            0,
        ),
        Reader(payload.finish()),
    )
    assert presenter.speed == 1.0
    assert presenter.error


def test_capture_prefix_rebuild_uses_only_delivered_events(
    presenter: NativePresenter,
) -> None:
    controller = presenter.controller
    original = controller.editor.session
    controller._state('recording', 'Recording')
    pipeline = EventPipeline(ScreenSpec(1920, 1080), clock=lambda: 0, start_ms=0)
    source = LiveCapture(pipeline, pipeline.snapshot())
    controller.captureStarted.emit(source)
    cast(Bridge, presenter.bridge).updates.clear()
    first = source._process(RawMouseEvent(10, 10, 'left', 'move', (), 1))
    source._publish()
    controller.captureBatch.emit((first,))
    assert not any(
        kind == abi.MAUS_UPDATE_OVERLAY
        for kind, _, _ in cast(Bridge, presenter.bridge).updates
    )
    # Worker gets ahead. A repaint must still expose only the delivered prefix.
    second = source._process(RawMouseEvent(20, 20, 'left', 'move', (), 20001))
    source._publish()
    presenter.refresh()
    assert presenter._capture_count == 1
    assert len(presenter._capture_prefix or ()) == 1
    controller.captureBatch.emit((second,))
    assert presenter.viewport.start_ms == 20000
    assert presenter.position == 20001
    assert controller.editor.session is original
    third = source._process(RawMouseEvent(30, 30, 'left', 'move', (), 100))
    source._publish()
    controller.captureBatch.emit((third,))
    assert presenter.position == 20001
    assert [e.time for e in presenter._capture_prefix or ()] == [1, 100, 20001]
    controller._state('idle', 'Stopped')
    assert not presenter.view.preview
    assert presenter._capture_prefix is None


@pytest.mark.native
def test_hidden_native_presenter_edits_and_tears_down_without_input(
    tmp_path: Path,
) -> None:
    path = Path('src/maus/ui/windows/bin/win_amd64/maus_host.dll').resolve()
    if not path.is_file():
        pytest.skip('Build complete native host for hidden presentation integration')
    app = QCoreApplication.instance() or QCoreApplication([])
    assert app
    controller = DesktopController(None, (), tmp_path)
    controller.edit(
        controller.editor.insert,
        Event(
            'exact', 2**40 + 1, Grid(0.123456789123, 0.5), Action('move', 'left', ())
        ),
    )
    presenter = NativePresenter(
        controller,
        bridge_factory=partial(NativeBridge, library=c.CDLL(str(path))),
        quit_on_close=False,
    )
    try:
        assert not presenter._presentation_failed, presenter.error
        controller.select(['exact'])
        fixed = abi.MausEventEditV1()
        fixed.context = context(presenter)
        fixed.changed_fields = abi.MAUS_EDIT_X
        fixed.normalized_x = 0.25
        command(presenter, abi.MAUS_COMMAND_EVENT_EDIT, fixed)
        assert controller.editor.session.events[0].time == 2**40 + 1
        assert controller.editor.session.events[0].grid.x == 0.25
        deadline = time.monotonic() + 0.05
        while time.monotonic() < deadline:
            QCoreApplication.processEvents()
        info = presenter.bridge.diagnostics()
        assert info.process_id == os.getpid() and not info.windows_visible
        assert info.sticky_failure == 0
        assert not presenter.error
    finally:
        presenter.close_resources()
    assert presenter.closed


@pytest.mark.native
def test_recording_worker_reaches_hidden_native_presenter_and_journal(
    tmp_path: Path,
) -> None:
    """Synthetic backend proves worker/UI/journal integration, not native input."""
    path = Path('src/maus/ui/windows/bin/win_amd64/maus_host.dll').resolve()
    if not path.is_file():
        pytest.skip('Build complete native host for hidden capture integration')
    app = QCoreApplication.instance() or QCoreApplication([])
    assert app
    finish = StopEvent()
    display = Display('synthetic', 'Synthetic test boundary', ScreenSpec(1920, 1080))

    class Backend:
        def displays(self) -> tuple[Display, ...]:
            return (display,)

        def capture(
            self,
            emit: Callable[[RawMouseEvent], None],
            stop: StopEvent,
            duration_ms: int | None = None,
        ) -> None:
            start = int(time.monotonic() * 1000)
            for i in range(300):
                emit(RawMouseEvent(i % 100, i % 70, 'left', 'move', (), start + i * 50))
            while not finish.wait(0.01) and not stop.is_set():
                pass

        def dispatch(self, event: Event, screen: ScreenSpec) -> None:
            raise AssertionError('This capture-only test cannot dispatch input')

        def release_all(self) -> None:
            pass

        def stop_requested(self) -> bool:
            return False

    def until(predicate: Callable[[], bool]) -> None:
        deadline = time.monotonic() + 5
        while not predicate() and time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.001)
        assert predicate(), presenter.error

    controller = DesktopController(Backend(), (display,), tmp_path)
    presenter = NativePresenter(
        controller,
        bridge_factory=partial(NativeBridge, library=c.CDLL(str(path))),
        quit_on_close=False,
    )
    try:
        controller.record()
        until(lambda: presenter._capture_count == 300 or bool(presenter.error))
        assert not presenter.error
        assert not presenter._presentation_failed
        assert presenter.viewport.start_ms == 10000
        assert presenter._capture_prefix is not None
        assert len(presenter._capture_prefix) == 300
        assert not controller.editor.session.events
        info = presenter.bridge.diagnostics()
        assert not info.windows_visible
        finish.set()
        until(lambda: controller.state == 'idle')
        assert len(controller.editor.session.events) == 300
        assert not presenter.view.preview
        assert not presenter.error
        journals = list(tmp_path.glob('*.maus-journal'))
        assert len(journals) == 1
        assert (
            read_recovery(journals[0]).session.events
            == controller.editor.session.events
        )
    finally:
        finish.set()
        controller.stop()
        until(lambda: controller.state == 'idle')
        presenter.close_resources()
        until(lambda: presenter.closed)


@pytest.mark.parametrize('packed', [False, True])
def test_zero_clamped_shift_preserves_loaded_simultaneous_events(
    presenter: NativePresenter, packed: bool
) -> None:
    from dataclasses import replace

    from maus.domain.packed import PackedEvents

    controller = presenter.controller
    events = tuple(
        replace(event, time=timestamp)
        for event, timestamp in zip(
            controller.editor.session.events, (0, 0, 10), strict=True
        )
    )
    original = replace(
        controller.editor.session, events=PackedEvents(events) if packed else events
    )
    controller.editor.load(original)
    controller.select(['0'])
    controller._publish()
    identity = presenter.view.identity
    command(presenter, abi.MAUS_COMMAND_GESTURE_BEGIN, context(presenter, 9))
    command(
        presenter,
        abi.MAUS_COMMAND_SHIFT,
        abi.MausShiftV1(context(presenter, 9), -1, 0),
    )
    assert controller.editor.session is original
    assert controller.editor.selection == {'0'}
    assert not controller.editor.dirty and not controller.editor.can_undo
    assert presenter.view.identity == identity
    assert not presenter.error


def test_transformed_playback_view_restores_after_paused_stop_without_input(
    tmp_path: Path,
) -> None:
    app = QCoreApplication.instance() or QCoreApplication([])
    assert app
    release_dispatch = StopEvent()
    observed: list[Event] = []

    class Boundary(DryRunBackend):
        def dispatch(self, event: Event, screen: ScreenSpec) -> None:
            observed.append(event)
            assert release_dispatch.wait(5)

    original = MausDataMap(
        Header('1.0', 'today', 20, (100, 100)),
        (
            Event('down', 0, Grid(0.2, 0.5), Action('click', 'left', ())),
            Event('up', 20, Grid(0.2, 0.5), Action('release', 'left', ())),
        ),
        Metadata((), '', 'test'),
    )
    controller = DesktopController(
        Boundary(), (Display('test', 'Boundary', ScreenSpec(100, 100)),), tmp_path
    )
    controller.editor.load(original)
    controller.plugins.register(
        PluginManifest(
            'preview',
            '1.0.0',
            ('0.1.0',),
            ('1.0',),
            0,
            ('session-transform',),
            (HookOperation('pre_playback', 'mirror_x'),),
        )
    )
    presenter = NativePresenter(
        controller,
        bridge_factory=cast(Callable[..., NativeBridge], Bridge),
        quit_on_close=False,
    )

    def until(predicate: Callable[[], bool]) -> None:
        deadline = time.monotonic() + 5
        while not predicate() and time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.001)
        assert predicate(), presenter.error

    try:
        presenter.play()
        until(lambda: presenter.view.preview)
        transformed_identity = presenter.view.identity
        assert presenter.view.event(0).grid.x == 0.8
        assert controller.editor.session is original
        command(presenter, abi.MAUS_COMMAND_PLAY_PAUSE, context(presenter))
        assert controller.state == 'paused'
        command(presenter, abi.MAUS_COMMAND_INSERT, context(presenter))
        assert controller.editor.session is original
        command(presenter, abi.MAUS_COMMAND_STOP, context(presenter))
        release_dispatch.set()
        until(lambda: controller.state == 'idle')
        assert not presenter.view.preview
        assert presenter.view.session is original
        assert presenter.view.identity != transformed_identity
        assert all(event.grid.x == 0.8 for event in observed)
        assert not controller.editor.dirty
    finally:
        release_dispatch.set()
        controller.stop()
        until(lambda: controller.state == 'idle')
        presenter.close_resources()
        until(lambda: presenter.closed)
