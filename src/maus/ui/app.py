"""Desktop composition root. Importing this module never creates an application."""

from __future__ import annotations

import argparse
import importlib
import sys
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QStandardPaths, QTimer, Slot
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QInputDialog,
    QMenu,
    QMessageBox,
)

from maus.application.controller import DesktopController, empty_session
from maus.application.playback import PlaybackOptions
from maus.application.storage import load_session
from maus.domain.session import Event, MausDataMap
from maus.platforms import get_backend
from maus.platforms.base import NativeError
from maus.ui.extensions import ExtensionActions
from maus.ui.merge import MergeDialog
from maus.ui.overlay import BerryOverlay
from maus.ui.recovery import RecoveryActions
from maus.ui.session_details import SessionDetailsDialog
from maus.ui.theme import apply_theme
from maus.ui.window import MainWindow

SESSION_FILTER = 'Mouse sessions (*.maus *.maus.json *.json);;All files (*)'


class DesktopApplication(QObject):
    """View wiring and user decisions; controller owns all document operations."""

    def __init__(self, controller: DesktopController) -> None:
        super().__init__()
        self.controller = controller
        self.window = MainWindow()
        self.overlay = BerryOverlay()
        self._speed = 1.0
        self._loop = False
        self._range: tuple[int, int] | None = None
        self._document_generation = controller.document_generation
        self._close_after_stop = False
        self._recorded_count = 0
        self._capture_position = 0
        self._capture_readout = QTimer(self)
        self._capture_readout.setSingleShot(True)
        self._capture_readout.setInterval(100)
        self._capture_readout.timeout.connect(self._flush_capture_readout)
        self._last_state = 'idle'
        self.window.installEventFilter(self)
        self._wire()
        self._menus()
        self.extensions = ExtensionActions(self)
        self.recovery_actions = RecoveryActions(self)
        primary = controller.display
        self.window.populate_displays(
            (d.identifier, d.name) for d in controller.displays
        )
        if primary:
            self.window.display_combo.setCurrentIndex(
                self.window.display_combo.findData(primary.identifier)
            )
        self._session(controller.editor.session)
        self._display()

    def attempt(self, action: Callable[[], object]) -> bool:
        try:
            self.window.show_error('')
            action()
            return True
        except (OSError, ValueError, RuntimeError, StopIteration) as error:
            self.window.show_error(str(error))
            return False

    def _wire(self) -> None:
        c, w = self.controller, self.window
        c.sessionChanged.connect(self._session)
        c.playbackSessionChanged.connect(self._playback_session)
        c.selectionChanged.connect(w.set_selection)
        c.selectionChanged.connect(self.overlay.set_selection)
        c.stateChanged.connect(self._state)
        c.positionChanged.connect(w.set_position)
        c.positionChanged.connect(self.overlay.set_position)
        c.captureBatch.connect(self._capture)
        c.errorOccurred.connect(w.show_error)
        w.openRequested.connect(self.open)
        w.saveRequested.connect(self.save)
        w.recordRequested.connect(self.record)
        w.recordingPauseRequested.connect(c.pause_recording)
        w.playRequested.connect(self.play)
        w.stopRequested.connect(c.stop)
        w.undoRequested.connect(lambda: self.attempt(lambda: c.edit(c.editor.undo)))
        w.redoRequested.connect(lambda: self.attempt(lambda: c.edit(c.editor.redo)))
        w.deleteRequested.connect(
            lambda: self.attempt(lambda: c.edit(c.editor.delete, c.editor.selection))
        )
        w.insertRequested.connect(lambda: self.attempt(c.insert))
        w.mergeRequested.connect(self.merge)
        w.eventUpdated.connect(
            lambda identifier, values: self.attempt(
                lambda: c.edit(c.editor.update, identifier, **values)
            )
        )
        w.timeline.selectionChanged.connect(c.select)
        w.timeline.seekRequested.connect(c.seek)
        w.timeline.shiftRequested.connect(
            lambda ids, delta: self.attempt(
                lambda: c.edit(c.editor.shift, ids, delta, snap_ms=0)
            )
        )
        w.displayChanged.connect(
            lambda identifier: self.attempt(lambda: c.select_display(identifier))
        )
        w.displayChanged.connect(self._display)
        w.overlayVisibilityChanged.connect(self.overlay.setVisible)
        w.overlayEditingChanged.connect(self.overlay.set_editing)
        w.overlayOpacityChanged.connect(self.overlay.set_opacity)
        w.overlayGridChanged.connect(self.overlay.set_grid_visible)
        w.highContrastChanged.connect(self.overlay.set_high_contrast)
        w.nodeSizeChanged.connect(self.overlay.set_node_size)
        w.pathWidthChanged.connect(self.overlay.set_path_width)
        w.speedChanged.connect(self._set_speed)
        w.loopChanged.connect(self._set_loop)
        self.overlay.nodeMoved.connect(
            lambda identifier, grid: self.attempt(
                lambda: c.edit(c.editor.update, identifier, grid=grid)
            )
        )
        self.overlay.editingShortcutRequested.connect(self._overlay_shortcut)
        self.overlay.editingExitRequested.connect(self._exit_overlay_editing)
        self.overlay.selectionChanged.connect(c.select)

    @Slot()
    def _exit_overlay_editing(self) -> None:
        self.window.overlay_edit_check.setChecked(False)
        self.overlay.set_editing(False)
        self.window.activateWindow()
        self.window.timeline.setFocus()

    @Slot(str)
    def _overlay_shortcut(self, action: str) -> None:
        if self.controller.busy:
            return
        if action == 'properties':
            self._exit_overlay_editing()
            self.window.timeline.propertiesRequested.emit()
            return
        commands = {
            'undo': lambda: self.controller.edit(self.controller.editor.undo),
            'redo': lambda: self.controller.edit(self.controller.editor.redo),
            'delete': lambda: self.controller.edit(
                self.controller.editor.delete, self.controller.editor.selection
            ),
        }
        if action in commands:
            self.attempt(commands[action])
            if sys.platform == 'win32' and self.overlay._hit_surface is None:
                self._exit_overlay_editing()

    def _menus(self) -> None:
        menus = [
            menu
            for action in self.window.menuBar().actions()
            if isinstance(menu := action.menu(), QMenu)
        ]
        file_menu, edit_menu = menus[:2]
        for menu, title, method, shortcut in (
            (file_menu, 'New session', self.new, QKeySequence.StandardKey.New),
            (
                file_menu,
                'Save as…',
                lambda: self.save(choose=True),
                QKeySequence.StandardKey.SaveAs,
            ),
            (file_menu, 'Recover recording…', self.recover, None),
            (edit_menu, 'Scale selected times…', self.scale, None),
            (edit_menu, 'Space selected events…', self.space, None),
            (edit_menu, 'Session details…', self.metadata, None),
        ):
            action = QAction(title, self.window)
            if shortcut is not None:
                action.setShortcut(shortcut)
            action.triggered.connect(method)
            menu.addAction(action)
        playback = self.window.menuBar().addMenu('Playback')
        playback.addAction('Set range…').triggered.connect(self.set_range)
        playback.addAction('Use full session').triggered.connect(self.clear_range)
        help_menu = self.window.menuBar().addMenu('Help')
        help_menu.addAction('Using StrawberryMaus').triggered.connect(self.help)

    def _set_speed(self, value: float) -> None:
        self._speed = value

    def _set_loop(self, value: bool) -> None:
        self._loop = value

    @Slot()
    def _display(self) -> None:
        display = self.controller.display
        screens = QApplication.screens()
        if display and screens:
            screen = next(
                (s for s in screens if s.name() in (display.identifier, display.name)),
                None,
            )
            if screen is None:
                # Quartz uses display IDs while Qt exposes the display's friendly
                # name. Geometry in logical coordinates disambiguates that case.
                screen = next(
                    (
                        s
                        for s in screens
                        if s.geometry().x() == display.screen.origin_x
                        and s.geometry().y() == display.screen.origin_y
                    ),
                    None,
                )
            if screen is not None:
                self.overlay.set_screen(screen, native_screen=display.screen)
            else:
                self.window.show_error(
                    'Display geometry could not be matched to the overlay. '
                    'Reopen after changing display settings.'
                )

    @Slot(object)
    def _playback_session(self, session: MausDataMap) -> None:
        self.window.update_session(session)
        self.overlay.set_session(session)

    @Slot(object)
    def _session(self, session: MausDataMap) -> None:
        self._capture_readout.stop()
        if self._document_generation != self.controller.document_generation:
            self._range = None
            self._document_generation = self.controller.document_generation
        self.window.update_session(session)
        self.overlay.set_session(session)
        editor = self.controller.editor
        self.window.set_history(editor.can_undo, editor.can_redo)
        name = self.controller.path.name if self.controller.path else 'Untitled'
        self.window.setWindowTitle(
            f'{name}{" *" if editor.dirty else ""} — StrawberryMaus'
        )
        if self._range and self._range[1] > session.header.duration:
            self._range = None

    @Slot(str, str)
    def _state(self, state: str, message: str) -> None:
        if state == 'idle':
            self._capture_readout.stop()
        self.window.set_state(state, message)
        previous, self._last_state = self._last_state, state
        if state == 'recording' and previous == 'idle':
            self._recorded_count = 0
            self.window.timeline.set_session(empty_session(self.controller.display))
            self.overlay.set_session(empty_session(self.controller.display))
            self.overlay.set_editing(False)
        if state in ('playing', 'paused', 'stopping'):
            self.window.overlay_edit_check.setChecked(False)
            self.overlay.set_editing(False)
        if state == 'idle' and self._close_after_stop:
            self._close_after_stop = False
            QTimer.singleShot(0, self.window.close)

    @Slot(object)
    def _capture(self, batch: tuple[Event, ...]) -> None:
        if batch:
            self._recorded_count += len(batch)
            self.window.timeline.append_events(batch, batch[-1].time)
            self.window.timeline.set_position(batch[-1].time)
            self.overlay.show_capture_batch(batch)
            # Event markers and the playhead update immediately. Numeric readouts
            # refresh at most10Hz, avoiding text layout on every native sample.
            self._capture_position = batch[-1].time
            if not self._capture_readout.isActive():
                self._capture_readout.start()
            if self.controller.state == 'recording' and self._recorded_count == len(
                batch
            ):
                self.window.status_label.setText(
                    'Recording native mouse input · Stop finishes the session'
                )

    @Slot()
    def _flush_capture_readout(self) -> None:
        self.window.session_label.setText(f'{self._recorded_count:,} events')
        self.window.position_label.setText(f'{self._capture_position / 1000:.3f} s')

    def _discard_or_save(self) -> bool:
        if self.controller.busy:
            self.window.show_error('Stop the current operation first.')
            return False
        if not self.controller.editor.dirty:
            return True
        answer = QMessageBox.question(
            self.window,
            'Unsaved session',
            'Save changes to this session?',
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )
        if answer == QMessageBox.StandardButton.Save:
            return self.save()
        return answer == QMessageBox.StandardButton.Discard

    def new(self) -> None:
        if self._discard_or_save():
            self.attempt(self.controller.new)

    def open(self) -> None:
        if not self._discard_or_save():
            return
        path, _ = QFileDialog.getOpenFileName(
            self.window, 'Open session', '', SESSION_FILTER
        )
        if path:
            self.attempt(lambda: self.controller.open(Path(path)))

    def save(self, *, choose: bool = False) -> bool:
        path = self.controller.path
        if choose or path is None:
            chosen, _ = QFileDialog.getSaveFileName(
                self.window,
                'Save session',
                str(path or 'Untitled.maus'),
                SESSION_FILTER,
            )
            if not chosen:
                return False
            path = Path(chosen)
        return self.attempt(lambda: self.controller.save(path))

    def record(self) -> None:
        if self.controller.state.startswith('recording'):
            self.controller.stop()
        elif self._discard_or_save():
            self.attempt(self.controller.record)

    def play(self) -> None:
        start, end = self._range or (self.controller.position, None)
        if (
            self._range is None
            and start >= self.controller.editor.session.header.duration
        ):
            start = 0
        self.attempt(
            lambda: self.controller.play(
                PlaybackOptions(self._speed, start, end, self._loop)
            )
        )

    def merge(self) -> None:
        if self.controller.busy:
            self.window.show_error('Stop the current operation before merging.')
            return
        path, _ = QFileDialog.getOpenFileName(
            self.window, 'Merge another session', '', SESSION_FILTER
        )
        if path:

            def review() -> None:
                editor = self.controller.editor
                target = next(
                    (
                        event.time
                        for event in editor.session.events
                        if event.id in editor.selection
                    ),
                    self.controller.position,
                )
                dialog = MergeDialog(
                    self.window, editor.session, load_session(Path(path)), target
                )
                if (
                    dialog.exec() == QDialog.DialogCode.Accepted
                    and dialog.proposal is not None
                ):
                    self.controller.edit(
                        editor.apply_session,
                        dialog.proposal.apply(editor.session),
                        'Merged session',
                    )

            self.attempt(review)

    def recover(self) -> None:
        if not self._discard_or_save():
            return
        path, _ = QFileDialog.getOpenFileName(
            self.window,
            'Recover observed recording events',
            str(self.controller.recovery_directory),
            'Recording journals (*.maus-journal)',
        )
        if path:

            def load() -> None:
                issues = self.controller.recover(Path(path))
                if issues:
                    QMessageBox.information(
                        self.window, 'Recovery observations', '\n'.join(issues)
                    )

            self.attempt(load)

    def scale(self) -> None:
        value, accepted = QInputDialog.getDouble(
            self.window,
            'Scale selected times',
            'Time multiplier around first selected event',
            1,
            0.001,
            1000,
            3,
        )
        if accepted:
            self.attempt(
                lambda: self.controller.edit(
                    self.controller.editor.scale,
                    self.controller.editor.selection,
                    value,
                )
            )

    def space(self) -> None:
        value, accepted = QInputDialog.getInt(
            self.window,
            'Space selected events',
            'Milliseconds between events',
            100,
            1,
            2**31 - 1,
        )
        if accepted:
            self.attempt(
                lambda: self.controller.edit(
                    self.controller.editor.space,
                    self.controller.editor.selection,
                    value,
                )
            )

    def metadata(self) -> None:
        dialog = SessionDetailsDialog(
            self.window, self.controller.editor.session.metadata
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.attempt(
                lambda: self.controller.edit(
                    self.controller.editor.set_metadata,
                    dialog.result_metadata(),
                )
            )

    def set_range(self) -> None:
        duration = self.controller.editor.session.header.duration
        text, accepted = QInputDialog.getText(
            self.window,
            'Playback range',
            'Start,end in milliseconds (both included)',
            text=f'0,{duration}',
        )
        if accepted:

            def apply() -> None:
                start, end = (int(value.strip()) for value in text.split(','))
                PlaybackOptions(start_ms=start, end_ms=end)
                if end > duration:
                    raise ValueError('Range exceeds the session duration.')
                self._range = start, end
                self.window.status_label.setText(f'Playback range {start:,}–{end:,} ms')

            self.attempt(apply)

    def clear_range(self) -> None:
        self._range = None
        self.controller.seek(0)
        self.window.status_label.setText('Playback range: full session')

    def help(self) -> None:
        QMessageBox.information(
            self.window,
            'Using StrawberryMaus',
            'Choose a display and Record. Stop keeps the observed session '
            'ready to edit.\n\n'
            'Select timeline nodes; Shift-drag selects several. Drag to move in time, '
            'or use Event properties for precise time, position and button changes. '
            'Overlay editing moves selected screen positions.\n\n'
            'Save writes a portable .maus session. Space plays or pauses; Escape stops '
            'playback and releases input owned by StrawberryMaus. Playback sends real '
            'mouse input to the chosen display.\n\n'
            'On macOS grant Input Monitoring for capture and Accessibility '
            'for playback '
            'to the application that launches StrawberryMaus, then restart it.\n'
            'Windows playback into elevated applications requires '
            'matching privileges.\n\n'
            'Recordings stay on this computer. File → Recover recording opens journals '
            'left by unsaved or interrupted recordings.',
        )

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.window and event.type() == QEvent.Type.Close:
            if self.controller.busy:
                self._close_after_stop = True
                self.controller.stop()
                event.ignore()
                return True
            if not self._discard_or_save():
                event.ignore()
                return True
            if not self.controller.shutdown():
                self.window.show_error(
                    'Native cleanup is still running. Please wait before closing.'
                )
                event.ignore()
                return True
            self.overlay.close()
        return super().eventFilter(watched, event)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='StrawberryMaus desktop editor')
    parser.add_argument('session', nargs='?', type=Path)
    parser.add_argument(
        '--smoke-test',
        action='store_true',
        help='Show the empty desktop briefly, without recording or playback',
    )
    args = parser.parse_args(argv)
    error = ''
    backend, displays = None, ()
    try:
        if args.smoke_test and sys.platform == 'darwin':
            # Frozen smoke must verify dynamically loaded playback dependencies
            # even though it deliberately injects no input or permission prompt.
            importlib.import_module('Quartz')
            importlib.import_module('ApplicationServices')
        # WindowsBackend establishes physical DPI coordinates before QApplication.
        backend = get_backend()
        displays = backend.displays()
    except (NativeError, ImportError) as failure:
        error = str(failure)
    if error and args.smoke_test and sys.platform in ('win32', 'darwin'):
        print(f'Desktop native initialization failed: {error}', file=sys.stderr)
        return 1
    instance = QApplication.instance()
    app = (
        instance if isinstance(instance, QApplication) else QApplication([sys.argv[0]])
    )
    app.setApplicationName('StrawberryMaus')
    app.setOrganizationName('MIVIM')
    apply_theme(app)
    recovery = (
        Path(
            QStandardPaths.writableLocation(
                QStandardPaths.StandardLocation.AppLocalDataLocation
            )
        )
        / 'recovery'
    )
    desktop = DesktopApplication(DesktopController(backend, displays, recovery))
    if error:
        desktop.window.show_error(error)
    if args.session:
        desktop.attempt(lambda: desktop.controller.open(args.session))
    desktop.window.show()
    if args.smoke_test:
        QTimer.singleShot(200, desktop.window.close)
    try:
        return app.exec()
    finally:
        desktop.controller.shutdown()
        desktop.overlay.close()


if __name__ == '__main__':
    raise SystemExit(main())
