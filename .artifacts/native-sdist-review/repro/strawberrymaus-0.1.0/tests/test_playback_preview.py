"""Controller signal/worker integration with a non-injecting native boundary."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from maus.application.controller import DesktopController
from maus.application.extensions import HookOperation, PluginManifest
from maus.application.playback import PlaybackOptions
from maus.cli import DryRunBackend
from maus.domain.geometry import ScreenSpec
from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata
from maus.platforms.base import Display, NativeError
from maus.ui.timeline import TimelineView


@pytest.fixture(scope='module')
def app() -> QApplication:
    application = QApplication.instance() or QApplication([])
    assert isinstance(application, QApplication)
    return application


@pytest.mark.parametrize('failure', [False, True])
def test_transformed_preview_precedes_dispatch_and_original_restores(
    app: QApplication, tmp_path: Path, failure: bool
) -> None:
    original = MausDataMap(
        Header('1.0', 'today', 20, (100, 100)),
        (
            Event('down', 0, Grid(0.2, 0.5), Action('click', 'left', ())),
            Event('up', 20, Grid(0.2, 0.5), Action('release', 'left', ())),
        ),
        Metadata((), '', 'test'),
    )
    chronology: list[tuple[str, object, int]] = []

    class Boundary(DryRunBackend):
        def dispatch(self, event: Event, screen: ScreenSpec) -> None:
            chronology.append(('dispatch', event, threading.get_ident()))
            assert controller.editor.session is original
            if failure:
                raise NativeError('controlled dispatch failure')

    display = Display('test', 'Boundary', ScreenSpec(100, 100))
    controller = DesktopController(Boundary(), (display,), tmp_path)
    controller.editor.load(original)
    controller.plugins.register(
        PluginManifest(
            'preview-test',
            '1.0.0',
            ('0.1.0',),
            ('1.0',),
            0,
            ('session-transform',),
            (
                HookOperation('pre_playback', 'mirror_x'),
                HookOperation('pre_playback', 'time_scale', 0.5),
            ),
        )
    )
    controller.playbackSessionChanged.connect(
        lambda session: chronology.append(('preview', session, threading.get_ident())),
        Qt.ConnectionType.DirectConnection,
    )
    positions: list[int] = []
    controller.positionChanged.connect(positions.append)
    controller.play(PlaybackOptions())
    deadline = time.monotonic() + 3
    while controller.busy and time.monotonic() < deadline:
        app.processEvents()
        QTest.qWait(1)
    assert not controller.busy
    assert controller.shutdown()
    assert chronology[0][0] == 'preview'
    transformed = chronology[0][1]
    assert isinstance(transformed, MausDataMap)
    assert transformed.events[0].grid.x == 0.8
    assert transformed.header.duration == 40
    assert chronology[1][0] == 'dispatch'
    dispatched = chronology[1][1]
    assert isinstance(dispatched, Event) and dispatched.grid.x == 0.8
    assert chronology[1][2] != threading.get_ident()
    assert chronology[-1] == ('preview', original, threading.get_ident())
    assert controller.editor.session is original
    assert not controller.editor.dirty and not controller.editor.can_undo
    assert controller.position <= original.header.duration
    assert positions[-1] <= original.header.duration
    if not failure:
        assert controller.position == original.header.duration


def test_original_selection_restores_after_preview_filters_selected_event(
    app: QApplication, tmp_path: Path
) -> None:
    original = MausDataMap(
        Header('1.0', 'today', 20, (100, 100)),
        tuple(
            Event(name, timestamp, Grid(0.5, 0.5), Action('move', 'left', ()))
            for name, timestamp in (('first', 0), ('middle', 10), ('last', 20))
        ),
        Metadata((), '', ''),
    )
    display = Display('test', 'Boundary', ScreenSpec(100, 100))
    controller = DesktopController(DryRunBackend(), (display,), tmp_path)
    controller.editor.load(original)
    controller.plugins.register(
        PluginManifest(
            'compress',
            '1.0.0',
            ('0.1.0',),
            ('1.0',),
            0,
            ('session-transform',),
            (HookOperation('pre_playback', 'compress_stationary'),),
        )
    )
    view = TimelineView()
    view.set_session(original)
    controller.playbackSessionChanged.connect(view.set_session)
    controller.selectionChanged.connect(view.set_selection)
    controller.select(('middle',))
    controller.play(PlaybackOptions())
    deadline = time.monotonic() + 3
    while controller.busy and time.monotonic() < deadline:
        app.processEvents()
        QTest.qWait(1)
    assert controller.shutdown()
    assert controller.editor.selection == frozenset({'middle'})
    assert view._selection == frozenset({'middle'})
    view.close()
