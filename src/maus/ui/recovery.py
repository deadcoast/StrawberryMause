"""User-reviewed repair, explicit legacy migration and named session versions."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtWidgets import QFileDialog, QInputDialog, QMenu, QMessageBox

from maus.application.integrity import repair_session
from maus.application.storage import migrate_legacy_grid, save_version
from maus.domain.session import with_checksum

if TYPE_CHECKING:
    from maus.ui.app import DesktopApplication


class RecoveryActions:
    def __init__(self, desktop: DesktopApplication) -> None:
        self.desktop = desktop
        self.controller = desktop.controller
        self.window = desktop.window
        menu = self.window.menuBar().actions()[0].menu()
        assert isinstance(menu, QMenu)
        menu.addAction('Inspect damaged session…').triggered.connect(self.repair)
        menu.addAction('Migrate legacy grid session…').triggered.connect(self.migrate)
        menu.addAction('Save named version…').triggered.connect(self.version)

    def repair(self) -> None:
        if not self.desktop._discard_or_save():
            return
        path, _ = QFileDialog.getOpenFileName(
            self.window,
            'Inspect a damaged session',
            '',
            'Mouse sessions (*.maus *.json);;All files (*)',
        )
        if not path:
            return

        def inspect() -> None:
            source = Path(path)
            result = repair_session(source)
            explanation = '\n'.join(result.issues) or 'No damaged event segments found.'
            answer = QMessageBox.question(
                self.window,
                'Review recovery candidate',
                f'{len(result.session.events):,} events can be opened.\n\n'
                f'{explanation}\n\nOpen this candidate? '
                'The original file stays intact.',
                QMessageBox.StandardButton.Open | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer == QMessageBox.StandardButton.Open:
                self.controller.adopt_recovery(result.session, source)

        self.desktop.attempt(inspect)

    def migrate(self) -> None:
        if not self.desktop._discard_or_save():
            return
        source, _ = QFileDialog.getOpenFileName(
            self.window,
            'Choose legacy grid session',
            '',
            'Mouse sessions (*.maus *.json)',
        )
        if not source:
            return
        scale, accepted = QInputDialog.getInt(
            self.window,
            'Legacy grid scale',
            'Original grid maximum (required; never inferred from coordinates)',
            100,
            1,
            2**31 - 1,
        )
        if not accepted:
            return
        target, _ = QFileDialog.getSaveFileName(
            self.window,
            'Choose a new normalized session',
            'Migrated.maus',
            'Mouse session (*.maus)',
        )
        if not target:
            return

        def convert() -> None:
            result = migrate_legacy_grid(Path(source), Path(target), grid_size=scale)
            self.controller.open(Path(target))
            QMessageBox.information(
                self.window,
                'Migration complete',
                '\n'.join(result.steps) + f'\nOriginal SHA256: {result.source_sha256}',
            )

        self.desktop.attempt(convert)

    def version(self) -> None:
        if self.controller.busy:
            self.window.show_error(
                'Stop the current operation before saving a version.'
            )
            return
        path, _ = QFileDialog.getSaveFileName(
            self.window,
            'Save a named version to a new file',
            'Version-1.maus',
            'Mouse session (*.maus)',
        )
        if not path:
            return

        def write() -> None:
            target = Path(path)
            self.controller.check_destination(target)
            save_version(target, with_checksum(self.controller.editor.session))
            self.window.status_label.setText(
                f'Saved version {target.name} · active document unchanged'
            )

        self.desktop.attempt(write)
