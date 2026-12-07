"""Readout pacing does not defer capture markers or overwrite completed documents."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from maus.application.controller import DesktopController
from maus.domain.session import Action, Event, Grid, MausDataMap
from maus.ui.app import DesktopApplication


def test_captured_events_appear_before_readout_and_completion_cancels_timer(
    tmp_path: Path,
) -> None:
    instance = QApplication.instance()
    app = instance if isinstance(instance, QApplication) else QApplication([])
    controller = DesktopController(None, (), tmp_path)
    desktop = DesktopApplication(controller)
    controller._state('recording', 'Controlled capture boundary')
    events = tuple(Event(str(index), index * 10, Grid(.5, .5),
                         Action('move', 'left', ())) for index in range(1, 4))
    for event in events:
        desktop._capture((event,))
    assert tuple(desktop.window.timeline._events) == events
    assert desktop.window.timeline._position == 30
    assert desktop.overlay._live_nodes['left'] == events[-1]
    assert desktop._capture_readout.isActive()
    QTest.qWait(120)
    assert desktop.window.session_label.text() == '3 events'
    assert desktop.window.position_label.text() == '0.030 s'
    last = Event('4', 40, Grid(.6, .6), Action('move', 'left', ()))
    desktop._capture((last,))
    original = controller.editor.session
    completed = MausDataMap(replace(original.header, duration=40),
                            (*events, last), original.metadata)
    controller._record_complete((completed, tmp_path / 'proof.maus-journal',
                                 False, completed))
    assert not desktop._capture_readout.isActive()
    label = desktop.window.session_label.text()
    assert label == '4 events   0.04s'
    QTest.qWait(120)
    assert desktop.window.session_label.text() == label
    assert desktop.window.position_label.text() == '0.000 s'
    assert controller.editor.session.events == (*events, last)
    controller.editor.mark_saved()
    desktop.window.close()
    app.processEvents()
