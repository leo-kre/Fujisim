"""MainWindow-Mixin: Presets (laden/speichern/loeschen), Rezepte (einfuegen/kopieren), eigene LUT."""
from __future__ import annotations

from __future__ import annotations
import gc
import math
import shutil
from dataclasses import asdict
import json
import os
import sys
import threading
import time
from pathlib import Path
import numpy as np
from PySide6.QtCore import QBuffer, QEvent, QPoint, QPointF, QRect, QSettings, QObject, QRectF, QSize, QRunnable, Qt, QThread, QThreadPool, QTimer, Signal
from PySide6.QtGui import (QAction, QBrush, QConicalGradient, QCursor, QColorSpace, QFont, QKeySequence, QPen, QPolygonF,
                           QRadialGradient, QShortcut, QColor, QIcon, QImage, QImageReader, QPainter, QPalette, QPixmap,
                           QSurfaceFormat)
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout,
    QLabel, QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QProgressDialog,
    QInputDialog, QPlainTextEdit, QPushButton, QScrollArea, QSlider, QSplitter, QVBoxLayout, QWidget, QDialog,
    QDialogButtonBox, QGridLayout, QSpinBox, QLineEdit, QProgressBar, QStyle, QStyledItemDelegate, QTabBar, QStackedWidget,
)
from .. import raw_io
from .. import adjust, flog, icc, naming, geometry, grading, pipeline, presets, recipe
from ..engine import ImageSession, export_file, resize_zoom
from ..film import FILMS
from ..settings import (DR_CHOICES, EFFECT_CHOICES, GEOMETRY_KEYS, LOCAL_KEYS, GRAIN_SIZES, MONO_FILTERS_LIST, PER_IMAGE_KEYS,
                       WB_MODES, EditSettings, app_defaults)


class PresetMixin:
    def update_note(self, name):
        src = ("Offizielle Fuji-LUT" if name in flog.available_sims()
               else f"abgeleitet aus {flog.DERIVED[name]}-LUT + gelernte Korrektur" if name in flog.DERIVED
               else "Näherung (keine Fuji-LUT vorhanden)")
        self.note.setText(f"{src} – {FILMS[name].note}" if name in FILMS else src)

    def on_sim(self, name):
        self.update_note(name)
        self.set_value("sim", name)

    def choose_lut_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Ordner mit den Fuji-LUTs (.cube)", str(flog.lut_dir()))
        if d:
            flog.set_lut_dir(d)
            n = len(flog.available_sims())
            self.statusBar().showMessage(f"{n} Fuji-LUTs gefunden in {d}", 8000)
            if self.current:
                self.update_note(self.settings[self.current].sim)
                self.request_render(False)

    def paste_recipe(self):
        if not self.current:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("Fuji-Rezept einfügen")
        dlg.resize(460, 420)
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel("Rezept als Text einfügen (z. B. von fujixweekly):"))
        edit = QPlainTextEdit()
        edit.setPlaceholderText("Film Simulation: Classic Chrome\nDynamic Range: DR400\nHighlight: +1\n"
                                "Shadow: +1.5\nColor: +4\nGrain Effect: Strong, Small\n"
                                "White Balance: Auto, +2 Red & -5 Blue")
        lay.addWidget(edit)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        if dlg.exec() != QDialog.Accepted:
            return
        self.checkpoint()
        new, applied, unknown = recipe.apply_recipe(self.settings[self.current], edit.toPlainText())
        self.settings[self.current] = new
        self.refresh_controls(new)
        self.request_render(False)
        msg = f"Rezept angewendet ({len(applied)} Werte)"
        if unknown:
            msg += f", nicht erkannt: {len(unknown)} Zeile(n)"
        self.statusBar().showMessage(msg, 8000)

    def copy_recipe(self):
        if self.current:
            QApplication.clipboard().setText(recipe.to_text(self.settings[self.current]))
            self.statusBar().showMessage("Rezept in die Zwischenablage kopiert", 5000)

    def load_lut(self):
        if not self.current:
            return
        f, _ = QFileDialog.getOpenFileName(self, "3D-LUT", "", "Cube LUT (*.cube)")
        if f:
            try:
                from .engine import get_lut
                get_lut(f)
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "LUT", str(exc))
                return
            self.checkpoint()
            self.settings[self.current].lut_path = f
            self.lut_label.setText(Path(f).name)
            self.request_render(False)

    def clear_lut(self):
        if self.current:
            self.settings[self.current].lut_path = ""
            self.lut_label.setText("keine")
            self.request_render(False)

    def refresh_presets(self, select: str | None = None):
        self.preset_box.blockSignals(True)
        self.preset_box.clear()
        self.preset_box.addItem("– Preset wählen –")
        for name in presets.list_presets():
            self.preset_box.addItem(name)
            try:
                meta = presets.load(name)
                tip = "\n".join(x for x in (meta.get("note", ""), meta.get("source", "")) if x)
            except Exception:  # noqa: BLE001
                tip = ""
            self.preset_box.setItemData(self.preset_box.count() - 1, tip, Qt.ToolTipRole)
        if select:
            i = self.preset_box.findText(select, Qt.MatchFixedString)
            self.preset_box.setCurrentIndex(max(i, 0))
        self.preset_box.blockSignals(False)

    def _selected_preset(self):
        i = self.preset_box.currentIndex()
        return self.preset_box.itemText(i) if i > 0 else None

    def on_preset_chosen(self, idx):
        if idx <= 0 or not self.current:
            return
        name = self.preset_box.itemText(idx)
        self.checkpoint()
        try:
            new = presets.apply_preset(self.settings[self.current], presets.load(name))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Preset", f"„{name}“ konnte nicht geladen werden: {exc}")
            return
        self.settings[self.current] = new
        self.refresh_controls(new)
        self.request_render(False)
        self.statusBar().showMessage(f"Preset „{name}“ angewendet (Belichtung bleibt). "
                                     f"„Apply to all“ überträgt es auf alle Bilder.", 8000)

    def save_preset_as(self):
        if not self.current:
            return
        name, ok = QInputDialog.getText(self, "Preset speichern", "Name des Presets:",
                                        text=self._selected_preset() or "")
        name = name.strip()
        if not ok or not name:
            return
        overwrite = False
        if presets.exists(name):
            r = QMessageBox.question(self, "Preset überschreiben",
                                     f"Ein Preset „{name}“ existiert bereits. Überschreiben?",
                                     QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if r != QMessageBox.Yes:
                return
            overwrite = True
        presets.save(name, self.settings[self.current], overwrite=overwrite)
        self.refresh_presets(name)
        self.statusBar().showMessage(f"Preset „{name}“ {'überschrieben' if overwrite else 'gespeichert'}", 6000)

    def overwrite_preset(self):
        name = self._selected_preset()
        if not self.current or not name:
            QMessageBox.information(self, "Preset", "Wähle zuerst ein Preset aus der Liste.")
            return
        r = QMessageBox.question(self, "Preset überschreiben",
                                 f"„{name}“ mit den aktuellen Einstellungen überschreiben?",
                                 QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if r == QMessageBox.Yes:
            presets.save(name, self.settings[self.current], overwrite=True)
            self.refresh_presets(name)
            self.statusBar().showMessage(f"Preset „{name}“ überschrieben", 6000)

    def delete_preset(self):
        name = self._selected_preset()
        if not name:
            QMessageBox.information(self, "Preset", "Wähle zuerst ein Preset aus der Liste.")
            return
        r = QMessageBox.question(self, "Preset löschen", f"Preset „{name}“ endgültig löschen?",
                                 QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if r == QMessageBox.Yes:
            presets.delete(name)
            self.refresh_presets()
            self.statusBar().showMessage(f"Preset „{name}“ gelöscht", 6000)
