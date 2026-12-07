"""The source-defined StrawberryMaus palette and quiet desktop controls."""

import sys
from math import hypot

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import QApplication

STRAWBERRY = '#FF6B6B'
LEAF = '#4ECDC4'
BACKGROUND = '#1A1A2E'
PANEL = '#202037'
TEXT = '#F1F0F7'
MUTED = '#ABAAC1'


def draw_event_path(
    painter: QPainter, start: QPointF, end: QPointF, *, node_size: float = 12,
) -> None:
    """Leave node interiors clear so hollow releases cannot look like presses."""
    delta = end - start
    length = hypot(delta.x(), delta.y())
    clearance = node_size / 2 + 4
    if length > clearance * 2:
        inset = delta * (clearance / length)
        painter.drawLine(start + inset, end - inset)


def draw_event_node(
    painter: QPainter,
    point: QPointF,
    kind: str,
    color: QColor,
    *,
    selected: bool = False,
    high_contrast: bool = False,
    node_size: float = 12,
) -> None:
    """Action shapes and a selection frame remain legible without color cues."""
    path = QPainterPath()
    x, y = point.x(), point.y()
    radius = node_size / 2
    if kind == 'drag':
        path.moveTo(x, y - radius)
        path.lineTo(x + radius, y)
        path.lineTo(x, y + radius)
        path.lineTo(x - radius, y)
        path.closeSubpath()
    elif kind == 'move':
        path.moveTo(x - radius + 1, y)
        path.lineTo(x + radius - 1, y)
        path.moveTo(x, y - radius + 1)
        path.lineTo(x, y + radius - 1)
    else:
        path.addEllipse(point, radius, radius)
    ink = QColor('#FFFFFF') if high_contrast else color
    painter.setBrush(ink if kind in ('click', 'drag') else Qt.BrushStyle.NoBrush)
    if high_contrast:
        painter.setPen(QPen(QColor('#000000'), 5))
        painter.drawPath(path)
    painter.setPen(QPen(ink, 2))
    painter.drawPath(path)
    if selected:
        painter.setBrush(Qt.BrushStyle.NoBrush)
        half_frame = radius + 4
        frame = QRectF(x - half_frame, y - half_frame, half_frame * 2, half_frame * 2)
        if high_contrast:
            painter.setPen(QPen(QColor('#000000'), 5))
            painter.drawRect(frame)
        painter.setPen(QPen(QColor('#FFFFFF' if high_contrast else TEXT), 2))
        painter.drawRect(frame)

STYLESHEET = f"""
QWidget {{ color: {TEXT}; font-size: 13px; }}
QMainWindow, QDialog {{ background: {BACKGROUND}; }}
QToolTip {{ color: {TEXT}; background: {PANEL}; border: 1px solid {MUTED}; }}
QMenuBar, QMenu {{ background: {BACKGROUND}; }}
QMenu::item:selected {{ background: #35354C; }}
QPushButton, QToolButton, QComboBox {{
    background: #2A2A42; border: 1px solid #42425A;
    border-radius: 5px; padding: 6px 10px;
}}
QPushButton:hover, QToolButton:hover {{ background: #37374F; }}
QPushButton:pressed, QToolButton:checked {{ background: #47475E; }}
QPushButton:disabled, QToolButton:disabled {{ color: #74748E; border-color: #313147; }}
QPushButton#recordButton {{ background: {STRAWBERRY}; color: {BACKGROUND};
    font-weight: 600; border-color: {STRAWBERRY}; }}
QPushButton#recordButton:disabled {{ background: #754550; color: #BDB0BD; }}
QPushButton#applyButton {{ border-color: {LEAF}; }}
QComboBox QAbstractItemView {{ background: {PANEL};
    selection-background-color: #42425A; }}
QLineEdit, QSpinBox, QDoubleSpinBox {{ background: {BACKGROUND};
    border: 1px solid #42425A; border-radius: 4px; padding: 5px; }}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QPushButton:focus, QComboBox:focus {{ border-color: {LEAF}; }}
QCheckBox {{ spacing: 5px; }}
QCheckBox::indicator {{ width: 13px; height: 13px; border: 1px solid {MUTED};
    border-radius: 3px; background: {BACKGROUND}; }}
QCheckBox::indicator:checked {{ background: {LEAF}; border-color: {LEAF}; }}
QScrollBar:horizontal {{ height: 10px; background: {BACKGROUND}; }}
QScrollBar::handle:horizontal {{ background: #55556F; min-width: 24px;
    border-radius: 4px; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
QSlider::groove:horizontal {{ height: 3px; background: #42425A; }}
QSlider::handle:horizontal {{ background: {LEAF}; width: 10px; margin: -4px 0;
    border-radius: 5px; }}
QFrame#propertiesPanel {{ background: {PANEL}; border-left: 1px solid #36364C; }}
QLabel#mutedLabel, QLabel#statusLabel {{ color: {MUTED}; }}
QLabel#errorLabel {{ color: {STRAWBERRY}; }}
"""


def apply_theme(app: QApplication) -> None:
    family = 'Avenir Next' if sys.platform == 'darwin' else 'Segoe UI'
    app.setFont(QFont(family, 10))
    app.setStyle('Fusion')
    palette = app.palette()
    from PySide6.QtGui import QColor

    palette.setColor(QPalette.ColorRole.Window, QColor(BACKGROUND))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Base, QColor(BACKGROUND))
    palette.setColor(QPalette.ColorRole.Text, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(LEAF))
    app.setPalette(palette)
    app.setStyleSheet(STYLESHEET)
