"""Regler mit Doppelklick-Reset."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QSlider


class ResetSlider(QSlider):
    """Doppelklick setzt den Regler auf den Standardwert zurück."""

    def __init__(self, default):
        super().__init__(Qt.Horizontal)
        self.default = default

    def mouseDoubleClickEvent(self, e):
        self.setValue(self.default)
