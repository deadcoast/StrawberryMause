"""Review session alignment and same-button conflict decisions before one edit."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from maus.domain.conflicts import ConflictProposal, merge_proposal
from maus.domain.session import MausDataMap


class MergeDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None,
        base: MausDataMap,
        incoming: MausDataMap,
        target_ms: int,
    ) -> None:
        super().__init__(parent)
        self._base, self._incoming = base, incoming
        self.proposal: ConflictProposal | None = None
        self.setWindowTitle('Merge session')
        self.resize(510, 450)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.alignment = QComboBox()
        self.alignment.addItems(
            ['Append', 'Align session starts', 'Align time anchors']
        )
        form.addRow('Placement', self.alignment)
        self.source_anchor = QLineEdit(
            str(incoming.events[0].time if incoming.events else 0)
        )
        self.target_anchor = QLineEdit(str(target_ms))
        form.addRow('Source anchor (ms)', self.source_anchor)
        form.addRow('Target anchor (ms)', self.target_anchor)
        hint = QLabel(
            'Target starts at the selected node, or the playhead.\n'
            'Anchor times may be copied from either session’s event properties.'
        )
        hint.setWordWrap(True)
        form.addRow(hint)
        self.policy = QComboBox()
        self.policy.addItem('Keep all events; report overlaps', None)
        self.policy.addItem('Keep the longest overlapping gesture', 'keep-longest')
        self.policy.addItem('Prefer the incoming session’s gesture', 'prefer-latest')
        form.addRow('Same-button overlaps', self.policy)
        layout.addLayout(form)
        self.review = QPlainTextEdit()
        self.review.setReadOnly(True)
        self.review.setAccessibleName('Merge preview and diagnostics')
        layout.addWidget(self.review)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText('Apply merge')
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.alignment.currentIndexChanged.connect(self.refresh)
        self.policy.currentIndexChanged.connect(self.refresh)
        self.source_anchor.editingFinished.connect(self.refresh)
        self.target_anchor.editingFinished.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        anchors = self.alignment.currentIndex() == 2
        self.source_anchor.setEnabled(anchors)
        self.target_anchor.setEnabled(anchors)
        try:
            offset = None
            if self.alignment.currentIndex() == 1:
                offset = 0
            elif anchors:
                source, target = (
                    int(self.source_anchor.text()),
                    int(self.target_anchor.text()),
                )
                if not 0 <= source <= self._incoming.header.duration:
                    raise ValueError(
                        'Source anchor must be within the incoming session.'
                    )
                if not 0 <= target <= self._base.header.duration:
                    raise ValueError(
                        'Target anchor must be within the current session.'
                    )
                offset = target - source
                if self._incoming.events and self._incoming.events[0].time + offset < 0:
                    raise ValueError(
                        'This alignment would create negative event times. '
                        'Choose a later target anchor.'
                    )
            self.proposal = merge_proposal(
                self._base,
                self._incoming,
                offset_ms=offset,
                policy=self.policy.currentData(),
            )
            result = self.proposal
            self.review.setPlainText(
                f'{len(self._incoming.events):,} incoming events → '
                f'{len(result.preview.events):,} events in the merged session.\n'
                f'{len(result.removed_ids):,} events removed by the selected policy.\n'
                'Apply makes one undoable edit. Both source files remain intact.\n\n'
                + ('\n'.join(result.diagnostics) or 'No conflicts found.')
            )
        except ValueError as error:
            self.proposal = None
            self.review.setPlainText(str(error))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(
            self.proposal is not None
        )

    def accept(self) -> None:
        # Recompute if Enter was pressed before an anchor field lost focus.
        self.refresh()
        if self.proposal is not None:
            super().accept()
