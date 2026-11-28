"""Einklappbarer Abschnitt: kleine Kopfzeile in Versalien + Inhalt (QFormLayout in `form`)."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFormLayout, QFrame, QLabel, QVBoxLayout, QWidget


class Section(QWidget):
    toggled = Signal(bool)

    def __init__(self, title: str, open_: bool = True):
        super().__init__()
        self._title, self._open = title, open_
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 4)
        lay.setSpacing(6)
        self.head = QLabel()
        self.head.setObjectName("sectionhead")
        self.head.setCursor(Qt.PointingHandCursor)
        self.head.mousePressEvent = lambda e: self.collapse(self._open)
        line = QFrame()
        line.setObjectName("sectionline")
        self.body = QWidget()
        self.form = QFormLayout(self.body)
        self.form.setContentsMargins(0, 2, 0, 0)
        self.form.setVerticalSpacing(5)
        self.form.setLabelAlignment(Qt.AlignLeft)
        self.form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        lay.addWidget(self.head)
        lay.addWidget(line)
        lay.addWidget(self.body)
        self._sync()

    def _sync(self):
        self.head.setText(("▾  " if self._open else "▸  ") + self._title.upper())
        self.body.setVisible(self._open)

    def isChecked(self) -> bool:
        return self._open

    def setChecked(self, on: bool):
        self.collapse(not on)

    def collapse(self, collapsed: bool = True):
        self._open = not collapsed
        self._sync()
        self.toggled.emit(self._open)
