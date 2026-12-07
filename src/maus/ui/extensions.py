"""Explicit local plugin configuration, export and reversible pattern previews."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtWidgets import QFileDialog, QInputDialog, QMessageBox

from maus.application.export import export_session
from maus.application.extensions import PluginManifest
from maus.domain.patterns import analyze_patterns

if TYPE_CHECKING:
    from maus.ui.app import DesktopApplication


class ExtensionActions:
    def __init__(self, desktop: DesktopApplication) -> None:
        self.desktop = desktop
        self.controller = desktop.controller
        self.window = desktop.window
        menu = self.window.menuBar().addMenu('Extensions')
        menu.addAction('Load plugin manifest…').triggered.connect(self.load_plugin)
        menu.addAction('Enable, disable or remove plugin…').triggered.connect(
            self.manage
        )
        menu.addAction('Analyze recorded patterns…').triggered.connect(self.patterns)
        menu.addAction('Run plugin export…').triggered.connect(self.plugin_export)
        self.window.exportRequested.connect(self.export)

    def _idle(self) -> bool:
        if self.controller.busy:
            self.window.show_error(
                'Stop the current operation before changing extensions.'
            )
            return False
        return True

    def load_plugin(self) -> None:
        if not self._idle():
            return
        path, _ = QFileDialog.getOpenFileName(
            self.window,
            'Load a local declarative plugin',
            '',
            'Maus plugins (*.maus-plugin.json)',
        )
        if not path:
            return

        def load() -> None:
            with Path(path).open('rb') as stream:
                body = stream.read(65537)
            manifest = PluginManifest.from_json(body.decode('utf-8-sig'))
            self.controller.plugins.register(manifest)
            self.window.status_label.setText(
                f'Enabled {manifest.name} · {", ".join(manifest.capabilities)}'
            )

        self.desktop.attempt(load)

    def manage(self) -> None:
        if not self._idle():
            return
        plugins = self.controller.plugins
        names = [plugin.name for plugin in plugins.plugins]
        if not names:
            self.window.status_label.setText(
                'No plugins loaded. Load a local manifest to add one.'
            )
            return
        name, accepted = QInputDialog.getItem(
            self.window, 'Manage plugin', 'Plugin', names, editable=False
        )
        if not accepted:
            return
        action, accepted = QInputDialog.getItem(
            self.window, name, 'Action', ['Enable', 'Disable', 'Remove'], editable=False
        )
        if accepted:
            if action == 'Remove':
                plugins.unregister(name)
            else:
                plugins.enable(name, action == 'Enable')
            self.window.status_label.setText(
                f'{name}: {action.lower()} applied for this application session'
            )

    def export(self, format_: str) -> None:
        if not self._idle():
            return
        if format_ == 'mp4':
            path, _ = QFileDialog.getSaveFileName(
                self.window,
                'Export movement visualization (1280 × 720, 30 fps)',
                'Untitled-visualization.mp4',
                'MP4 visualization (*.mp4)',
            )
            if path:
                self.desktop.attempt(lambda: self.controller.export_video(Path(path)))
            return
        format_ = 'native' if format_ == 'maus' else format_
        suffix = {'native': '.maus', 'json': '.json', 'applescript': '.applescript'}[
            format_
        ]
        path, _ = QFileDialog.getSaveFileName(
            self.window, 'Export session', 'Untitled' + suffix, f'Export (*{suffix})'
        )
        if not path:
            return
        helper = shutil.which('maus') or 'maus'
        if format_ == 'applescript':
            helper, accepted = QInputDialog.getText(
                self.window,
                'AppleScript playback helper',
                'Installed Maus CLI path on the destination Mac',
                text=helper,
            )
            if not accepted:
                return

        def write() -> None:
            target = Path(path)
            if (
                self.controller.path
                and target.resolve() == self.controller.path.resolve()
                and format_ != 'native'
            ):
                raise ValueError('Choose a separate file for this export format.')
            self.controller.check_destination(target)
            display = self.controller.display
            artifact = export_session(
                self.controller.editor.session,
                target,
                format_,
                screen=display.screen if display else None,
                maus_executable=helper,
                display_identifier=display.identifier
                if display and sys.platform == 'darwin'
                else None,
            )
            self.window.status_label.setText(f'Exported {target.name}')
            if artifact.requirements:
                QMessageBox.information(
                    self.window, 'Export requirements', '\n'.join(artifact.requirements)
                )

        self.desktop.attempt(write)

    def plugin_export(self) -> None:
        if not self._idle():
            return
        formats = self.controller.plugins.export_formats
        if not formats:
            self.window.status_label.setText(
                'No enabled export hook selected a format.'
            )
            return
        format_ = formats[0]
        if len(formats) > 1:
            format_, accepted = QInputDialog.getItem(
                self.window,
                'Plugin export',
                'Enabled export format',
                list(formats),
                editable=False,
            )
            if not accepted:
                return
        result = self.controller.plugins.export(self.controller.editor.session, format_)
        if result.diagnostics:
            self.window.show_error(
                '\n'.join(f'{d.plugin}: {d.message}' for d in result.diagnostics)
            )
        elif result.artifact is not None:
            self.export(result.artifact.format)
        else:
            self.window.status_label.setText(
                'No enabled export hook selected a format.'
            )

    def patterns(self) -> None:
        if not self._idle():
            return

        def analyze() -> None:
            session = self.controller.editor.session
            result = analyze_patterns(session)
            repeats = sum(group.occurrences for group in result.repeated_workflows)
            if not result.suggestions:
                QMessageBox.information(
                    self.window,
                    'Recorded patterns',
                    f'{len(result.repeated_workflows)} repeated gesture patterns '
                    f'({repeats} occurrences).\n'
                    'No redundant stationary samples were found.',
                )
                return
            suggestion = result.suggestions[0]
            answer = QMessageBox.question(
                self.window,
                'Review optimization',
                f'{len(result.repeated_workflows)} repeated gesture patterns.\n\n'
                f'{suggestion.reason}\n\n'
                f'Remove {len(suggestion.removed_ids):,} samples? '
                'Positions, button transitions and duration are preserved. '
                'Applications that count movement callbacks can observe a difference. '
                'Undo restores the original recording.',
                QMessageBox.StandardButton.Apply | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer == QMessageBox.StandardButton.Apply:
                self.controller.edit(
                    self.controller.editor.apply_session,
                    suggestion.apply(session),
                    'Compress stationary samples',
                )

        self.desktop.attempt(analyze)
