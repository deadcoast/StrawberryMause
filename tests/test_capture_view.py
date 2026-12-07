"""Shared capture-prefix correctness; synthetic input only."""

from __future__ import annotations

from pathlib import Path
from queue import Queue
from threading import Event as Gate
from threading import Thread

import pytest

from maus.application.capture_view import LiveCapture
from maus.application.recording import record_session
from maus.domain.capture import EventPipeline, RawMouseEvent
from maus.domain.geometry import ScreenSpec
from maus.domain.packed import PackedEventBuilder, PackedEvents
from maus.domain.session import Event


def raw(timestamp: int) -> RawMouseEvent:
    return RawMouseEvent(20, 40, 'left', 'move', (), timestamp)


def source() -> tuple[LiveCapture, EventPipeline]:
    pipeline = EventPipeline(ScreenSpec(100, 100), start_ms=0, clock=lambda: 1)
    return LiveCapture(pipeline, pipeline.snapshot()), pipeline


def test_old_prefix_survives_future_insertions_before_within_and_after() -> None:
    live, pipeline = source()
    initial = [live._process(raw(time)) for time in (10, 30, 50)]
    live._publish()
    old = live.prefix(3)
    for timestamp in (0, 20, 60, 40, 30, 5):
        live._process(raw(timestamp))
        assert old.read(0) == tuple(initial)
        assert [old.time_at(i) for i in range(3)] == [10, 30, 50]
    with pytest.raises(ValueError, match='not been published'):
        live.prefix(9)
    live._publish()
    latest = live.prefix(9)
    assert [event.time for event in latest] == [0, 5, 10, 20, 30, 30, 40, 50, 60]
    assert old.bounds(20, 50) == (1, 3)
    assert latest.bounds(20, 50) == (3, 8)
    assert latest.reordered_since(3) and not old.reordered_since(0)
    session = live._snapshot()
    assert isinstance(live._events, PackedEvents)
    assert live._events is session.events
    assert tuple(latest) == tuple(pipeline.events) == tuple(session.events)
    assert tuple(old) == tuple(initial) and live.finished
    with pytest.raises(RuntimeError, match='finished'):
        live._process(raw(70))


def test_monotonic_live_reads_never_snapshot_or_copy_id_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live, pipeline = source()

    def forbidden(self: PackedEventBuilder) -> PackedEvents:
        raise AssertionError('Live capture must not snapshot')

    monkeypatch.setattr(PackedEventBuilder, 'snapshot', forbidden)
    for timestamp in range(5000):
        live._process(raw(timestamp))
    live._publish()
    prefix = live.prefix(5000)
    assert live._events is pipeline.events
    assert not live._insert_serials and not live._insert_positions
    assert len(prefix.read(4000, 256)) == 256
    assert prefix.time_at(4096) == 4096
    assert prefix.bounds(4095, 4100) == (4095, 4101)
    with pytest.raises(ValueError, match='bounded'):
        prefix.read(0, 257)
    with pytest.raises(ValueError, match='bounded'):
        prefix[:]
    with pytest.raises(IndexError):
        prefix[5000]


def test_concurrent_prefix_read_waits_until_late_insertion_mapping_is_committed() -> (
    None
):
    shared: Queue[tuple[LiveCapture, tuple[Event, ...]]] = Queue()
    mutate, inside, release, reading, read_done = (Gate() for _ in range(5))
    result: list[tuple[Event, ...]] = []
    errors: list[BaseException] = []

    def writer() -> None:
        try:
            live, pipeline = source()
            old = tuple(live._process(raw(t)) for t in (10, 30))
            live._publish()
            shared.put((live, old))
            original = pipeline.process

            def paused(raw: RawMouseEvent) -> Event:
                event = original(raw)
                inside.set()
                if not release.wait(2):
                    raise RuntimeError('Test did not release writer')
                return event

            pipeline.process = paused
            assert mutate.wait(2)
            live._process(raw(0))
            live._publish()
            live._close()
        except BaseException as error:
            errors.append(error)

    worker = Thread(target=writer)
    worker.start()
    live, expected = shared.get(timeout=2)
    prefix = live.prefix(2)

    def reader() -> None:
        reading.set()
        result.append(prefix.read(0))
        read_done.set()

    consumer = Thread(target=reader)
    try:
        mutate.set()
        assert inside.wait(2)
        consumer.start()
        assert reading.wait(2)
        assert not read_done.wait(0.03)
    finally:
        release.set()
        worker.join(2)
        consumer.join(2)
    assert not worker.is_alive() and not consumer.is_alive()
    assert not errors and result == [expected]
    assert live.finished and live.prefix(3).reordered_since(2)


def test_only_recording_owner_can_write_and_invalid_watermarks_fail() -> None:
    live, _ = source()
    failures = []

    def other() -> None:
        try:
            live._process(raw(10))
        except RuntimeError as error:
            failures.append(str(error))

    worker = Thread(target=other)
    worker.start()
    worker.join()
    assert failures and live.published_count == 0
    with pytest.raises(ValueError):
        live.prefix(-1)
    with pytest.raises(ValueError):
        live.prefix(True)


def test_native_thread_start_failure_closes_live_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from test_recording_service import DISPLAY, RecordingBoundary

    import maus.application.recording as recording

    sources: list[LiveCapture] = []

    def fail_start(self: Thread) -> None:
        raise RuntimeError('Cannot start native worker')

    monkeypatch.setattr(recording.Thread, 'start', fail_start)
    with pytest.raises(RuntimeError, match='Cannot start native worker'):
        record_session(RecordingBoundary(), DISPLAY, 10, on_live_started=sources.append)
    assert len(sources) == 1 and sources[0].finished


def test_service_starts_source_before_batches_and_final_shares_same_events() -> None:
    from test_recording_service import DISPLAY, RecordingBoundary

    starts: list[LiveCapture] = []
    batches: list[tuple[Event, ...]] = []
    watermarks = []

    def progress(batch: tuple[Event, ...]) -> None:
        assert len(starts) == 1
        batches.append(batch)
        count = sum(map(len, batches))
        watermark = starts[0].prefix(count)
        assert len(watermark) == count
        watermarks.append(watermark)

    session, _ = record_session(
        RecordingBoundary(),
        DISPLAY,
        10,
        on_live_started=starts.append,
        on_progress=progress,
    )
    assert starts[0].finished
    assert starts[0]._events is session.events
    assert tuple(watermarks[-1]) == tuple(session.events)


def test_service_failure_closes_writer_and_preserves_published_accepted_prefix() -> (
    None
):
    from test_recording_service import DISPLAY, RecordingBoundary

    starts: list[LiveCapture] = []
    accepted: list[tuple[Event, ...]] = []

    def fail(value: RawMouseEvent) -> RawMouseEvent:
        if value.type == 'release':
            raise ValueError('rejected release')
        return value

    with pytest.raises(ValueError, match='rejected release'):
        record_session(
            RecordingBoundary(),
            DISPLAY,
            10,
            on_live_started=starts.append,
            on_progress=accepted.append,
            preprocess=fail,
        )
    assert starts[0].finished and starts[0].published_count == 1
    assert tuple(starts[0].prefix(1)) == accepted[0]


def test_zero_duration_never_starts_native_capture_but_finishes_empty_source() -> None:
    from test_recording_service import DISPLAY, RecordingBoundary

    backend = RecordingBoundary()
    starts: list[LiveCapture] = []
    session, _ = record_session(backend, DISPLAY, 0, on_live_started=starts.append)
    assert not backend.called and not session.events
    assert starts[0].finished and len(starts[0].prefix(0)) == 0


def test_controller_queues_live_source_before_batches_to_gui_thread(
    tmp_path: Path,
) -> None:
    from PySide6.QtCore import QCoreApplication, QEventLoop, QObject, QTimer, Slot
    from test_recording_service import DISPLAY, RecordingBoundary

    from maus.application.controller import DesktopController

    application = QCoreApplication.instance() or QCoreApplication([])
    controller = DesktopController(RecordingBoundary(), (DISPLAY,), tmp_path)
    loop = QEventLoop()
    received: list[str] = []
    sources: list[LiveCapture] = []
    count = 0

    class Receiver(QObject):
        @Slot(object)
        def started(self, value: LiveCapture) -> None:
            sources.append(value)
            received.append('start')

        @Slot(object)
        def batch(self, events: tuple[Event, ...]) -> None:
            nonlocal count
            assert sources
            count += len(events)
            assert len(sources[0].prefix(count)) == count
            received.append('batch')

        @Slot(object)
        def done(self, result: object) -> None:
            received.append('done')
            loop.quit()

    receiver = Receiver()
    controller.captureStarted.connect(receiver.started)
    controller.captureBatch.connect(receiver.batch)
    controller._recordDone.connect(receiver.done)
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    try:
        controller.record(10)
        timeout.start(2000)
        loop.exec()
        assert received == ['start', 'batch', 'done']
        assert count == 2 and sources[0].finished
    finally:
        timeout.stop()
        assert controller.shutdown(2)
        controller.deleteLater()
        receiver.deleteLater()
        application.processEvents()
