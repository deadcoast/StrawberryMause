"""Edit exact metadata values without delimiter-based tag coercion."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from maus.domain.session import Metadata


class SessionDetailsDialog(QDialog):
    def __init__(self, parent: QWidget | None, metadata: Metadata) -> None:
        super().__init__(parent)
        self._original = metadata
        self.setWindowTitle('Session details')
        self.resize(440, 420)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.tags_list = QListWidget()
        self.tags_list.setAccessibleName('Session tags; edit individual tags')
        for tag in metadata.tags:
            self._append_tag(tag)
        form.addRow('Tags', self.tags_list)
        self.tag_entry = QLineEdit()
        self.tag_entry.setAccessibleName('New session tag')
        self.tag_entry.setPlaceholderText('Add a tag')
        self.tag_entry.returnPressed.connect(self.add_tag)
        self.tag_entry.installEventFilter(self)
        add = QPushButton('Add')
        add.clicked.connect(self.add_tag)
        remove = QPushButton('Remove selected')
        remove.clicked.connect(self.remove_selected_tags)
        row = QHBoxLayout()
        row.addWidget(self.tag_entry)
        row.addWidget(add)
        row.addWidget(remove)
        form.addRow(row)
        self.description_edit = QPlainTextEdit(metadata.description)
        self.description_edit.setAccessibleName('Session description')
        form.addRow('Description', self.description_edit)
        author = QLineEdit(metadata.author)
        author.setReadOnly(True)
        author.setAccessibleName('Session author, preserved')
        form.addRow('Author', author)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _append_tag(self, tag: str) -> None:
        item = QListWidgetItem(tag)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
        self.tags_list.addItem(item)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            watched is self.tag_entry
            and event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        ):
            self.add_tag()
            return True
        return super().eventFilter(watched, event)

    def add_tag(self) -> None:
        if self.tag_entry.text():
            self._append_tag(self.tag_entry.text())
            self.tag_entry.clear()

    def remove_selected_tags(self) -> None:
        for item in self.tags_list.selectedItems():
            self.tags_list.takeItem(self.tags_list.row(item))

    def result_metadata(self) -> Metadata:
        tags = []
        for index in range(self.tags_list.count()):
            item = self.tags_list.item(index)
            assert item is not None
            tags.append(item.text())
        return Metadata(
            tuple(tags), self.description_edit.toPlainText(), self._original.author
        )
