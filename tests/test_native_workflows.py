"""Native form continuations exercise actual controller and persistence services."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest

from maus.application.controller import DesktopController
from maus.application.storage import load_session, save_session
from maus.domain.session import Action, Event, Grid, Metadata
from maus.ui.windows.dialogs import DialogService, Field, Preview, Values
from maus.ui.windows.workflows import NativeWorkflows


class Dialogs:
    def __init__(self) -> None:
        self.path_done: Callable[[Path | None], object] = lambda path: None
        self.message_done: Callable[[str], object] = lambda choice: None
        self.form_done: Callable[[Values], object] = lambda values: None
        self.fields: tuple[Field, ...] = ()
        self.validate: Callable[[Values], Preview] | None = None
        self.messages: list[str] = []

    def message(
        self, title: str, text: str, done: Callable[[str], object], **kwargs: object
    ) -> int:
        self.messages.append(text)
        self.message_done = done
        return 1

    def open_file(
        self, title: str, done: Callable[[Path | None], object], **kwargs: object
    ) -> int:
        self.path_done = done
        return 1

    save_file = open_file

    def form(
        self,
        title: str,
        fields: Sequence[Field],
        on_accept: Callable[[Values], object],
        *,
        explanation: str = '',
        validate: Callable[[Values], Preview] | None = None,
        on_cancel: Callable[[], None] | None = None,
    ) -> int:
        self.fields, self.form_done = tuple(fields), on_accept
        self.validate = validate
        return 1


def rig(
    tmp_path: Path,
) -> tuple[NativeWorkflows, DesktopController, Dialogs, list[str]]:
    controller = DesktopController(None, (), tmp_path / 'recovery')
    dialogs, notices = Dialogs(), []
    workflow = NativeWorkflows(
        controller,
        cast(DialogService, dialogs),
        notify=notices.append,
        refresh=lambda: None,
    )
    return workflow, controller, dialogs, notices


def test_cancel_dirty_or_save_picker_never_replaces_document(tmp_path: Path) -> None:
    workflow, controller, dialogs, _ = rig(tmp_path)
    controller.edit(controller.editor.set_metadata, Metadata(('keep',), 'unsaved', ''))
    before = controller.editor.session
    workflow.new()
    dialogs.message_done('cancel')
    assert controller.editor.session is before
    workflow.new()
    dialogs.message_done('save')
    dialogs.path_done(None)
    assert controller.editor.session is before and controller.editor.dirty


def test_dirty_save_finishes_before_new_and_preserves_exact_saved_values(
    tmp_path: Path,
) -> None:
    workflow, controller, dialogs, _ = rig(tmp_path)
    metadata = Metadata(
        ('  exact ', '', 'same', 'same', 'a,b'), 'details\nnext', 'author'
    )
    controller.edit(controller.editor.set_metadata, metadata)
    workflow.new()
    dialogs.message_done('save')
    destination = tmp_path / 'saved.maus'
    dialogs.path_done(destination)
    assert load_session(destination).metadata == metadata
    assert controller.path is None and not controller.editor.session.events
    assert controller.editor.session.metadata != metadata


def test_failed_save_does_not_execute_destructive_continuation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow, controller, dialogs, notices = rig(tmp_path)
    controller.edit(controller.editor.set_metadata, Metadata(('keep',), '', ''))
    before = controller.editor.session

    def fail(*args: object) -> None:
        raise OSError('controlled disk failure')

    monkeypatch.setattr('maus.application.controller.save_session', fail)
    workflow.new()
    dialogs.message_done('save')
    assert dialogs.path_done(tmp_path / 'unwritten.maus') is False
    assert controller.editor.session is before and controller.editor.dirty
    assert 'controlled disk failure' in notices[-1]


def test_metadata_list_is_exact_and_undoable(tmp_path: Path) -> None:
    workflow, controller, dialogs, _ = rig(tmp_path)
    original = controller.editor.session.metadata
    workflow.metadata()
    values = {field.key: field.value for field in dialogs.fields}
    values.update(tags=['', ' same ', 'same', 'same', 'a,b'], description='new\ntext')
    dialogs.form_done(values)
    assert controller.editor.session.metadata.tags == (
        '',
        ' same ',
        'same',
        'same',
        'a,b',
    )
    assert controller.editor.session.metadata.author == original.author
    controller.edit(controller.editor.undo)
    assert controller.editor.session.metadata == original


def test_busy_workflow_opens_no_destructive_dialog(tmp_path: Path) -> None:
    workflow, controller, dialogs, notices = rig(tmp_path)
    controller.state = 'playing'
    workflow.new()
    assert not dialogs.messages
    assert 'Stop' in notices[-1]


def seed(controller: DesktopController) -> None:
    session = controller.editor.session
    controller.editor.load(
        replace(
            session,
            header=replace(session.header, duration=1000),
            events=(
                Event('a', 0, Grid(0.5, 0.25), Action('move', 'left', ())),
                Event('b', 100, Grid(0.5, 0.25), Action('move', 'left', ())),
                Event('c', 200, Grid(0.5, 0.25), Action('move', 'left', ())),
            ),
        )
    )
    controller.select(('a', 'b', 'c'))


def values(dialogs: Dialogs) -> Values:
    return {field.key: field.value for field in dialogs.fields}


def test_exact_spacing_and_scaling_are_single_undoable_edits(tmp_path: Path) -> None:
    workflow, controller, dialogs, _ = rig(tmp_path)
    seed(controller)
    workflow.space()
    data = values(dialogs)
    data['interval_ms'] = 2**32 + 1
    dialogs.form_done(data)
    assert [e.time for e in controller.editor.session.events] == [
        0,
        2**32 + 1,
        2 * (2**32 + 1),
    ]
    controller.edit(controller.editor.undo)
    workflow.scale()
    data = values(dialogs)
    data['factor'] = 0.5
    dialogs.form_done(data)
    assert [e.time for e in controller.editor.session.events] == [0, 50, 100]


def test_explicit_legacy_migration_preserves_source_and_maps_supplied_grid(
    tmp_path: Path,
) -> None:
    workflow, controller, dialogs, _ = rig(tmp_path)
    seed(controller)
    body = json.loads(controller.editor.session.to_json())
    for event in body['events']:
        event['grid'] = {'x': 50, 'y': 25}
    source = tmp_path / 'legacy.maus'
    source.write_text(json.dumps(body))
    original = source.read_bytes()
    workflow.migrate()
    dialogs.path_done(source)
    data = values(dialogs)
    data['grid_size'] = 100
    dialogs.form_done(data)
    target = tmp_path / 'normalized.maus'
    assert not target.exists()
    dialogs.path_done(target)
    assert source.read_bytes() == original
    assert load_session(target).events[0].grid == Grid(0.5, 0.25)
    assert controller.path == target


def test_merge_preview_does_not_mutate_then_applies_as_one_undo(tmp_path: Path) -> None:
    workflow, controller, dialogs, _ = rig(tmp_path)
    seed(controller)
    before = controller.editor.session
    incoming = tmp_path / 'incoming.maus'
    save_session(incoming, before)
    source_bytes = incoming.read_bytes()
    workflow.merge()
    dialogs.path_done(incoming)
    assert dialogs.validate is not None
    data = values(dialogs)
    assert dialogs.validate(data).valid
    assert controller.editor.session is before
    dialogs.form_done(data)
    assert len(controller.editor.session.events) == 6
    assert incoming.read_bytes() == source_bytes
    controller.edit(controller.editor.undo)
    assert controller.editor.session == before


def test_pattern_candidate_needs_acceptance_and_can_be_undone(tmp_path: Path) -> None:
    workflow, controller, dialogs, _ = rig(tmp_path)
    source = controller.editor.session
    controller.editor.load(
        replace(
            source,
            header=replace(source.header, duration=40),
            events=tuple(
                Event(str(index), index * 10, Grid(0.5, 0.25), Action(kind, 'left', ()))
                for index, kind in enumerate(
                    ('click', 'drag', 'drag', 'drag', 'release')
                )
            ),
        )
    )
    before = controller.editor.session
    workflow.patterns()
    assert controller.editor.session is before
    dialogs.message_done('accept')
    assert len(controller.editor.session.events) < len(before.events)
    controller.edit(controller.editor.undo)
    assert controller.editor.session == before


def test_native_export_and_named_version_keep_active_document(tmp_path: Path) -> None:
    workflow, controller, dialogs, notices = rig(tmp_path)
    seed(controller)
    before = controller.editor.session
    workflow.export('native')
    exported = tmp_path / 'export.maus'
    dialogs.path_done(exported)
    assert load_session(exported) == before
    workflow.version()
    version = tmp_path / 'v1.maus'
    dialogs.path_done(version)
    assert load_session(version).events == before.events
    assert controller.editor.session is before and controller.path is None
    original = version.read_bytes()
    workflow.version()
    dialogs.path_done(version)
    assert version.read_bytes() == original
    assert 'exists' in notices[-1]


def test_plugin_load_disable_remove_uses_actual_restricted_manager(
    tmp_path: Path,
) -> None:
    workflow, controller, dialogs, _ = rig(tmp_path)
    source = tmp_path / 'local.maus-plugin.json'
    source.write_text(
        json.dumps(
            {
                'name': 'local',
                'version': '1.0.0',
                'app_versions': ['0.1.0'],
                'schema_versions': ['1.0', '1.0.0'],
                'priority': 0,
                'capabilities': ['metadata'],
                'hooks': {'post_capture': [{'operation': 'add_tag', 'value': 'exact'}]},
            }
        )
    )
    workflow.load_plugin()
    dialogs.path_done(source)
    assert controller.plugins.is_enabled('local')
    workflow.plugins()
    data = values(dialogs)
    data['action'] = 1
    dialogs.form_done(data)
    assert not controller.plugins.is_enabled('local')
    workflow.plugins()
    data = values(dialogs)
    data['action'] = 2
    dialogs.form_done(data)
    assert not controller.plugins.plugins


def test_recovered_recording_requires_separate_save_and_keeps_source(
    tmp_path: Path,
) -> None:
    from maus.application.recording_journal import RecordingJournal

    workflow, controller, dialogs, notices = rig(tmp_path)
    seed(controller)
    session = controller.editor.session
    source = tmp_path / 'observed.maus-journal'
    journal = RecordingJournal(source, session.header, session.metadata)
    for event in session.events:
        journal.append(event)
    journal.close(session.header.duration)
    original = source.read_bytes()
    workflow.recover()
    dialogs.path_done(source)
    assert controller.editor.dirty and controller.path is None
    workflow.save()
    assert dialogs.path_done(source) is False
    assert source.read_bytes() == original
    assert 'separate destination' in notices[-1]
    target = tmp_path / 'recovered.maus'
    dialogs.path_done(target)
    assert load_session(target).events == session.events
    assert not controller.editor.dirty


def test_repair_requires_candidate_acceptance_before_document_replacement(
    tmp_path: Path,
) -> None:
    workflow, controller, dialogs, _ = rig(tmp_path)
    seed(controller)
    before = controller.editor.session
    source = tmp_path / 'broken.maus'
    raw = json.loads(before.to_json())
    raw['events'].append({'bad': 'unrecognized event'})
    source.write_text(json.dumps(raw))
    original = source.read_bytes()
    workflow.repair()
    dialogs.path_done(source)
    assert controller.editor.session is before
    dialogs.message_done('accept')
    assert controller.editor.session.events == before.events
    assert controller.editor.dirty and source.read_bytes() == original


def test_json_export_cannot_overwrite_current_file_or_its_hard_link(
    tmp_path: Path,
) -> None:
    workflow, controller, dialogs, _ = rig(tmp_path)
    seed(controller)
    source = tmp_path / 'current.maus'
    controller.save(source)
    alias = tmp_path / 'alias.json'
    alias.hardlink_to(source)
    original = source.read_bytes()
    workflow.export('json')
    assert dialogs.path_done(alias) is False
    assert source.read_bytes() == original


def test_workflows_import_does_not_load_qtgui_or_qtwidgets() -> None:
    source = Path(__file__).resolve().parents[1] / 'src'
    result = subprocess.run(
        [
            sys.executable,
            '-I',
            '-c',
            f'import sys; sys.path.insert(0,{str(source)!r}); '
            'import maus.ui.windows.workflows; '
            'assert "PySide6.QtGui" not in sys.modules; '
            'assert "PySide6.QtWidgets" not in sys.modules',
        ],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr


def test_stale_pattern_proposal_cannot_overwrite_a_later_edit(tmp_path: Path) -> None:
    workflow, controller, dialogs, notices = rig(tmp_path)
    source = controller.editor.session
    controller.editor.load(
        replace(
            source,
            header=replace(source.header, duration=40),
            events=tuple(
                Event(str(index), index * 10, Grid(0.5, 0.25), Action(kind, 'left', ()))
                for index, kind in enumerate(
                    ('click', 'drag', 'drag', 'drag', 'release')
                )
            ),
        )
    )
    workflow.patterns()
    controller.edit(controller.editor.set_metadata, Metadata(('later',), '', ''))
    current = controller.editor.session
    assert dialogs.message_done('accept') is False
    assert controller.editor.session is current
    assert 'stale' in notices[-1]


def test_mp4_form_validates_then_forwards_exact_options_after_path_acceptance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from maus.application.video import VideoOptions

    workflow, controller, dialogs, _ = rig(tmp_path)
    calls: list[tuple[Path, VideoOptions | None]] = []
    monkeypatch.setattr(
        controller,
        'export_video',
        lambda path, options=None: calls.append((path, options)),
    )
    workflow.export('mp4')
    data = values(dialogs)
    assert dialogs.validate is not None
    with pytest.raises(ValueError, match='even'):
        dialogs.validate({**data, 'width': 1279})
    data.update(width=320, height=180, fps=12)
    assert dialogs.validate(data).valid
    dialogs.form_done(data)
    assert not calls
    path = tmp_path / 'clip.mp4'
    dialogs.path_done(path)
    assert calls == [(path, VideoOptions(320, 180, 12))]


def test_committed_edit_is_not_offered_for_retry_after_refresh_failure(
    tmp_path: Path,
) -> None:
    workflow, controller, dialogs, notices = rig(tmp_path)

    def fail_refresh() -> None:
        raise RuntimeError('controlled repaint failure')

    workflow.refresh = fail_refresh
    workflow.metadata()
    data = values(dialogs)
    data['tags'] = ['committed']
    assert dialogs.form_done(data) is True
    assert controller.editor.session.metadata.tags == ('committed',)
    assert 'refresh failed' in notices[-1]


def test_committed_version_survives_notification_failure_without_retry(
    tmp_path: Path,
) -> None:
    workflow, controller, dialogs, _ = rig(tmp_path)

    def fail_notice(message: str) -> None:
        if message:
            raise RuntimeError('native status display failed')

    workflow.notify = fail_notice
    workflow.version()
    target = tmp_path / 'published-version.maus'
    assert dialogs.path_done(target) is True
    assert load_session(target).events == controller.editor.session.events
    assert workflow.notification_error == 'RuntimeError: native status display failed'


def test_committed_version_reports_cleanup_warning_without_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workflow, controller, dialogs, notices = rig(tmp_path)
    seed(controller)
    before = controller.editor.session
    selected = controller.editor.selection

    def fail_cleanup(path: Path, *, missing_ok: bool = False) -> None:
        raise PermissionError('controlled cleanup failure')

    monkeypatch.setattr(Path, 'unlink', fail_cleanup)
    workflow.version()
    target = tmp_path / 'published-version.maus'
    assert dialogs.path_done(target) is True
    assert load_session(target).events == before.events
    assert controller.editor.session is before
    assert controller.editor.selection == selected and controller.path is None
    assert 'Saved version published-version.maus' in notices[-1]
    assert 'controlled cleanup failure' in notices[-1]


def test_emergency_recovery_preserves_complete_session_and_editor_state(
    tmp_path: Path,
) -> None:
    from maus.application.recording_journal import read_recovery
    from maus.domain.session import with_checksum

    workflow, controller, _, _ = rig(tmp_path)
    seed(controller)
    controller.edit(
        controller.editor.set_metadata,
        Metadata(('duplicate', 'duplicate', ''), 'exact\nfooter', 'author'),
    )
    checked = with_checksum(controller.editor.session)
    controller.editor.load(checked, saved=False)
    before = controller.editor.session
    destination = workflow.emergency_recovery()
    recovered = read_recovery(destination)
    assert not recovered.issues
    assert recovered.session == replace(
        before, header=replace(before.header, checksum=None)
    )
    assert controller.editor.session is before and controller.editor.dirty
    assert (
        controller.path is None and destination.parent == controller.recovery_directory
    )


def test_emergency_journal_collision_does_not_replace_existing_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from maus.ui.windows import workflows

    workflow, controller, _, _ = rig(tmp_path)
    identifier = UUID(int=1)
    monkeypatch.setattr(workflows, 'uuid4', lambda: identifier)
    controller.recovery_directory.mkdir()
    existing = (
        controller.recovery_directory / f'presentation-{identifier.hex}.maus-journal'
    )
    existing.write_bytes(b'previous recovery data')
    with pytest.raises(FileExistsError):
        workflow.emergency_recovery()
    assert existing.read_bytes() == b'previous recovery data'


def test_emergency_write_failure_preserves_partial_candidate_without_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from maus.application.recording_journal import RecordingJournal, read_recovery

    workflow, controller, _, _ = rig(tmp_path)
    seed(controller)
    before = controller.editor.session
    append = RecordingJournal.append

    def fail_after_one(journal: RecordingJournal, event: Event) -> None:
        if event.id == 'b':
            raise OSError('controlled emergency disk failure')
        append(journal, event)

    monkeypatch.setattr(RecordingJournal, 'append', fail_after_one)
    with pytest.raises(OSError, match='emergency disk failure'):
        workflow.emergency_recovery()
    candidates = list(controller.recovery_directory.glob('presentation-*.maus-journal'))
    assert len(candidates) == 1
    recovered = read_recovery(candidates[0])
    assert [e.id for e in recovered.session.events] == ['a']
    assert recovered.issues
    assert controller.editor.session is before and controller.path is None
