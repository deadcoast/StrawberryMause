"""Native dialog continuations over the shared document and storage services."""

from __future__ import annotations

import shutil
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import cast
from uuid import uuid4

from maus.application.controller import DesktopController
from maus.application.export import export_session
from maus.application.extensions import PluginManifest
from maus.application.integrity import repair_session
from maus.application.recording_journal import RecordingJournal
from maus.application.storage import load_session, migrate_legacy_grid, save_version
from maus.application.video import VideoOptions
from maus.domain.conflicts import ConflictProposal, merge_proposal
from maus.domain.patterns import analyze_patterns
from maus.domain.session import MAX_INTEGER, Metadata, with_checksum
from maus.ui.windows.dialogs import DialogService, Field, Preview, Values

SESSION_FILTERS = (
    ('Mouse sessions', '*.maus;*.maus.json;*.json'),
    ('All files', '*.*'),
)


class NativeWorkflows:
    def __init__(
        self,
        controller: DesktopController,
        dialogs: DialogService,
        *,
        notify: Callable[[str], None],
        refresh: Callable[[], None],
    ) -> None:
        self.controller, self.dialogs = controller, dialogs
        self.notify, self.refresh = notify, refresh
        self.notification_error: str | None = None

    def _notice(self, message: str) -> None:
        """Postcommit presentation failure must never authorize action replay."""
        try:
            self.notify(message)
        except Exception as error:
            self.notification_error = f'{type(error).__name__}: {error}'

    def _idle(self) -> bool:
        if self.controller.busy:
            self.notify('Stop the current operation first.')
            return False
        return True

    def _attempt(self, action: Callable[[], object]) -> bool:
        try:
            self.notify('')
            action()
        except (OSError, ValueError, RuntimeError, StopIteration) as error:
            self._notice(str(error))
            return False
        try:
            self.refresh()
        except Exception as error:
            self._notice(f'Display refresh failed: {error}')
        return True

    def _path(
        self,
        title: str,
        action: Callable[[Path], object],
        *,
        save: bool = False,
        start: str = '',
        filters: tuple[tuple[str, str], ...] = SESSION_FILTERS,
    ) -> None:
        def chosen(path: Path | None) -> bool | None:
            if path is None:
                return None
            return self._idle() and self._attempt(lambda: action(path))

        choose = self.dialogs.save_file if save else self.dialogs.open_file
        choose(title, chosen, filters=filters, start=start)

    def dirty(self, action: Callable[[], object]) -> None:
        if not self._idle():
            return
        if not self.controller.editor.dirty:
            self._attempt(action)
            return

        def decide(choice: str) -> bool | None:
            if choice == 'save':
                return self.save(after=action)
            elif choice == 'discard':
                return self._attempt(action)
            return None

        self.dialogs.message(
            'Unsaved session',
            'Save changes to this session?',
            decide,
            buttons=('save', 'discard', 'cancel'),
            default='save',
        )

    def save(
        self,
        save_as: bool = False,
        after: Callable[[], object] | None = None,
    ) -> bool | None:
        if not self._idle():
            return False

        def write(path: Path) -> None:
            self.controller.save(path)
            if after is not None:
                after()

        path = self.controller.path
        if path is None or save_as:
            self._path(
                'Save session', write, save=True, start=str(path or 'Untitled.maus')
            )
        else:
            return self._attempt(lambda: write(path))
        return None

    def new(self) -> None:
        self.dirty(self.controller.new)

    def open(self) -> None:
        self.dirty(lambda: self._path('Open session', self.controller.open))

    def record(self) -> None:
        if self.controller.state.startswith('recording'):
            self._attempt(self.controller.stop)
        else:
            self.dirty(self.controller.record)

    def emergency_recovery(self) -> Path:
        """Preserve an idle document when native failure prevents dialog replies.

        Publication is an exclusive journal, never a save of the active file.
        Failure retains its partial candidate and leaves the editor untouched.
        The immutable session has already validated every ID exactly, so trusted
        journal forwarding avoids allocating a second full-session ID index.
        """
        if self.controller.busy:
            raise ValueError(
                'Stop and join the active worker before emergency recovery.'
            )
        session = self.controller.editor.session
        folder = self.controller.recovery_directory
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f'presentation-{uuid4().hex}.maus-journal'
        journal = RecordingJournal(
            path,
            replace(session.header, checksum=None),
            session.metadata,
            trusted_producer=True,
        )
        try:
            for event in session.events:
                journal.append(event)
            journal.close(session.header.duration, metadata=session.metadata)
        except BaseException as error:
            try:
                journal.abort()
            except BaseException as cleanup:
                error.add_note(f'Recovery journal abort also failed: {cleanup}')
            raise
        return path

    def metadata(self) -> None:
        if not self._idle():
            return
        original = self.controller.editor.session.metadata

        def apply(values: Values) -> bool:
            def edit() -> None:
                metadata = Metadata(
                    tuple(cast(list[str], values['tags'])),
                    cast(str, values['description']),
                    original.author,
                )
                self.controller.edit(self.controller.editor.set_metadata, metadata)

            return self._attempt(edit)

        self.dialogs.form(
            'Session details',
            (
                Field('tags', 'Tags', list(original.tags)),
                Field(
                    'description', 'Description', original.description, multiline=True
                ),
                Field('author', 'Author', original.author, readonly=True),
            ),
            apply,
        )

    def recover(self) -> None:
        def load(path: Path) -> None:
            issues = self.controller.recover(path)
            self._notice('\n'.join(issues) or 'Recovered recording; save to keep it.')

        self.dirty(
            lambda: self._path(
                'Recover recording',
                load,
                start=str(self.controller.recovery_directory),
                filters=(('Recording journals', '*.maus-journal'),),
            )
        )

    def repair(self) -> None:
        def inspect(path: Path) -> None:
            candidate = repair_session(path)
            self.dialogs.message(
                'Review recovery candidate',
                f'{len(candidate.session.events):,} events can be opened.\n'
                + '\n'.join(candidate.issues)
                + '\nOpen this candidate? The original file stays intact.',
                lambda choice: (
                    self._attempt(
                        lambda: self.controller.adopt_recovery(
                            candidate.session,
                            path,
                        )
                    )
                    if choice == 'accept'
                    else None
                ),
            )

        self.dirty(lambda: self._path('Inspect damaged session', inspect))

    def migrate(self) -> None:
        def source(path: Path) -> None:
            def scale(values: Values) -> None:
                grid_size = cast(int, values['grid_size'])

                def convert(target: Path) -> None:
                    self.controller.check_destination(target)
                    result = migrate_legacy_grid(path, target, grid_size=grid_size)
                    self.controller.open(target)
                    self._notice('\n'.join(result.steps))

                self._path(
                    'Choose a new normalized session',
                    convert,
                    save=True,
                    start='Migrated.maus',
                )

            self.dialogs.form(
                'Legacy grid scale',
                (
                    Field(
                        'grid_size',
                        'Original grid maximum',
                        100,
                        minimum=1,
                        maximum=MAX_INTEGER,
                        help='Required scale; never inferred from coordinates.',
                    ),
                ),
                scale,
            )

        self.dirty(lambda: self._path('Choose legacy grid session', source))

    def version(self) -> None:
        if not self._idle():
            return

        def write(path: Path) -> None:
            self.controller.check_destination(path)
            warning = save_version(path, with_checksum(self.controller.editor.session))
            notice = f'Saved version {path.name}; active document unchanged.'
            self._notice(f'{notice}\n{warning}' if warning else notice)

        self._path(
            'Save a named version to a new file',
            write,
            save=True,
            start='Version-1.maus',
        )

    def scale(self) -> None:
        if self._idle():
            selection = self.controller.editor.selection
            self.dialogs.form(
                'Scale selected times',
                (
                    Field(
                        'factor',
                        'Time multiplier around first selected event',
                        1.0,
                        minimum=0.001,
                        maximum=1000.0,
                        step=0.001,
                    ),
                ),
                lambda values: self._attempt(
                    lambda: self.controller.edit(
                        self.controller.editor.scale,
                        selection,
                        cast(float, values['factor']),
                    )
                ),
            )

    def space(self) -> None:
        if self._idle():
            selection = self.controller.editor.selection
            self.dialogs.form(
                'Space selected events',
                (
                    Field(
                        'interval_ms',
                        'Milliseconds between events',
                        100,
                        minimum=1,
                        maximum=MAX_INTEGER,
                    ),
                ),
                lambda values: self._attempt(
                    lambda: self.controller.edit(
                        self.controller.editor.space,
                        selection,
                        cast(int, values['interval_ms']),
                    )
                ),
            )

    def merge(self) -> None:
        if not self._idle():
            return

        def review(path: Path) -> None:
            editor = self.controller.editor
            base, incoming = editor.session, load_session(path)
            target = next(
                (e.time for e in base.events if e.id in editor.selection),
                self.controller.position,
            )
            reviewed_values: Values | None = None
            reviewed: ConflictProposal | None = None

            def proposal(values: Values) -> ConflictProposal:
                nonlocal reviewed_values, reviewed
                if reviewed is not None and values == reviewed_values:
                    return reviewed
                alignment, policy = values['alignment'], values['policy']
                if alignment not in (0, 1, 2) or policy not in (0, 1, 2):
                    raise ValueError('Choose a listed merge placement and policy.')
                offset = None if alignment == 0 else 0
                if alignment == 2:
                    source, destination = (
                        cast(int, values['source_ms']),
                        cast(int, values['target_ms']),
                    )
                    if not 0 <= source <= incoming.header.duration:
                        raise ValueError('Source anchor is outside incoming session.')
                    if not 0 <= destination <= base.header.duration:
                        raise ValueError('Target anchor is outside current session.')
                    offset = destination - source
                    if incoming.events and incoming.events[0].time + offset < 0:
                        raise ValueError('Alignment creates negative event times.')
                result = merge_proposal(
                    base,
                    incoming,
                    offset_ms=offset,
                    policy=(None, 'keep-longest', 'prefer-latest')[cast(int, policy)],
                )
                # Keep the actual reviewed ID remaps and decisions through accept
                # revalidation. All merge fields are scalar; callers may reuse and
                # mutate their value dictionary. A failed calculation keeps the
                # last successful proposal available for corrected input.
                reviewed_values, reviewed = values.copy(), result
                return result

            def preview(values: Values) -> Preview:
                result = proposal(values)
                return Preview(
                    True,
                    f'{len(incoming.events):,} incoming events; '
                    f'{len(result.preview.events):,} merged events; '
                    f'{len(result.removed_ids):,} removed by policy.\n'
                    'Apply makes one undoable edit. Both source files remain intact.\n'
                    + ('\n'.join(result.diagnostics) or 'No conflicts found.'),
                )

            self.dialogs.form(
                'Merge session',
                (
                    Field(
                        'alignment',
                        'Placement',
                        0,
                        choices=(
                            (0, 'Append'),
                            (1, 'Align session starts'),
                            (2, 'Align anchors'),
                        ),
                    ),
                    Field(
                        'source_ms',
                        'Source anchor (ms)',
                        incoming.events[0].time if incoming.events else 0,
                        minimum=0,
                        maximum=incoming.header.duration,
                    ),
                    Field(
                        'target_ms',
                        'Target anchor (ms)',
                        target,
                        minimum=0,
                        maximum=base.header.duration,
                    ),
                    Field(
                        'policy',
                        'Same-button overlaps',
                        0,
                        choices=(
                            (0, 'Keep all; report overlaps'),
                            (1, 'Keep longest gesture'),
                            (2, 'Prefer incoming gesture'),
                        ),
                    ),
                ),
                lambda values: self._attempt(
                    lambda: self.controller.edit(
                        editor.apply_session,
                        proposal(values).apply(editor.session),
                        'Merged session',
                    )
                ),
                validate=preview,
            )

        self._path('Merge another session', review)

    def load_plugin(self) -> None:
        if not self._idle():
            return

        def load(path: Path) -> None:
            with path.open('rb') as stream:
                body = stream.read(65537)
            manifest = PluginManifest.from_json(body.decode('utf-8-sig'))
            self.controller.plugins.register(manifest)
            self._notice(f'Enabled {manifest.name}; {", ".join(manifest.capabilities)}')

        self._path(
            'Load a local declarative plugin',
            load,
            filters=(('Maus plugins', '*.maus-plugin.json'),),
        )

    def plugins(self) -> None:
        if not self._idle():
            return
        manager = self.controller.plugins
        names = tuple(plugin.name for plugin in manager.plugins)
        if not names:
            self.notify('No plugins loaded. Load a local manifest to add one.')
            return

        def change(values: Values) -> bool:
            if not self._idle():
                return False

            def apply() -> None:
                name, action = names[cast(int, values['plugin'])], values['action']
                if action == 2:
                    manager.unregister(name)
                else:
                    manager.enable(name, action == 0)
                self._notice(f'{name}: plugin setting applied for this session.')

            return self._attempt(apply)

        self.dialogs.form(
            'Manage plugins',
            (
                Field('plugin', 'Plugin', 0, choices=tuple(enumerate(names))),
                Field(
                    'action',
                    'Action',
                    0,
                    choices=((0, 'Enable'), (1, 'Disable'), (2, 'Remove')),
                ),
            ),
            change,
        )

    def patterns(self) -> None:
        if not self._idle():
            return

        def analyze() -> None:
            session = self.controller.editor.session
            result = analyze_patterns(session)
            summary = f'{len(result.repeated_workflows):,} repeated gesture patterns.'
            if not result.suggestions:
                self.notify(summary + ' No redundant stationary samples found.')
                return
            suggestion = result.suggestions[0]
            self.dialogs.message(
                'Review optimization',
                summary
                + '\n'
                + suggestion.reason
                + f'\nRemove {len(suggestion.removed_ids):,} stationary samples? '
                'Positions, button transitions and duration stay intact. Applications '
                'that count movement callbacks can observe a difference. '
                'Undo restores the original recording.',
                lambda choice: (
                    self._attempt(
                        lambda: self.controller.edit(
                            self.controller.editor.apply_session,
                            suggestion.apply(self.controller.editor.session),
                            'Compress stationary samples',
                        )
                    )
                    if choice == 'accept'
                    else None
                ),
            )

        self._attempt(analyze)

    def export(self, format_: str = 'native') -> None:
        if not self._idle():
            return
        format_ = 'native' if format_ == 'maus' else format_
        if format_ == 'mp4':
            self._video_export()
            return
        suffixes = {'native': '.maus', 'json': '.json', 'applescript': '.applescript'}
        if format_ not in suffixes:
            self.notify(f'Unknown export format: {format_}')
            return

        def choose(helper: str) -> None:
            def write(path: Path) -> None:
                current = self.controller.path
                if (
                    current
                    and format_ != 'native'
                    and (
                        current.resolve() == path.resolve()
                        or (
                            current.exists()
                            and path.exists()
                            and current.samefile(path)
                        )
                    )
                ):
                    raise ValueError('Choose a separate file for this export format.')
                self.controller.check_destination(path)
                display = self.controller.display
                artifact = export_session(
                    self.controller.editor.session,
                    path,
                    format_,
                    screen=display.screen if display else None,
                    maus_executable=helper,
                    display_identifier=display.identifier
                    if display and sys.platform == 'darwin'
                    else None,
                )
                self._notice(
                    f'Exported {path.name}'
                    + (
                        '\n' + '\n'.join(artifact.requirements)
                        if artifact.requirements
                        else ''
                    )
                )

            suffix = suffixes[format_]
            self._path(
                'Export session',
                write,
                save=True,
                start='Untitled' + suffix,
                filters=(('Export', '*' + suffix),),
            )

        helper = shutil.which('maus') or 'maus'
        if format_ == 'applescript':
            self.dialogs.form(
                'AppleScript playback helper',
                (
                    Field(
                        'helper', 'Installed Maus CLI path on destination Mac', helper
                    ),
                ),
                lambda values: choose(cast(str, values['helper'])),
            )
        else:
            choose(helper)

    def _video_export(self) -> None:
        def options(values: Values) -> VideoOptions:
            return VideoOptions(
                cast(int, values['width']),
                cast(int, values['height']),
                cast(int, values['fps']),
            )

        def choose(values: Values) -> None:
            selected = options(values)
            self._path(
                'Export movement visualization',
                lambda path: self.controller.export_video(path, selected),
                save=True,
                start='Untitled-visualization.mp4',
                filters=(('MP4', '*.mp4'),),
            )

        def preview(values: Values) -> Preview:
            selected = options(values)
            return Preview(
                True,
                f'{selected.width} × {selected.height}, '
                f'{selected.fps} fps. Reference canvas; no desktop footage.',
            )

        self.dialogs.form(
            'Movement visualization',
            (
                Field('width', 'Width', 1280, minimum=16, maximum=4096, step=2),
                Field('height', 'Height', 720, minimum=16, maximum=4096, step=2),
                Field('fps', 'Frames per second', 30, minimum=1, maximum=120),
            ),
            choose,
            validate=preview,
        )

    def plugin_export(self) -> None:
        if not self._idle():
            return
        formats = self.controller.plugins.export_formats
        if not formats:
            self.notify('No enabled export hook selected a format.')
            return

        def choose(format_: str) -> None:
            result = self.controller.plugins.export(
                self.controller.editor.session, format_
            )
            if result.diagnostics:
                self.notify(
                    '\n'.join(f'{d.plugin}: {d.message}' for d in result.diagnostics)
                )
            elif result.artifact is not None:
                self.export(result.artifact.format)
            else:
                self.notify('No enabled export hook selected a format.')

        if len(formats) == 1:
            self._attempt(lambda: choose(formats[0]))
        else:
            self.dialogs.form(
                'Plugin export',
                (
                    Field(
                        'format',
                        'Enabled export format',
                        0,
                        choices=tuple(enumerate(formats)),
                    ),
                ),
                lambda values: self._attempt(
                    lambda: choose(formats[cast(int, values['format'])])
                ),
            )

    def help(self) -> None:
        self.dialogs.message(
            'Using StrawberryMaus',
            'Choose a display and Record. Stop keeps the observed session for editing. '
            'Select timeline nodes and use properties for exact time, position and '
            'button changes. Overlay editing moves selected screen positions.\n\n'
            'Save writes a portable .maus session. Space plays or pauses; Escape stops '
            'playback and releases input owned by StrawberryMaus. Playback sends real '
            'mouse input to the selected display. Windows playback into elevated '
            'applications needs matching privileges.\n\n'
            'Recordings stay on this computer. Recover recording opens journals from '
            'unsaved or interrupted captures. Repair always preserves the source; '
            'legacy migration requires the original grid maximum.',
            lambda choice: None,
            buttons=('accept',),
            default='accept',
        )
