"""Regler mit Doppelklick-Reset."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QLineEdit, QSlider


class ResetSlider(QSlider):
    """Doppelklick setzt den Regler auf den Standardwert zurück."""

    def __init__(self, default):
        super().__init__(Qt.Horizontal)
        self.default = default

    def mouseDoubleClickEvent(self, e):
        self.setValue(self.default)


class ValueEdit(QLineEdit):
    """Zahl neben dem Regler: sieht aus wie ein Label, ein Klick macht sie zum Eingabefeld.
    Enter/Fokusverlust uebernimmt den Wert (`committed`), Esc verwirft ihn."""
    committed = Signal(str)

    def __init__(self, width: int = 46):
        super().__init__("")
        self.setObjectName("valedit")
        self.setFixedWidth(width)
        self.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.setToolTip("Klicken und Wert eintippen (Enter = übernehmen, Esc = verwerfen)")
        self._shown = ""
        self.editingFinished.connect(self._done)

    def setText(self, text: str):
        self._shown = text
        super().setText(text)

    def _done(self):
        txt = self.text()
        if txt != self._shown:
            self.committed.emit(txt)
        else:
            super().setText(self._shown)
        self.clearFocus()

    def focusInEvent(self, e):
        super().focusInEvent(e)
        self.selectAll()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            super().setText(self._shown)
            self.clearFocus()
            return
        super().keyPressEvent(e)
