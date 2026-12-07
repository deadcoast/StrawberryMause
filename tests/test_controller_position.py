"""Editing reconciles authoritative cursor state before publishing the document."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from PySide6.QtCore import QCoreApplication
from test_native_presenter import Bridge
from test_native_workflows import rig

from maus.application.controller import DesktopController
from maus.application.storage import save_session
from maus.domain.session import Action, Event, Grid, MausDataMap
from maus.ui.windows.bridge import NativeBridge
from maus.ui.windows.presenter import NativePresenter


@pytest.fixture
def presenter(tmp_path: Path) -> Iterator[NativePresenter]:
    application = QCoreApplication.instance() or QCoreApplication([])
    assert application
    controller = DesktopController(None, (), tmp_path / 'recovery')
    controller.edit(
        controller.editor.insert,
        Event('last', 100, Grid(0.25, 0.75), Action('move', 'left', ())),
    )
    controller.editor.mark_saved()
    result = NativePresenter(
        controller,
        bridge_factory=cast(Callable[..., NativeBridge], Bridge),
        quit_on_close=False,
    )
    yield result
    result.close_resources()


def expanded(controller: DesktopController) -> MausDataMap:
    original = controller.editor.session
    controller.edit(controller.editor.update, 'last', time=1000)
    controller.seek(1000)
    return original


def test_undo_clamps_before_document_publication_and_notifies_after(
    presenter: NativePresenter,
) -> None:
    controller = presenter.controller
    original = expanded(controller)
    seen: list[tuple[str, int, int, int]] = []

    def observe(kind: str) -> None:
        seen.append(
            (
                kind,
                controller.position,
                presenter.position,
                controller.editor.session.header.duration,
            )
        )

    controller.sessionChanged.connect(lambda _: observe('document'))
    controller.selectionChanged.connect(lambda _: observe('selection'))
    controller.positionChanged.connect(lambda _: observe('position'))
    controller.edit(controller.editor.undo)
    assert controller.editor.session is original
    assert seen == [
        ('document', 100, 100, 100),
        ('selection', 100, 100, 100),
        ('position', 100, 100, 100),
    ]
    assert not controller.editor.dirty and controller.editor.can_redo
    seen.clear()
    controller.edit(controller.editor.redo)
    assert controller.position == presenter.position == 100
    assert seen == [('document', 100, 100, 1000), ('selection', 100, 100, 1000)]


def test_insert_after_undo_uses_visible_cursor_and_existing_collision_rule(
    presenter: NativePresenter,
) -> None:
    controller = presenter.controller
    original = expanded(controller)
    controller.edit(controller.editor.undo)
    controller.insert()
    assert [event.time for event in controller.editor.session.events] == [100, 101]
    assert controller.editor.session.header.duration == 101
    assert controller.position == presenter.position == 100
    controller.edit(controller.editor.undo)
    assert controller.editor.session is original


def test_adopting_shorter_session_clamps_and_redo_clamps_again(
    presenter: NativePresenter,
) -> None:
    controller = presenter.controller
    original = controller.editor.session
    shorter = replace(original, header=replace(original.header, duration=0), events=())
    controller.seek(80)
    controller.edit(controller.editor.apply_session, shorter)
    assert controller.position == presenter.position == 0
    controller.edit(controller.editor.undo)
    assert controller.editor.session is original
    controller.seek(80)
    controller.edit(controller.editor.redo)
    assert controller.editor.session is shorter
    assert controller.position == presenter.position == 0


def test_failed_and_noop_edits_preserve_cursor_and_redo(
    presenter: NativePresenter,
) -> None:
    controller = presenter.controller
    original = expanded(controller)
    controller.edit(controller.editor.undo)
    controller.seek(70)
    positions: list[int] = []
    controller.positionChanged.connect(positions.append)
    with pytest.raises(ValueError):
        controller.edit(controller.editor.update, 'last', time=-1)
    assert controller.editor.session is original and controller.editor.can_redo
    controller.edit(controller.editor.update, 'last', time=100)
    assert controller.editor.session is original and controller.editor.can_redo
    assert controller.position == presenter.position == 70
    assert not positions


def test_merge_initial_target_uses_reconciled_cursor(tmp_path: Path) -> None:
    application = QCoreApplication.instance() or QCoreApplication([])
    assert application
    workflow, controller, dialogs, _ = rig(tmp_path)
    controller.edit(
        controller.editor.insert,
        Event('last', 100, Grid(0.25, 0.75), Action('move', 'left', ())),
    )
    incoming = tmp_path / 'incoming.maus'
    save_session(incoming, controller.editor.session)
    expanded(controller)
    controller.edit(controller.editor.undo)
    workflow.merge()
    dialogs.path_done(incoming)
    target = next(field for field in dialogs.fields if field.key == 'target_ms')
    assert target.value == 100
    assert target.maximum == 100
