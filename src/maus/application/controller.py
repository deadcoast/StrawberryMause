"""Desktop coordination; native work stays off the Qt presentation thread."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from maus.application.extensions import PluginDiagnostic, PluginManager
from maus.application.playback import (
    PlaybackControl,
    PlaybackEngine,
    PlaybackOptions,
    PlaybackResult,
)
from maus.application.recording import RecordingControl, RecordingState, record_session
from maus.application.recording_journal import RecordingJournal, read_recovery
from maus.application.storage import load_session, save_session
from maus.domain.capture import RawMouseEvent
from maus.domain.session import (
    Action,
    Event,
    Grid,
    Header,
    MausDataMap,
    Metadata,
    with_checksum,
)
from maus.domain.timeline import TimelineEditor
from maus.platforms.base import Display, NativeBackend, NativeUnavailable

if TYPE_CHECKING:
    from maus.application.video import (
        RendererFactory,
        VideoCancelled,
        VideoOptions,
        VideoProgress,
        VideoResult,
    )


def empty_session(display: Display | None = None) -> MausDataMap:
    screen = display.screen if display else None
    return MausDataMap(
        Header(
            '1.0',
            datetime.now(UTC).isoformat(),
            0,
            (screen.width, screen.height) if screen else (1920, 1080),
            (screen.origin_x, screen.origin_y) if screen else (0, 0),
        ),
        (),
        Metadata((), '', ''),
    )


@dataclass(frozen=True, slots=True)
class _WorkerMessage:
    owner: threading.Thread
    callback: Callable[[], None]


class DesktopController(QObject):
    """One editor and at most one active native operation.

    Public commands run on the GUI thread. Workers communicate only through Qt
    queued signals; no worker touches a widget or edits the active document.
    Recording journals remain available until the corresponding document saves.
    """

    sessionChanged = Signal(object)
    playbackSessionChanged = Signal(object)
    selectionChanged = Signal(object)
    stateChanged = Signal(str, str)
    positionChanged = Signal(object)
    captureBatch = Signal(object)
    captureStarted = Signal(object)
    errorOccurred = Signal(str)
    _recordDone = Signal(object)
    _playDone = Signal(object)
    _workerFailed = Signal(str)
    _recordState = Signal(object)
    _videoProgress = Signal(object)
    _videoDone = Signal(object)
    _workerMessage = Signal(object)

    def __init__(
        self,
        backend: NativeBackend | None,
        displays: tuple[Display, ...],
        recovery_directory: Path,
        *,
        video_renderer_factory: RendererFactory | None = None,
    ) -> None:
        super().__init__()
        self.backend = backend
        self.displays = displays
        self.display = next((d for d in displays if d.primary), None)
        if self.display is None and displays:
            self.display = displays[0]
        self.editor = TimelineEditor(empty_session(self.display))
        self.document_generation = 1
        self.plugins = PluginManager()
        self.path: Path | None = None
        self.state = 'idle'
        self.position = 0
        self.recovery_directory = Path(recovery_directory)
        self._video_renderer_factory = video_renderer_factory
        self._journal: Path | None = None
        self._recovery_source: Path | None = None
        self._stop = threading.Event()
        self._control: PlaybackControl | None = None
        self._record_control: RecordingControl | None = None
        self._worker: threading.Thread | None = None
        self._startup_failure: str | None = None
        self._pending_completion: Callable[[], None] | None = None
        self._completion_timer = QTimer(self)
        self._completion_timer.setInterval(1)
        self._completion_timer.setSingleShot(True)
        self._completion_timer.timeout.connect(self._finish_pending)
        self._recordDone.connect(self._record_complete)
        self._playDone.connect(self._play_complete)
        self._workerFailed.connect(self._failed)
        self._recordState.connect(self._recording_state)
        self._videoProgress.connect(self._video_progress)
        self._videoDone.connect(self._video_complete)
        self._workerMessage.connect(self._dispatch_worker)

    @property
    def busy(self) -> bool:
        return self.state != 'idle'

    def _idle(self) -> None:
        if self.busy or (self._worker is not None and self._worker.is_alive()):
            raise ValueError('Stop the current operation before editing the session.')

    def _native(self) -> tuple[NativeBackend, Display]:
        if self.backend is None or self.display is None:
            raise NativeUnavailable('Select an available native display first.')
        return self.backend, self.display

    def _state(self, state: str, message: str) -> None:
        self.state = state
        self.stateChanged.emit(state, message)

    def _publish(self) -> None:
        self.sessionChanged.emit(self.editor.session)
        self.selectionChanged.emit(self.editor.selection)

    def _load_document(self, session: MausDataMap, *, saved: bool = True) -> None:
        # File names, checksums and session equality cannot identify a document
        # replacement. Saving/editing retain this generation; opening even an
        # identical session, recovery and completed recording advance it.
        self.editor.load(session, saved=saved)
        self.document_generation += 1

    def select_display(self, identifier: str) -> None:
        self._idle()
        self.display = next(d for d in self.displays if d.identifier == identifier)

    def new(self) -> None:
        self._idle()
        self._load_document(empty_session(self.display))
        self.path = None
        self._journal = None
        self._recovery_source = None
        self.seek(0)
        self._publish()

    def open(self, path: Path) -> None:
        self._idle()
        session = load_session(path)
        self._load_document(session)
        self.path = Path(path)
        self._journal = None
        self._recovery_source = None
        self.seek(0)
        self._publish()
        self._state('idle', f'Opened {self.path.name} · {len(session.events):,} events')

    def save(self, path: Path | None = None) -> None:
        self._idle()
        target = Path(path) if path is not None else self.path
        if target is None:
            raise ValueError('Choose a destination for this session.')
        self.check_destination(target)
        save_session(target, with_checksum(self.editor.session))
        self.path = target
        self.editor.mark_saved()
        if self._journal is not None:
            try:
                self._journal.unlink(missing_ok=True)
            except OSError as error:
                self.errorOccurred.emit(f'Saved, but recovery file remains: {error}')
            self._journal = None
        self._recovery_source = None
        self._publish()
        self._state('idle', f'Saved {target.name}')

    def check_destination(self, target: Path) -> None:
        """Protect a recovery source and hard-link aliases before any publication."""
        if self._recovery_source is not None and (
            target.resolve() == self._recovery_source.resolve()
            or (
                target.exists()
                and self._recovery_source.exists()
                and target.samefile(self._recovery_source)
            )
        ):
            raise ValueError('Save the recovered session to a separate destination.')

    def recover(self, path: Path) -> tuple[str, ...]:
        self._idle()
        recovered = read_recovery(path)
        self.adopt_recovery(recovered.session, path, owned_journal=True)
        return recovered.issues

    def adopt_recovery(
        self, session: MausDataMap, source: Path, *, owned_journal: bool = False
    ) -> None:
        self._idle()
        self._load_document(session, saved=False)
        self.path = None
        # Only our own journals can be removed after successful publication.
        candidate = Path(source).resolve()
        self._recovery_source = candidate
        self._journal = (
            candidate
            if owned_journal and candidate.parent == self.recovery_directory.resolve()
            else None
        )
        self.seek(0)
        self._publish()
        self._state('idle', 'Recovered observed events · save to keep this session')

    def edit(
        self, command: Callable[..., object], *args: object, **kwargs: object
    ) -> None:
        self._idle()
        previous = self.editor.session
        command(*args, **kwargs)
        # Undo and adopted proposals can shorten the document. Reconcile the
        # authoritative cursor before subscribers read the replacement session.
        position = min(max(0, self.position), self.editor.session.header.duration)
        position_changed = position != self.position
        self.position = position
        if self.editor.session is previous:
            message = 'No changes made'
            if self.editor.dirty:
                message += ' · unsaved changes remain'
        else:
            message = ' · '.join(self.editor.warnings) or (
                'Edited · unsaved changes'
                if self.editor.dirty
                else 'Edited · no unsaved changes'
            )
        self._publish()
        if position_changed:
            self.positionChanged.emit(self.position)
        self._state('idle', message)

    def select(self, identifiers: Iterable[str]) -> None:
        if not self.busy:
            self.editor.select(identifiers)
            self.selectionChanged.emit(self.editor.selection)

    def seek(self, position: int) -> None:
        if not self.busy:
            self.position = min(max(0, position), self.editor.session.header.duration)
            self.positionChanged.emit(self.position)

    def insert(self) -> None:
        self.edit(
            self.editor.insert,
            Event(
                str(uuid.uuid4()),
                self.position,
                Grid(0.5, 0.5),
                Action('move', 'left', ()),
            ),
        )

    def record(self, duration_ms: int | None = None) -> None:
        self._idle()
        backend, display = self._native()
        self.recovery_directory.mkdir(parents=True, exist_ok=True)
        journal_path = self.recovery_directory / f'{uuid.uuid4()}.maus-journal'
        self._stop = threading.Event()
        recording_control = RecordingControl()
        self._record_control = recording_control
        plugins = self.plugins.snapshot()

        def work() -> None:
            journal: RecordingJournal | None = None
            diagnostics: set[str] = set()
            try:

                def started(initial: MausDataMap) -> None:
                    nonlocal journal
                    journal = RecordingJournal(
                        journal_path,
                        initial.header,
                        initial.metadata,
                        trusted_producer=True,
                    )

                def progress(batch: tuple[Event, ...]) -> None:
                    assert journal is not None
                    for event in batch:
                        journal.append(event)
                    self._notify_worker(self.captureBatch.emit, batch)

                def preprocess(raw: RawMouseEvent) -> RawMouseEvent | None:
                    result = plugins.pre_capture(raw)
                    diagnostics.update(self._diagnostic_text(result.diagnostics))
                    return result.event

                session, stopped = record_session(
                    backend,
                    display,
                    duration_ms,
                    stop=self._stop,
                    on_progress=progress,
                    on_started=started,
                    on_live_started=lambda source: self._notify_worker(
                        self.captureStarted.emit, source
                    ),
                    preprocess=preprocess if plugins.plugins else None,
                    control=recording_control,
                    on_state=lambda state: self._notify_worker(
                        self._recordState.emit, state
                    ),
                )
                assert journal is not None
                journal.close(session.header.duration, metadata=session.metadata)
                transformed = plugins.transform('post_capture', session)
                diagnostics.update(self._diagnostic_text(transformed.diagnostics))
                if diagnostics:
                    self._notify_worker(
                        self.errorOccurred.emit, '\n'.join(sorted(diagnostics))
                    )
                self._notify_worker(
                    self._recordDone.emit,
                    (session, journal_path, stopped, transformed.session),
                )
            except Exception as error:
                if journal is not None:
                    try:
                        journal.abort()
                    except OSError as cleanup_error:
                        error.add_note(
                            f'Recovery journal cleanup also failed: {cleanup_error}'
                        )
                        for note in getattr(cleanup_error, '__notes__', ()):
                            error.add_note(note)
                details = '\n'.join((str(error), *getattr(error, '__notes__', ())))
                self._notify_worker(
                    self._workerFailed.emit,
                    f'{details}\n'
                    'Observed events can be inspected in Recover recording.',
                )

        self._state('recording', 'Recording requested · waiting for native mouse input')
        self._start_worker(work, 'maus-recording')

    def pause_recording(self) -> None:
        if self._record_control is None or not self.state.startswith('recording'):
            return
        if self._record_control.snapshot().mode in ('recording', 'resume_pending'):
            self._record_control.pause()
        else:
            self._record_control.resume()

    @Slot(object)
    def _recording_state(self, value: RecordingState) -> None:
        if value.mode == 'stopped' or self.state == 'stopping':
            return
        states = {
            'recording': ('recording', 'Recording native mouse input'),
            'pause_pending': (
                'recording_pause_pending',
                'Pause requested · finish the held mouse gesture',
            ),
            'paused': (
                'recording_paused',
                'Recording paused · Resume continues the timeline',
            ),
            'resume_pending': (
                'recording_resume_pending',
                'Resume requested · release held mouse buttons first',
            ),
        }
        state, message = states[value.mode]
        self._state(state, message)

    def play(self, options: PlaybackOptions | None = None) -> None:
        if self.state == 'playing' and self._control:
            self._control.pause()
            self._state('paused', 'Paused · held input is released on Stop')
            return
        if self.state == 'paused' and self._control:
            self._control.resume()
            self._state('playing', 'Playing · Escape stops playback')
            return
        self._idle()
        backend, display = self._native()
        session = self.editor.session
        if not session.events:
            raise ValueError('Record or open a session before playing.')
        options = options or PlaybackOptions(start_ms=self.position)
        control = PlaybackControl()
        self._control = control
        plugins = self.plugins.snapshot()

        def work() -> None:
            try:
                transformed = plugins.transform('pre_playback', session)
                self._notify_worker(
                    self.playbackSessionChanged.emit, transformed.session
                )
                if transformed.diagnostics:
                    self._notify_worker(
                        self.errorOccurred.emit,
                        '\n'.join(self._diagnostic_text(transformed.diagnostics)),
                    )
                # Explicit fixed range retains its values. A full session uses
                # the transformed duration after an enabled time transform.
                result = PlaybackEngine(backend).run(
                    transformed.session,
                    options,
                    control,
                    on_progress=lambda position: self._notify_worker(
                        self._playback_position, position
                    ),
                    screen=display.screen,
                )
                self._notify_worker(self._playDone.emit, result)
            except Exception as error:
                self._notify_worker(self._workerFailed.emit, str(error))

        self._state('playing', 'Playing · Escape stops playback')
        self._start_worker(work, 'maus-playback')

    def _playback_position(self, position: int) -> None:
        # Owned worker delivery reaches this on the controller thread. Keep the
        # preview's actual position until restoration clamps to the source.
        self.position = position
        self.positionChanged.emit(position)

    def _start_worker(self, work: Callable[[], None], name: str) -> None:
        startup_decided, startup_cancelled = threading.Event(), threading.Event()

        def guarded_work() -> None:
            startup_decided.wait()
            if not startup_cancelled.is_set():
                work()

        try:
            self._worker = threading.Thread(target=guarded_work, name=name, daemon=True)
            self._worker.start()
        except BaseException as error:
            startup_cancelled.set()
            startup_decided.set()
            if self._worker is not None and self._worker.is_alive():
                # start() may raise after the OS thread is running. Keep this
                # confirmed owner until exit, and reject any late success result.
                self._stop.set()
                if self._control is not None:
                    self._control.stop()
                message = f'Could not start the native worker: {error}'
                self._startup_failure = message
                self._pending_completion = lambda: self._failed(message)
                self._completion_timer.start()
                self._state('stopping', 'Worker startup failed · waiting for cleanup')
                raise
            # A delayed bootstrap may still exist before Thread acknowledges it.
            # Its cancelled gate prevents application work or queued callbacks.
            self._worker = None
            self._control = None
            self._record_control = None
            self._state('idle', 'Could not start the native worker')
            raise
        else:
            startup_decided.set()

    def _notify_worker(self, callback: Callable[..., None], *args: object) -> None:
        self._workerMessage.emit(
            _WorkerMessage(threading.current_thread(), partial(callback, *args))
        )

    @Slot(object)
    def _dispatch_worker(self, message: _WorkerMessage) -> None:
        # Results, previews, progress and diagnostics can remain queued after a
        # failed start is finalized. They belong only to the emitting operation.
        if message.owner is self._worker:
            message.callback()

    def _defer_completion(self, completion: Callable[[], None]) -> bool:
        # A queued result can reach the owner before the emitting worker has
        # returned. Retain ownership until it exits, then enable new commands.
        if self._worker is not None and self._worker.is_alive():
            self._pending_completion = completion
            self._completion_timer.start()
            return True
        self._worker = None
        if self._startup_failure is not None:
            message, self._startup_failure = self._startup_failure, None
            self._failed(message)
            return True
        return False

    @Slot()
    def _finish_pending(self) -> None:
        completion, self._pending_completion = self._pending_completion, None
        if completion is not None:
            completion()

    def export_video(self, path: Path, options: VideoOptions | None = None) -> None:
        from maus.application.video import VideoCancelled, VideoOptions, export_video

        self._idle()
        self.check_destination(path)
        if self.path is not None and path.resolve() == self.path.resolve():
            raise ValueError('Choose a separate file for the MP4 visualization.')
        session = self.editor.session
        options = options or VideoOptions()
        self._stop = threading.Event()
        stop = self._stop

        def work() -> None:
            try:
                result = export_video(
                    session,
                    path,
                    options,
                    stop=stop,
                    on_progress=lambda progress: self._notify_worker(
                        self._videoProgress.emit, progress
                    ),
                    renderer_factory=self._video_renderer_factory,
                )
                self._notify_worker(self._videoDone.emit, result)
            except VideoCancelled as error:
                self._notify_worker(self._videoDone.emit, error)
            except Exception as error:
                self._notify_worker(self._workerFailed.emit, str(error))

        self._state('exporting', 'Rendering MP4 movement visualization · Stop cancels')
        self._start_worker(work, 'maus-video-export')

    @Slot(object)
    def _video_progress(self, progress: VideoProgress) -> None:
        if self.state != 'stopping':
            self._state(
                'exporting',
                f'MP4 {progress.phase} · '
                f'{progress.frames_written:,}/{progress.total_frames:,} frames',
            )

    @Slot(object)
    def _video_complete(self, result: VideoResult | VideoCancelled | None) -> None:
        from maus.application.video import VideoCancelled

        if self._defer_completion(lambda: self._video_complete(result)):
            return
        if isinstance(result, VideoCancelled):
            if result.cleanup_errors:
                self.errorOccurred.emit(
                    'MP4 export cancelled · ' + ' · '.join(result.cleanup_errors)
                )
            result = None
        message = (
            f'Exported {result.path.name}'
            if result
            else 'MP4 export cancelled · destination unchanged'
        )
        if result is not None and result.notification_error:
            self.errorOccurred.emit(
                f'Video exported, but progress notification failed: '
                f'{result.notification_error}'
            )
        self._state('idle', message)

    @staticmethod
    def _diagnostic_text(values: tuple[PluginDiagnostic, ...]) -> tuple[str, ...]:
        return tuple(f'{d.plugin} ({d.hook}): {d.message}' for d in values)

    def stop(self) -> None:
        if self.busy:
            self._stop.set()
            if self._control is not None:
                self._control.stop()
            self._state('stopping', 'Stopping · waiting for native cleanup')

    def shutdown(self, timeout: float = 3.0) -> bool:
        self.stop()
        if self._worker is not None:
            self._worker.join(timeout)
            if self._worker.is_alive():
                return False
        self._finish_pending()
        return True

    @Slot(object)
    def _record_complete(
        self, result: tuple[MausDataMap, Path, bool, MausDataMap]
    ) -> None:
        if self._defer_completion(lambda: self._record_complete(result)):
            return
        session, path, _, transformed = result
        self._record_control = None
        self._load_document(session, saved=False)
        self.editor.apply_session(transformed, 'Apply recording plugins')
        self.path = None
        self._journal = path
        self._recovery_source = path
        self.position = 0
        self._publish()
        self.positionChanged.emit(0)
        self._state(
            'idle',
            f'Recorded {len(session.events):,} events · save to keep this session',
        )

    @Slot(object)
    def _play_complete(self, result: PlaybackResult) -> None:
        if self._defer_completion(lambda: self._play_complete(result)):
            return
        self.position = result.position_ms
        self._control = None
        self._restore_playback_view()
        self._state(
            'idle',
            f'Playback {result.status} · {result.events_dispatched:,} events sent',
        )

    @Slot(str)
    def _failed(self, message: str) -> None:
        if self._defer_completion(lambda: self._failed(message)):
            return
        was_playback = self._control is not None
        self._control = None
        self._record_control = None
        if was_playback:
            self._restore_playback_view()
        else:
            self._publish()
        self.errorOccurred.emit(message)
        self._state('idle', 'Operation failed · details available')

    def _restore_playback_view(self) -> None:
        original = self.editor.session
        self.position = min(max(0, self.position), original.header.duration)
        self.playbackSessionChanged.emit(original)
        self.selectionChanged.emit(self.editor.selection)
        self.positionChanged.emit(self.position)
