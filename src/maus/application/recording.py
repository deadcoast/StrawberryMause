"""Bounded native recording service shared by desktop and command-line clients."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from queue import Empty, Full, Queue
from threading import Event as StopEvent
from threading import Thread

from maus.application.capture_view import LiveCapture
from maus.application.recording_control import (
    RecordingControl,
    RecordingState,
    _PauseRequest,
)
from maus.domain.capture import EventPipeline, RawMouseEvent
from maus.domain.session import Event, MausDataMap, _integer
from maus.platforms.base import Display, NativeBackend, NativeError


def record_session(
    backend: NativeBackend,
    display: Display,
    duration_ms: int | None,
    time_scale: float = 1.0,
    *,
    stop: StopEvent | None = None,
    on_progress: Callable[[tuple[Event, ...]], None] | None = None,
    on_started: Callable[[MausDataMap], None] | None = None,
    on_live_started: Callable[[LiveCapture], None] | None = None,
    preprocess: Callable[[RawMouseEvent], RawMouseEvent | None] | None = None,
    control: RecordingControl | None = None,
    on_state: Callable[[RecordingState], None] | None = None,
) -> tuple[MausDataMap, bool]:
    """Return (session, interrupted); errors never return publishable data.

    Native callbacks enqueue quickly. This caller owns normalization and emits
    immutable incremental batches of at most 256 events. Its caller owns the
    worker thread when used from a UI. Stop signals are never reset here. Pause
    commands share the event queue; actual paused time is removed from the saved
    timeline. ``on_state`` reports mode/diagnostic changes on this caller thread.
    """
    if duration_ms is not None:
        _integer(duration_ms, 'duration_ms')
    if on_progress is not None and not callable(on_progress):
        raise ValueError('Recording progress must be callable')
    controller = control if control is not None else RecordingControl()
    capture_ended: int | None = None
    stopper = stop if stop is not None else StopEvent()
    pending: Queue[RawMouseEvent | _PauseRequest] = Queue(maxsize=8192)
    errors: list[BaseException] = []

    def enqueue(item: RawMouseEvent | _PauseRequest) -> None:
        # A request holds this lock from its clock read through enqueue. A raw
        # sample must not overtake it and reach the irreversible journal prefix.
        with controller._lock:
            try:
                pending.put_nowait(item)
            except Full as error:
                failure = NativeError(
                    'Recording queue overflow; no events were silently dropped'
                )
                errors.append(failure)
                stopper.set()
                raise failure from error

    controller._bind(enqueue)

    def capture_timestamp_ms() -> int:
        now = capture_ended
        if now is None:
            now = int(controller._clock() * 1000)
        return controller._timeline_ms(now)

    last_state: tuple[str, tuple[str, ...]] | None = None
    live: LiveCapture | None = None

    def report_state() -> None:
        nonlocal last_state
        state = controller.snapshot()
        key = (state.mode, state.diagnostics)
        if key != last_state:
            last_state = key
            if on_state is not None:
                on_state(state)

    try:
        pipeline = EventPipeline(
            display.screen,
            time_scale=time_scale,
            clock=controller._clock,
            start_ms=controller._start_ms,
        )
        report_state()
        if on_started is not None or on_live_started is not None:
            initial = pipeline.snapshot(timestamp_ms=capture_timestamp_ms())
            if on_started is not None:
                on_started(initial)
            if on_live_started is not None:
                live = LiveCapture(pipeline, initial)
                on_live_started(live)
    except BaseException:
        if live is not None:
            live._close()
        controller._finish(int(controller._clock() * 1000))
        raise
    if stopper.is_set() or duration_ms == 0:
        try:
            capture_ended = controller._start_ms
            controller._finish(capture_ended)
            report_state()
            timestamp = capture_timestamp_ms()
            session = (
                live._snapshot(timestamp_ms=timestamp)
                if live is not None
                else pipeline.snapshot(timestamp_ms=timestamp)
            )
            return session, stopper.is_set()
        finally:
            if live is not None:
                live._close()
    finished = StopEvent()
    startup_decided, startup_cancelled = StopEvent(), StopEvent()

    def capture() -> None:
        nonlocal capture_ended
        startup_decided.wait()
        if startup_cancelled.is_set():
            finished.set()
            return
        try:
            backend.capture(enqueue, stopper, duration_ms)
        except BaseException as error:
            errors.append(error)
        finally:
            capture_ended = int(controller._clock() * 1000)
            finished.set()

    def process_batch(first: RawMouseEvent | _PauseRequest) -> None:
        raw_batch = [first]
        while len(raw_batch) < 256:
            try:
                raw_batch.append(pending.get_nowait())
            except Empty:
                break
        batch = []
        try:
            for raw in raw_batch:
                if isinstance(raw, _PauseRequest):
                    controller._apply(raw)
                    report_state()
                    continue
                include = controller._observe(raw)
                report_state()
                if not include or not display.screen.contains(raw.x, raw.y):
                    controller._omitted(raw)
                    continue
                processed = preprocess(raw) if preprocess else raw
                if processed is not None:
                    processed = replace(
                        processed,
                        timestamp_ms=controller._timeline_ms(processed.timestamp_ms),
                    )
                    event = (
                        live._process(processed)
                        if live is not None
                        else pipeline.process(processed)
                    )
                    batch.append(event)
                    controller._recorded(event)
                else:
                    controller._omitted(raw)
                report_state()
        except BaseException as error:
            # Publish the accepted prefix to recovery even when a later event in
            # this bounded batch fails. Never turn that failure into completion.
            if batch and live is not None:
                live._publish()
            if batch and on_progress is not None:
                try:
                    on_progress(tuple(batch))
                except BaseException as progress_error:
                    error.add_note(
                        f'Accepted-prefix recovery also failed: {progress_error}'
                    )
            raise
        if batch and live is not None:
            live._publish()
        if batch and on_progress is not None:
            on_progress(tuple(batch))

    interrupted = False
    worker: Thread | None = None
    try:
        worker = Thread(target=capture, name='maus-native-capture', daemon=True)
        worker.start()
    except BaseException as error:
        startup_cancelled.set()
        startup_decided.set()
        stopper.set()
        # start() can raise after capture has begun. A confirmed running owner
        # must finish before this service can return or close its live source.
        # An unacknowledged delayed bootstrap remains gated out of capture.
        if worker is not None:
            while worker.is_alive():
                try:
                    worker.join()
                except BaseException as cleanup_error:
                    error.add_note(f'Capture cleanup interrupted: {cleanup_error}')
        if live is not None:
            live._close()
        controller._finish(int(controller._clock() * 1000))
        raise
    else:
        startup_decided.set()
    try:
        while not finished.is_set() or not pending.empty():
            try:
                process_batch(pending.get(timeout=0.05))
            except Empty:
                continue
        interrupted = stopper.is_set()
    except KeyboardInterrupt:
        interrupted = True
    except BaseException:
        if live is not None:
            live._close()
        controller._finish(int(controller._clock() * 1000))
        raise
    finally:
        stopper.set()
        worker.join(timeout=2)
        if worker.is_alive():
            if live is not None:
                live._close()
            controller._finish(int(controller._clock() * 1000))
            # This service owns the capture thread. Returning after a timed join
            # would let the desktop start another capture while this one still
            # owns backend resources. The desktop remains busy while cleanup
            # finishes; never abandon the capture owner.
            worker.join()
            raise NativeError(
                'Capture cleanup exceeded its timeout; no session was saved'
            )
    if errors:
        if live is not None:
            live._close()
        controller._finish(
            capture_ended
            if capture_ended is not None
            else int(controller._clock() * 1000)
        )
        raise NativeError(
            f'Native capture failed; no session saved: {errors[0]}'
        ) from errors[0]
    try:
        # The native producer has joined. Close requests under the enqueue lock
        # before the last drain, so a previously sampled command cannot arrive
        # between the empty check and finish. Callbacks run outside that lock.
        controller._seal_requests()
        while not pending.empty():
            process_batch(pending.get_nowait())
        controller._finish(
            capture_ended
            if capture_ended is not None
            else int(controller._clock() * 1000)
        )
        report_state()
        timestamp = capture_timestamp_ms()
        session = (
            live._snapshot(timestamp_ms=timestamp)
            if live is not None
            else pipeline.snapshot(timestamp_ms=timestamp)
        )
    except BaseException:
        controller._finish(
            capture_ended
            if capture_ended is not None
            else int(controller._clock() * 1000)
        )
        raise
    finally:
        if live is not None:
            live._close()
    diagnostics = controller.snapshot().diagnostics
    if diagnostics:
        session = replace(
            session,
            metadata=replace(
                session.metadata,
                tags=(*session.metadata.tags, 'incomplete-gesture'),
                description='; '.join(diagnostics),
            ),
        )
    return session, interrupted
