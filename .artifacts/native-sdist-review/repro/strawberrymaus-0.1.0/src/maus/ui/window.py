"""Compact native controls around BerryTimeline; emits controller intentions."""

from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import QEvent, QObject, Qt, Signal, SignalInstance
from PySide6.QtGui import QAction, QCloseEvent, QKeyEvent, QKeySequence
from PySide6.QtWidgets import (
    QAbstractButton,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QPushButton,
    QScrollBar,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from maus.domain.session import Action, Grid, MausDataMap
from maus.ui.event_index import EventLookup
from maus.ui.timeline import ZOOM_WINDOWS, TimelineView


class MainWindow(QMainWindow):
    openRequested = Signal()
    saveRequested = Signal()
    recordRequested = Signal()
    recordingPauseRequested = Signal()
    playRequested = Signal()
    stopRequested = Signal()
    undoRequested = Signal()
    redoRequested = Signal()
    deleteRequested = Signal()
    insertRequested = Signal()
    mergeRequested = Signal()
    closeRequested = Signal()
    eventUpdated = Signal(str, object)
    displayChanged = Signal(str)
    overlayVisibilityChanged = Signal(bool)
    overlayEditingChanged = Signal(bool)
    overlayOpacityChanged = Signal(float)
    overlayGridChanged = Signal(bool)
    highContrastChanged = Signal(bool)
    nodeSizeChanged = Signal(float)
    pathWidthChanged = Signal(float)
    speedChanged = Signal(float)
    loopChanged = Signal(bool)
    exportRequested = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle('StrawberryMaus')
        self.resize(1020, 560)
        self.setMinimumSize(850, 500)
        self._session: MausDataMap | None = None
        self._by_id = EventLookup(())
        self._selection: frozenset[str] = frozenset()
        self._state = 'idle'
        self._updating = False
        self._can_undo = self._can_redo = False
        self._actions: dict[str, QAction] = {}
        self._node_size = 12.0
        self._path_width = 1.0
        self._make_menus()
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(18, 12, 18, 12)
        layout.setSpacing(14)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.open_button = self._button('Open', self.openRequested)
        self.save_button = self._button('Save', self.saveRequested)
        self.record_button = self._button('Record', self.recordRequested)
        self.record_button.setObjectName('recordButton')
        self.record_pause_button = self._button(
            'Pause recording', self.recordingPauseRequested
        )
        self.play_button = self._button('Play', self.playRequested)
        self.stop_button = self._button('Stop', self.stopRequested)
        for button in (
            self.open_button,
            self.save_button,
            self.record_button,
            self.record_pause_button,
            self.play_button,
            self.stop_button,
        ):
            toolbar.addWidget(button)
        toolbar.addStretch()
        self.display_combo = QComboBox()
        self.display_combo.setMinimumWidth(150)
        self.display_combo.setAccessibleName('Target display')
        self.display_combo.currentIndexChanged.connect(self._display_changed)
        toolbar.addWidget(self.display_combo)
        self.overlay_check = QCheckBox('Overlay')
        self.overlay_check.toggled.connect(self.overlayVisibilityChanged.emit)
        toolbar.addWidget(self.overlay_check)
        layout.addLayout(toolbar)
        body = QHBoxLayout()
        body.setSpacing(18)
        timeline_column = QVBoxLayout()
        heading = QHBoxLayout()
        title = QLabel('BerryTimeline')
        title.setStyleSheet('font-size: 21px; font-weight: 600;')
        heading.addWidget(title)
        heading.addStretch()
        self.session_label = QLabel('No session')
        self.session_label.setObjectName('mutedLabel')
        heading.addWidget(self.session_label)
        timeline_column.addLayout(heading)
        self.timeline = TimelineView()
        self.timeline.propertiesRequested.connect(self._focus_properties)
        self.highContrastChanged.connect(self.timeline.set_high_contrast)
        self.nodeSizeChanged.connect(self.timeline.set_node_size)
        self.pathWidthChanged.connect(self.timeline.set_path_width)
        timeline_column.addWidget(self.timeline, 1)
        self.offset_scroll = QScrollBar(Qt.Orientation.Horizontal)
        self.offset_scroll.setAccessibleName('Timeline visible range')
        self.offset_scroll.valueChanged.connect(self.timeline.set_offset)
        self.timeline.viewChanged.connect(self._view_changed)
        timeline_column.addWidget(self.offset_scroll)
        transport = QHBoxLayout()
        self.position_label = QLabel('0.000 s')
        self.position_label.setMinimumWidth(80)
        transport.addWidget(self.position_label)
        transport.addStretch()
        self.speed_combo = QComboBox()
        for speed in (0.25, 0.5, 1.0, 2.0, 4.0):
            self.speed_combo.addItem(f'{speed:g}×', speed)
        self.speed_combo.setCurrentIndex(2)
        self.speed_combo.setAccessibleName('Playback speed')
        self.speed_combo.currentIndexChanged.connect(
            lambda: self.speedChanged.emit(float(self.speed_combo.currentData()))
        )
        transport.addWidget(self.speed_combo)
        self.loop_check = QCheckBox('Loop')
        self.loop_check.toggled.connect(self.loopChanged.emit)
        transport.addWidget(self.loop_check)
        transport.addSpacing(10)
        self.snap_combo = QComboBox()
        for milliseconds in (0, 1, 10, 50, 100):
            self.snap_combo.addItem(
                'Snap off' if not milliseconds else f'Snap {milliseconds} ms',
                milliseconds,
            )
        self.snap_combo.setCurrentIndex(2)
        self.snap_combo.setAccessibleName('Time snapping interval')
        self.snap_combo.currentIndexChanged.connect(
            lambda: setattr(self.timeline, 'snap_ms', self.snap_combo.currentData())
        )
        transport.addWidget(self.snap_combo)
        self.zoom_combo = QComboBox()
        for window in ZOOM_WINDOWS:
            self.zoom_combo.addItem(
                f'{window // 1000}s' if window < 60000 else f'{window // 60000}m',
                window,
            )
        self.zoom_combo.setCurrentIndex(1)
        self.zoom_combo.setAccessibleName('Timeline zoom window')
        self.zoom_combo.currentIndexChanged.connect(
            lambda: self.timeline.set_zoom(self.zoom_combo.currentData())
        )
        transport.addWidget(self.zoom_combo)
        timeline_column.addLayout(transport)
        body.addLayout(timeline_column, 1)
        body.addWidget(self._make_properties())
        layout.addLayout(body, 1)
        overlay_controls = QHBoxLayout()
        self.overlay_edit_check = QCheckBox('Edit on overlay')
        self.overlay_edit_check.toggled.connect(self.overlayEditingChanged.emit)
        overlay_controls.addWidget(self.overlay_edit_check)
        self.grid_check = QCheckBox('Grid')
        self.grid_check.setChecked(True)
        self.grid_check.toggled.connect(self.overlayGridChanged.emit)
        overlay_controls.addWidget(self.grid_check)
        overlay_controls.addWidget(QLabel('Opacity'))
        self.opacity_slider = QSlider(Qt.Orientation.Horizontal)
        self.opacity_slider.setRange(10, 100)
        self.opacity_slider.setValue(75)
        self.opacity_slider.setMaximumWidth(95)
        self.opacity_slider.setAccessibleName('Overlay opacity')
        self.opacity_slider.valueChanged.connect(
            lambda value: self.overlayOpacityChanged.emit(value / 100)
        )
        self.highContrastChanged.connect(
            lambda enabled: self.opacity_slider.setEnabled(not enabled)
        )
        self.opacity_slider.setToolTip(
            'High contrast uses opaque marks with black and white outlines.'
        )
        overlay_controls.addWidget(self.opacity_slider)
        overlay_controls.addStretch()
        hint = QLabel('Shift-drag to select   •   Arrows to navigate')
        hint.setObjectName('mutedLabel')
        overlay_controls.addWidget(hint)
        layout.addLayout(overlay_controls)
        self.error_label = QLabel()
        self.error_label.setObjectName('errorLabel')
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        layout.addWidget(self.error_label)
        self.status_label = QLabel('Choose a display, then record or open a session.')
        self.status_label.setObjectName('statusLabel')
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        self.timeline.selectionChanged.connect(self.set_selection)
        for button in self.findChildren(QAbstractButton):
            button.installEventFilter(self)
        self._sync_enabled()

    def _button(self, title: str, signal: SignalInstance) -> QPushButton:
        button = QPushButton(title)
        button.clicked.connect(signal.emit)
        return button

    def _make_menus(self) -> None:
        file_menu = self.menuBar().addMenu('File')
        edit_menu = self.menuBar().addMenu('Edit')
        entries = (
            ('Open', self.openRequested, QKeySequence.StandardKey.Open, file_menu),
            ('Save', self.saveRequested, QKeySequence.StandardKey.Save, file_menu),
            ('Undo', self.undoRequested, QKeySequence.StandardKey.Undo, edit_menu),
            ('Redo', self.redoRequested, QKeySequence.StandardKey.Redo, edit_menu),
            (
                'Delete',
                self.deleteRequested,
                QKeySequence.StandardKey.Delete,
                edit_menu,
            ),
        )
        for label, signal, shortcut, menu in entries:
            action = QAction(label, self)
            action.setShortcut(shortcut)
            action.triggered.connect(signal.emit)
            menu.addAction(action)
            self._actions[label] = action
        for label, signal in (
            ('Insert event', self.insertRequested),
            ('Merge sessions', self.mergeRequested),
        ):
            action = edit_menu.addAction(label)
            action.triggered.connect(signal.emit)
            self._actions[label] = action
        export_menu = file_menu.addMenu('Export')
        for format_, label in (
            ('maus', '.maus session'),
            ('json', 'JSON'),
            ('applescript', 'AppleScript'),
            ('mp4', 'MP4 visualization'),
        ):
            action = export_menu.addAction(label)
            action.triggered.connect(
                lambda checked=False, value=format_: self.exportRequested.emit(value)
            )
        for label, shortcut, signal in (
            ('Record', 'Ctrl+R', self.recordRequested),
            ('Play or pause', 'Space', self.playRequested),
            ('Stop', 'Escape', self.stopRequested),
        ):
            action = QAction(label, self)
            action.setShortcut(QKeySequence(shortcut))
            action.triggered.connect(signal.emit)
            self.addAction(action)
            self._actions[label] = action
        view_menu = self.menuBar().addMenu('View')
        self.high_contrast_action = view_menu.addAction('High contrast')
        self.high_contrast_action.setCheckable(True)
        self.high_contrast_action.toggled.connect(self.highContrastChanged.emit)
        self.node_size_action = view_menu.addAction('Node size…')
        self.node_size_action.triggered.connect(self._choose_node_size)
        self.path_width_action = view_menu.addAction('Path width…')
        self.path_width_action.triggered.connect(self._choose_path_width)

    def _choose_node_size(self) -> None:
        value, accepted = QInputDialog.getDouble(
            self, 'Node size', 'Diameter in logical pixels', self._node_size,
            8, 20, 1,
        )
        if accepted:
            self._node_size = value
            self.nodeSizeChanged.emit(value)

    def _choose_path_width(self) -> None:
        value, accepted = QInputDialog.getDouble(
            self, 'Path width', 'Stroke in logical pixels', self._path_width,
            1, 4, 1,
        )
        if accepted:
            self._path_width = value
            self.pathWidthChanged.emit(value)

    def _make_properties(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName('propertiesPanel')
        panel.setFixedWidth(228)
        column = QVBoxLayout(panel)
        column.setContentsMargins(16, 10, 8, 8)
        self.selection_label = QLabel('Event properties')
        self.selection_label.setStyleSheet('font-size: 15px; font-weight: 600;')
        column.addWidget(self.selection_label)
        self.selection_hint = QLabel(
            'Select a timeline node to edit its time and position.'
        )
        self.selection_hint.setWordWrap(True)
        self.selection_hint.setObjectName('mutedLabel')
        column.addWidget(self.selection_hint)
        form = QFormLayout()
        form.setSpacing(8)
        self.time_spin = QDoubleSpinBox()
        self.time_spin.setDecimals(0)
        self.time_spin.setRange(0, 2**53 - 1)
        self.time_spin.setSuffix(' ms')
        form.addRow('Time', self.time_spin)
        self.type_combo = QComboBox()
        self.type_combo.addItems(['click', 'drag', 'release', 'move'])
        form.addRow('Action', self.type_combo)
        self.button_combo = QComboBox()
        self.button_combo.addItems(['left', 'right', 'middle'])
        form.addRow('Button', self.button_combo)
        self.x_spin, self.y_spin = QDoubleSpinBox(), QDoubleSpinBox()
        for label, spin in (('X', self.x_spin), ('Y', self.y_spin)):
            spin.setRange(0, 1)
            spin.setDecimals(9)
            spin.setSingleStep(0.01)
            form.addRow(label, spin)
        column.addLayout(form)
        modifiers = QHBoxLayout()
        self.modifier_checks = {}
        for modifier in ('shift', 'ctrl', 'alt', 'cmd'):
            checkbox = QCheckBox(modifier.capitalize())
            self.modifier_checks[modifier] = checkbox
            modifiers.addWidget(checkbox)
        column.addLayout(modifiers)
        self.apply_button = QPushButton('Apply event')
        self.apply_button.setObjectName('applyButton')
        self.apply_button.clicked.connect(self._apply_event)
        column.addWidget(self.apply_button)
        self.delete_button = self._button('Delete selected', self.deleteRequested)
        column.addWidget(self.delete_button)
        column.addStretch()
        self._properties_panel = panel
        for widget in panel.findChildren(QWidget):
            widget.installEventFilter(self)
        return panel

    def _focus_properties(self) -> None:
        if self.time_spin.isEnabled():
            self.time_spin.setFocus(Qt.FocusReason.ShortcutFocusReason)
            self.time_spin.selectAll()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            isinstance(event, QKeyEvent)
            and event.type() == QEvent.Type.ShortcutOverride
            and event.key() == Qt.Key.Key_Space
            and isinstance(watched, QAbstractButton)
        ):
            event.accept()
            return True
        if (
            isinstance(event, QKeyEvent)
            and event.key() == Qt.Key.Key_Escape
            and self._state in ('idle', 'error')
            and isinstance(watched, QWidget)
            and self._properties_panel.isAncestorOf(watched)
        ):
            if event.type() == QEvent.Type.ShortcutOverride:
                event.accept()
                return True
            if event.type() == QEvent.Type.KeyPress:
                self.set_selection(self._selection)
                self.timeline.setFocus(Qt.FocusReason.ShortcutFocusReason)
                return True
        return super().eventFilter(watched, event)

    def populate_displays(self, displays: Iterable[tuple[str, str]]) -> None:
        previous = self.display_combo.currentData()
        self.display_combo.blockSignals(True)
        self.display_combo.clear()
        for identifier, name in displays:
            self.display_combo.addItem(name, identifier)
        match = self.display_combo.findData(previous)
        if match >= 0:
            self.display_combo.setCurrentIndex(match)
        self.display_combo.blockSignals(False)
        self._display_changed()
        self._sync_enabled()

    def _display_changed(self) -> None:
        if identifier := self.display_combo.currentData():
            self.displayChanged.emit(identifier)

    def update_session(self, session: MausDataMap) -> None:
        self._session = session
        self._by_id = EventLookup(session.events)
        self.timeline.set_session(session)
        self.session_label.setText(
            f'{len(session.events):,} events   {session.header.duration / 1000:g}s'
        )
        self.set_selection(self._selection)
        self._sync_enabled()

    def set_selection(self, identifiers: Iterable[str]) -> None:
        self._selection = frozenset(key for key in identifiers if key in self._by_id)
        self.timeline.set_selection(self._selection)
        if len(self._selection) == 1:
            node = self._by_id[next(iter(self._selection))]
            self.selection_label.setText('Event properties')
            self.selection_hint.setText('Coordinates are normalized from 0 to 1.')
            self.time_spin.setValue(node.time)
            self.type_combo.setCurrentText(node.action.type)
            self.button_combo.setCurrentText(node.action.button)
            self.x_spin.setValue(node.grid.x)
            self.y_spin.setValue(node.grid.y)
            for modifier, check in self.modifier_checks.items():
                check.setChecked(modifier in node.action.modifiers)
        else:
            self.selection_label.setText(
                f'{len(self._selection)} selected'
                if self._selection
                else 'Event properties'
            )
            self.selection_hint.setText(
                'Drag selected nodes together on the timeline.'
                if self._selection
                else 'Select a timeline node to edit its time and position.'
            )
        self._sync_enabled()

    def _apply_event(self) -> None:
        if len(self._selection) != 1:
            return
        identifier = next(iter(self._selection))
        original = self._by_id[identifier]
        x, y = self.x_spin.value(), self.y_spin.value()
        grid = Grid(
            original.grid.x if x == round(original.grid.x, 9) else x,
            original.grid.y if y == round(original.grid.y, 9) else y,
        )
        self.eventUpdated.emit(
            identifier,
            {
                'time': int(self.time_spin.value()),
                'grid': grid,
                'action': Action(
                    self.type_combo.currentText(),
                    self.button_combo.currentText(),
                    tuple(
                        mod
                        for mod, check in self.modifier_checks.items()
                        if check.isChecked()
                    ),
                ),
            },
        )

    def set_state(self, state: str, status_message: str = '') -> None:
        self._state = state.lower()
        if status_message:
            self.status_label.setText(status_message)
        self.record_button.setText(
            'Finish recording' if self._state.startswith('recording') else 'Record'
        )
        self.record_pause_button.setText(
            'Resume recording'
            if self._state in ('recording_paused', 'recording_pause_pending')
            else 'Pause recording'
        )
        self.play_button.setText(
            'Pause'
            if self._state == 'playing'
            else 'Resume'
            if self._state == 'paused'
            else 'Play'
        )
        if self._state.startswith('recording'):
            self.overlay_edit_check.setChecked(False)
        self._sync_enabled()

    def set_history(self, can_undo: bool, can_redo: bool) -> None:
        self._can_undo, self._can_redo = can_undo, can_redo
        self._sync_enabled()

    def _sync_enabled(self) -> None:
        editing = self._state in ('idle', 'error')
        recording = self._state.startswith('recording')
        self.record_pause_button.setEnabled(recording)
        self.record_pause_button.setVisible(recording)
        has_events = self._session is not None and bool(self._session.events)
        self.open_button.setEnabled(editing)
        self.save_button.setEnabled(editing and self._session is not None)
        self.record_button.setEnabled(
            self.display_combo.count() > 0 and (editing or recording)
        )
        self.play_button.setEnabled(
            has_events and self._state in ('idle', 'error', 'playing', 'paused')
        )
        self.stop_button.setEnabled(
            recording or self._state in ('playing', 'paused', 'stopping', 'exporting')
        )
        self.display_combo.setEnabled(editing)
        self.timeline.setEnabled(editing)
        self.overlay_edit_check.setEnabled(editing)
        self.speed_combo.setEnabled(
            self._state not in ('playing', 'paused', 'stopping')
        )
        self.loop_check.setEnabled(self._state not in ('playing', 'paused', 'stopping'))
        single = editing and len(self._selection) == 1
        for widget in (
            self.time_spin,
            self.type_combo,
            self.button_combo,
            self.x_spin,
            self.y_spin,
            self.apply_button,
            *self.modifier_checks.values(),
        ):
            widget.setEnabled(single)
        self.delete_button.setEnabled(editing and bool(self._selection))
        for name, enabled in (
            ('Open', editing),
            ('Save', self.save_button.isEnabled()),
            ('Undo', editing and self._can_undo),
            ('Redo', editing and self._can_redo),
            ('Delete', editing and bool(self._selection)),
            ('Insert event', editing),
            ('Merge sessions', editing),
            ('Record', self.record_button.isEnabled()),
            ('Play or pause', self.play_button.isEnabled()),
            ('Stop', self.stop_button.isEnabled()),
        ):
            self._actions[name].setEnabled(enabled)

    def _view_changed(self, offset: int, window: int) -> None:
        self.offset_scroll.blockSignals(True)
        self.offset_scroll.setRange(
            0,
            min(
                2**31 - 1,
                max(offset, self.timeline.duration_ms - window),
            ),
        )
        self.offset_scroll.setPageStep(window)
        self.offset_scroll.setValue(offset)
        self.offset_scroll.blockSignals(False)
        self.zoom_combo.blockSignals(True)
        index = self.zoom_combo.findData(window)
        if index >= 0:
            self.zoom_combo.setCurrentIndex(index)
        self.zoom_combo.blockSignals(False)

    def set_position(self, milliseconds: int) -> None:
        self.timeline.set_position(milliseconds)
        self.position_label.setText(f'{milliseconds / 1000:.3f} s')

    def show_error(self, text: str) -> None:
        self.error_label.setText(text)
        self.error_label.setVisible(bool(text))

    def closeEvent(self, event: QCloseEvent) -> None:
        self.closeRequested.emit()
        super().closeEvent(event)
