"""MainWindow-Mixin: Regler/Rueckgaengig, HSL, lokale Korrekturen & Retusche, Geometrie
(Zuschnitt/Drehen/Spiegeln), Ansicht (Vorher/Nachher, Clipping), Einstellungen kopieren/einfuegen."""
from __future__ import annotations

from .theme import apply_theme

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


class EditingMixin:
    def checkpoint(self, key=None):
        """Aktuellen Zustand merken. Gleiche `key` kurz nacheinander (Regler ziehen) = ein Schritt."""
        if self.loading_ui or not self.current:
            return
        now = time.monotonic()
        k = (self.current, key)
        if key is not None and k == self._last_ck[0] and now - self._last_ck[1] < 0.8:
            self._last_ck = (k, now)
            return
        self._last_ck = (k, now)
        st = self.undo_stacks.setdefault(self.current, [])
        st.append(self.settings[self.current].copy())
        del st[:-100]
        self.redo_stacks.setdefault(self.current, []).clear()

    def _restore(self, new):
        self.settings[self.current] = new
        self._last_ck = (None, 0.0)
        self.refresh_controls(new)
        self.sync_view(False)
        self.request_render(False)

    def undo(self):
        st = self.undo_stacks.get(self.current)
        if not st:
            self.statusBar().showMessage("Nichts rückgängig zu machen", 3000)
            return
        self.redo_stacks.setdefault(self.current, []).append(self.settings[self.current].copy())
        self._restore(st.pop())
        self.statusBar().showMessage(f"Rückgängig ({len(st)} weitere Schritte)", 3000)

    def redo(self):
        st = self.redo_stacks.get(self.current)
        if not st:
            self.statusBar().showMessage("Nichts zu wiederholen", 3000)
            return
        self.undo_stacks.setdefault(self.current, []).append(self.settings[self.current].copy())
        self._restore(st.pop())
        self.statusBar().showMessage("Wiederholt", 3000)

    def refresh_hsl(self):
        s = self.settings.get(self.current)
        vals = s.hsl.get(self.hsl_band.currentText(), [0, 0, 0]) if s else [0, 0, 0]
        for sl, v in zip(self.hsl_sliders, vals):
            sl.blockSignals(True)
            sl.setValue(int(v))
            sl.blockSignals(False)

    def on_hsl(self, n, v):
        if self.loading_ui or not self.current:
            return
        self.checkpoint("hsl")
        s = self.settings[self.current]
        band = self.hsl_band.currentText()
        cur = list(s.hsl.get(band, [0, 0, 0]))
        cur[n] = v
        s.hsl[band] = cur
        self.request_render(True)

    def reset_hsl(self):
        if not self.current:
            return
        self.checkpoint()
        self.settings[self.current].hsl = {}
        self.refresh_hsl()
        self.request_render(False)

    MASK_NAMES = {"linear": "Verlauf", "radial": "Radial", "ellipse": "Ellipse", "brush": "Pinsel"}

    MASK_DEFAULT_EV = {"linear": -1.0, "radial": 0.5, "ellipse": 0.5, "brush": 0.5}

    def refresh_masks(self):
        s = self.settings.get(self.current)
        masks = s.masks if s else []
        self.mask_list.blockSignals(True)
        self.mask_list.clear()
        for i, m in enumerate(masks):
            self.mask_list.addItem(f"{i + 1}. {self.MASK_NAMES.get(m.get('kind'), '?')}")
        self.sel_mask = min(self.sel_mask, len(masks) - 1)
        self.mask_list.setCurrentRow(self.sel_mask)
        self.mask_list.blockSignals(False)
        self.view.masks = masks
        self.view.spots = s.spots if s else []
        self.view.sel_mask = self.sel_mask
        self.spot_label.setText(f"{len(self.view.spots)} Stellen")
        self.load_mask_sliders()
        self.view.update()

    def _sel(self):
        s = self.settings.get(self.current)
        if s and 0 <= self.sel_mask < len(s.masks):
            return s.masks[self.sel_mask]
        return None

    def load_mask_sliders(self):
        m = self._sel()
        dflt = {"feather": 0.5, "amount": 1.0}
        for key, (sl, scale) in self.mask_sliders.items():
            sl.blockSignals(True)
            sl.setValue(round((m.get(key, dflt.get(key, 0.0)) if m else dflt.get(key, 0.0)) * scale))
            sl.setEnabled(m is not None)
            sl.blockSignals(False)
        for cb, key, d in ((self.mask_invert, "invert", False), (self.mask_on, "on", True)):
            cb.blockSignals(True)
            cb.setChecked(bool(m.get(key, d)) if m else d)
            cb.setEnabled(m is not None)
            cb.blockSignals(False)

    def _local_toggled(self, open_):
        self.view.local_visible = open_
        if not open_ and self.view.tool:
            self.view.tool, self.view._tdrag = None, None
            self.view.unsetCursor()
        self.view.update()

    def start_mask_tool(self, kind):
        if not self.current or self.session is None:
            return
        if self.crop_mode:
            self.toggle_crop(False)
        self.pick_btn.setChecked(False)
        self.view.tool = kind
        self.view.tool_r = self.brush_size.value() / 1000.0
        self.view.setCursor(Qt.CrossCursor)
        self.view.setFocus()
        hint = {"linear": "Verlauf: ziehen von „voller Wirkung“ nach „keine Wirkung“",
                "radial": "Radial: Mitte klicken und bis zum Rand ziehen",
                "ellipse": "Ellipse: von Ecke zu Ecke aufziehen (Klick = Standardgröße); danach am oberen Griff drehen",
                "brush": "Pinsel: im Bild malen (mehrere Striche möglich), Esc = fertig"}[kind]
        self.statusBar().showMessage(hint + " (Esc = abbrechen)", 10000)

    def start_spot_tool(self):
        if not self.current or self.session is None:
            return
        if self.crop_mode:
            self.toggle_crop(False)
        self.view.tool = "spot"
        self.view.tool_r = self.brush_size.value() / 1000.0
        self.view.setCursor(Qt.CrossCursor)
        self.view.setFocus()
        self.statusBar().showMessage("Stempel: auf die Störung klicken (ziehen = Größe), danach die Quelle anklicken", 10000)

    def on_tool_done(self, kind, data):
        if not self.current:
            return
        s = self.settings[self.current]
        if kind == "cancel":
            self._pending_spot = None
            self.statusBar().showMessage("Werkzeug beendet", 3000)
            return
        if kind == "spot":
            self._pending_spot = data
            self.view.tool = "spot_src"
            self.view.setCursor(Qt.CrossCursor)
            self.statusBar().showMessage("Jetzt die Quelle (saubere Stelle) anklicken", 10000)
            return
        self.checkpoint()
        if kind == "spot_src" and self._pending_spot:
            x, y, r = self._pending_spot
            self._pending_spot = None
            s.spots.append({"x": x, "y": y, "r": r, "sx": data[0], "sy": data[1],
                            "mode": "heal" if self.spot_mode.currentIndex() == 0 else "clone"})
        elif kind == "linear":
            s.masks.append({"kind": "linear", "x0": data[0], "y0": data[1], "x1": data[2], "y1": data[3],
                            "ev": self.MASK_DEFAULT_EV["linear"]})
            self.sel_mask = len(s.masks) - 1
        elif kind == "radial":
            s.masks.append({"kind": "radial", "cx": data[0], "cy": data[1], "rx": data[2], "ry": data[2],
                            "feather": 0.5, "ev": self.MASK_DEFAULT_EV["radial"]})
            self.sel_mask = len(s.masks) - 1
        elif kind == "ellipse":
            s.masks.append({"kind": "ellipse", "cx": data[0], "cy": data[1], "rx": data[2], "ry": data[3],
                            "feather": 0.5, "ev": self.MASK_DEFAULT_EV["ellipse"]})
            self.sel_mask = len(s.masks) - 1
        elif kind == "brush":
            m = self._sel()
            if m is None or m.get("kind") != "brush":
                m = {"kind": "brush", "strokes": [], "radius": self.brush_size.value() / 1000.0, "feather": 0.5,
                     "ev": self.MASK_DEFAULT_EV["brush"]}
                s.masks.append(m)
                self.sel_mask = len(s.masks) - 1
            m["strokes"].append([list(p) for p in data])
        self.refresh_masks()
        self.request_render(False)

    def on_mask_selected(self, row):
        self.sel_mask = row
        self.view.sel_mask = row
        self.load_mask_sliders()
        self.view.update()

    def on_mask_moved(self, i, new):
        """Griff an der Maske gezogen (new=None: Ziehen beendet)."""
        s = self.settings.get(self.current)
        if new is None:
            self.request_render(False)
            return
        if not s or not 0 <= i < len(s.masks):
            return
        self.checkpoint("maskmove")
        s.masks[i].update(new)
        self.view.update()
        self.request_render(True)

    def on_mask_slider(self, key, v):
        m = self._sel()
        if m is None or self.loading_ui:
            return
        self.checkpoint("mask" + key)
        m[key] = v
        self.view.update()
        self.request_render(True)

    def delete_mask(self):
        s = self.settings.get(self.current)
        if not s or self._sel() is None:
            return
        self.checkpoint()
        del s.masks[self.sel_mask]
        self.sel_mask = min(self.sel_mask, len(s.masks) - 1)
        self.refresh_masks()
        self.request_render(False)

    def delete_last_spot(self):
        s = self.settings.get(self.current)
        if not s or not s.spots:
            return
        self.checkpoint()
        s.spots.pop()
        self.refresh_masks()
        self.request_render(False)

    def _transfer(self, src, dst_path):
        new = src.copy()
        old = self.settings[dst_path]
        for k in GEOMETRY_KEYS + LOCAL_KEYS:
            setattr(new, k, getattr(old, k))
        if self.keep_chk.isChecked():
            for k in PER_IMAGE_KEYS:
                setattr(new, k, getattr(old, k))
        self.settings[dst_path] = new

    def copy_settings(self):
        if self.current:
            self.clip_settings = self.settings[self.current].copy()
            self.statusBar().showMessage("Einstellungen kopiert (Strg/Cmd+Shift+V = einfügen)", 5000)

    def paste_settings(self):
        src = getattr(self, "clip_settings", None)
        if not self.current or src is None:
            return
        self.checkpoint()
        self._transfer(src, self.current)
        self.refresh_controls(self.settings[self.current])
        self.request_render(False)
        self.statusBar().showMessage("Einstellungen eingefügt", 4000)

    def sync_selected(self):
        if not self.current:
            return
        src = self.settings[self.current]
        n = 0
        for it in self.list.selectedItems():
            p = it.data(Qt.UserRole)
            if p != self.current:
                self._transfer(src, p)
                n += 1
        self.statusBar().showMessage(f"Einstellungen auf {n} ausgewählte Bilder übertragen "
                                     "(mehrere Bilder: Strg/Cmd- oder Shift-Klick im Filmstreifen)", 7000)

    def toggle_split(self):
        self.split = not self.split
        self.view.split = self.split
        self.view.update()
        self.request_render(False)
        self.statusBar().showMessage("Vorher/Nachher-Teilung: links nachher, rechts vorher" if self.split
                                     else "Teilung aus", 4000)

    def toggle_clip(self):
        self.clip_overlay = not self.clip_overlay
        self.request_render(False)
        self.statusBar().showMessage("Clipping-Warnung: rot = Lichter abgeschnitten, blau = Tiefen" if self.clip_overlay
                                     else "Clipping-Warnung aus", 4000)

    def toggle_theme(self):
        dark = str(self.qs.value("dark", "true")).lower() != "true"
        self.qs.setValue("dark", dark)
        apply_theme(QApplication.instance(), dark)
        for p in self.items:
            self.update_item(p)

    def show_help(self):
        txt = ("<table cellpadding=3>"
               "<tr><td><b>← →</b></td><td>vorheriges / nächstes Bild</td></tr>"
               "<tr><td><b>↑ ↓</b></td><td>zuletzt benutztes Auswahlmenü durchschalten</td></tr>"
               "<tr><td><b>Strg/Cmd+Z, +Shift+Z</b></td><td>Rückgängig / Wiederholen</td></tr>"
               "<tr><td><b>R</b></td><td>Zuschneiden</td></tr>"
               "<tr><td><b>W</b></td><td>Weißabgleich-Pipette</td></tr>"
               "<tr><td><b>S</b></td><td>Stempel (Retusche)</td></tr>"
               "<tr><td><b>\\</b></td><td>Vorher/Nachher-Teilung</td></tr>"
               "<tr><td><b>J</b></td><td>Clipping-Warnung</td></tr>"
               "<tr><td><b>0 / 1</b></td><td>Ansicht einpassen / 100 % (Lupe)</td></tr>"
               "<tr><td><b>Strg/Cmd+1…5, +0</b></td><td>Sterne vergeben / löschen</td></tr>"
               "<tr><td><b>P / X</b></td><td>Pick / Ablehnen</td></tr>"
               "<tr><td><b>Entf</b></td><td>Bild in den Ordner _TRASH verschieben (↩ in der Kachel stellt es wieder her)</td></tr>"
               "<tr><td><b>Strg/Cmd+Shift+C / V</b></td><td>Einstellungen kopieren / einfügen</td></tr>"
               "<tr><td><b>Esc</b></td><td>Werkzeug beenden</td></tr></table>")
        QMessageBox.information(self, "Tastenkürzel", txt)

    def step_image(self, d: int):
        if QApplication.activeModalWidget() is not None or not self.isActiveWindow():
            return
        n = self.list.count()
        if not n:
            return
        row = max(0, min(n - 1, self.list.currentRow() + d))
        if row != self.list.currentRow():
            self.list.setCurrentRow(row)       # loest on_select aus -> Bild wird sofort geladen
            self.list.scrollToItem(self.list.currentItem())

    def save_settings_file(self):
        if not self.current:
            return
        f, _ = QFileDialog.getSaveFileName(self, "Einstellungen speichern", "fujisim-settings.json",
                                           "JSON (*.json)")
        if not f:
            return
        s = self.settings[self.current]
        Path(f).write_text(s.to_json())
        self.statusBar().showMessage(f"Einstellungen gespeichert: {f}", 6000)

    def load_settings_file(self):
        if not self.current:
            return
        f, _ = QFileDialog.getOpenFileName(self, "Einstellungen laden", "", "JSON (*.json)")
        if not f:
            return
        try:
            d = json.loads(Path(f).read_text())
            new = EditSettings.from_dict(d.get("settings", d))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Einstellungen", f"Datei konnte nicht gelesen werden: {exc}")
            return
        self.checkpoint()
        self.settings[self.current] = new
        self.refresh_controls(new)
        self.request_render(False)
        self.statusBar().showMessage(f"Einstellungen geladen: {Path(f).name}", 6000)

    def set_controls_enabled(self, on: bool):
        for w in (self.sim_box, self.auto_chk, self.apply_btn, self.before_btn, self.preset_box,
                  *self.preset_btns, *self.combos.values(), *self.geo_widgets, *self.local_widgets,
                  self.pick_btn, self.auto_wb_btn, self.hot_chk, *self.hsl_sliders):
            w.setEnabled(on)
        for sl, *_ in self.sliders.values():
            sl.setEnabled(on)

    def view_settings(self, s: EditSettings) -> EditSettings:
        """Im Zuschneiden-Modus wird die ganze (gedrehte) Arbeitsflaeche gezeigt, der Rahmen liegt als Overlay darueber."""
        if self.crop_mode:
            v = s.copy()
            v.crop_x = v.crop_y = 0.0
            v.crop_w = v.crop_h = 1.0
            return v
        return s

    def _ratio(self, s: EditSettings) -> float:
        name = s.crop_aspect
        if name == "Frei":
            return 0.0
        if name == "Original" and self.session is not None:
            cw, ch = geometry.canvas_size(s, self.session.W, self.session.H)
            return cw / ch
        return geometry.ASPECTS.get(name) or 0.0

    def sync_view(self, reset: bool):
        """Bildgroesse der Ansicht (Ergebnis bzw. Arbeitsflaeche), Zuschnitt-Overlay und Seitenverhaeltnis abgleichen."""
        if self.session is None or not self.current:
            return
        s = self.settings[self.current]
        sv = self.view_settings(s)
        ow, oh = geometry.out_size(sv, self.session.W, self.session.H)
        self.view.set_size(ow, oh, reset=reset)
        self.view.crop_mode = self.crop_mode
        self.view.crop_rect = (s.crop_x, s.crop_y, s.crop_w, s.crop_h)
        self.view.crop_ratio = self._ratio(s)
        W, H = self.session.W, self.session.H
        self.view.crop_ok = lambda r, s=s: geometry.inside_fraction(s, W, H, rect=r) >= 0.9999
        self.view.update()

    def toggle_pick(self, on: bool):
        if on and not self.current:
            self.pick_btn.setChecked(False)
            return
        if on and self.crop_mode:
            self.toggle_crop(False)
        self.view.pick_mode = bool(on)
        self.view.setCursor(Qt.CrossCursor if on else Qt.ArrowCursor)
        if on:
            self.view.setFocus()
            self.statusBar().showMessage("Pipette: auf eine neutrale Stelle klicken (Esc = abbrechen)", 8000)

    PICK_R = (4, 12, 30)

    def _apply_neutral(self, p, label):
        s = self.settings[self.current]
        p = np.asarray(p, np.float64)
        if p.min() <= 1e-4 or p.max() > 0.98:
            self.statusBar().showMessage(f"{label}: Stelle zu dunkel oder überbelichtet", 6000)
            return
        self.checkpoint()
        g = pipeline.gains_for_neutral(p, flog.official_lut(s.sim) is not None)
        s.wb_mode, s.wb_gain_r, s.wb_gain_b = "Custom", float(g[0]), float(g[2])
        s.wb_shift_r = s.wb_shift_b = 0.0
        self.refresh_controls(s)
        self.request_render(False)
        pn = p / p.max()
        self.statusBar().showMessage(f"{label}: gemessen R {pn[0]:.2f} G {pn[1]:.2f} B {pn[2]:.2f} → Gain R×{g[0]:.2f}, B×{g[2]:.2f}", 8000)

    def on_picked(self, x, y):
        self.pick_btn.setChecked(False)
        if x < 0 or not self.current or self.session is None:
            return
        s = self.settings[self.current]
        r = self.PICK_R[max(0, self.pick_size.currentIndex())]
        self._apply_neutral(self.session.sample_linear(s, x, y, r), "Pipette")

    def auto_white_balance(self):
        if not self.current or self.session is None:
            return
        p = self.session.auto_white()
        if p is None:
            self.statusBar().showMessage("Auto-Weißabgleich: nicht genug verwertbare Pixel", 6000)
            return
        self._apply_neutral(p, "Auto-WB")

    def toggle_crop(self, on: bool):
        if not self.current:
            return
        self.crop_mode = bool(on)
        if self.crop_btn.isChecked() != self.crop_mode:
            self.crop_btn.blockSignals(True)
            self.crop_btn.setChecked(self.crop_mode)
            self.crop_btn.blockSignals(False)
        if self.session is not None and not self.crop_mode:
            geometry.fit_crop(self.settings[self.current], self.session.W, self.session.H)
        self.sync_view(True)
        self.request_render(False)
        self.view.setFocus()
        self.statusBar().showMessage("Zuschneiden: Rahmen ziehen, Enter oder Doppelklick = fertig" if self.crop_mode
                                     else "Zuschnitt übernommen", 6000)

    def on_view_crop(self, rect):
        if self.current:
            self.checkpoint("crop")
            s = self.settings[self.current]
            s.crop_x, s.crop_y, s.crop_w, s.crop_h = rect
            if self.session is not None:
                ow, oh = geometry.out_size(s, self.session.W, self.session.H)
                self.statusBar().showMessage(f"Zuschnitt {ow} × {oh} px")

    def on_aspect(self, name):
        if self.loading_ui or not self.current or self.session is None:
            return
        self.checkpoint()
        s = self.settings[self.current]
        s.crop_aspect = name
        ratio = self._ratio(s)
        if name == "Original":
            s.crop_x = s.crop_y = 0.0
            s.crop_w = s.crop_h = 1.0
            geometry.fit_crop(s, self.session.W, self.session.H)
        elif ratio > 0:
            geometry.aspect_crop(s, self.session.W, self.session.H, ratio)
        self.sync_view(not self.crop_mode)
        self.request_render(False)

    def swap_aspect(self):
        inv = {"4:5": "5:4", "5:4": "4:5", "3:2": "2:3", "2:3": "3:2", "16:9": "9:16", "9:16": "16:9",
               "4:3": "3:4", "3:4": "4:3"}
        name = self.aspect_box.currentText()
        if name in inv:
            self.aspect_box.setCurrentText(inv[name])       # loest on_aspect aus

    def rotate90(self, d: int):
        if not self.current:
            return
        self.checkpoint()
        s = self.settings[self.current]
        x, y, w, h = s.crop_x, s.crop_y, s.crop_w, s.crop_h
        if d > 0:       # im Uhrzeigersinn: Zuschnitt dreht mit
            s.crop_x, s.crop_y, s.crop_w, s.crop_h = 1 - y - h, x, h, w
        else:
            s.crop_x, s.crop_y, s.crop_w, s.crop_h = y, 1 - x - w, h, w
        s.rot90 = (s.rot90 + d) % 4
        self.sync_view(True)
        self.request_render(False)

    def flip(self, axis: str):
        """Spiegelt das *Ergebnis* (nicht die Quelle): bei ungerader 90°-Drehung vertauschen sich die Achsen."""
        if not self.current:
            return
        self.checkpoint()
        s = self.settings[self.current]
        odd = s.rot90 % 2 == 1
        if axis == "h":
            if odd:
                s.flip_v = not s.flip_v
            else:
                s.flip_h = not s.flip_h
            s.crop_x = 1 - s.crop_x - s.crop_w
        else:
            if odd:
                s.flip_h = not s.flip_h
            else:
                s.flip_v = not s.flip_v
            s.crop_y = 1 - s.crop_y - s.crop_h
        s.angle = -s.angle if s.angle else 0.0
        self.refresh_controls(s)
        self.sync_view(True)
        self.request_render(False)

    def reset_geometry(self):
        if not self.current:
            return
        self.checkpoint()
        s = self.settings[self.current]
        for k in GEOMETRY_KEYS:
            setattr(s, k, getattr(EditSettings(), k))
        self.refresh_controls(s)
        self.sync_view(True)
        self.request_render(False)

    def refresh_controls(self, s: EditSettings):
        self.loading_ui = True
        self.sim_box.setCurrentText(s.sim)
        for key, cb in self.combos.items():
            cb.setCurrentText(getattr(s, key))
        self.auto_chk.setChecked(s.auto_exposure)
        for key, (sl, val, scale, dec) in self.sliders.items():
            sl.setValue(round(getattr(s, key) * scale))
            val.setText(f"{getattr(s, key):.{dec}f}")
        self.lut_label.setText(Path(s.lut_path).name if s.lut_path else "keine")
        self.aspect_box.setCurrentText(s.crop_aspect)
        for pre, wheel in self.wheels.items():
            wheel.set_value(getattr(s, f"{pre}_h"), getattr(s, f"{pre}_s"))
        self.curve_ed.set_curves(s)
        self.update_note(s.sim)
        self.hot_chk.setChecked(s.hotpix)
        self.refresh_hsl()
        self.refresh_masks()
        self.loading_ui = False

    def set_value(self, key, value):
        if self.loading_ui or not self.current:
            return
        self.checkpoint(key)
        setattr(self.settings[self.current], key, value)
        if key == "angle" and self.session is not None:
            geometry.fit_crop(self.settings[self.current], self.session.W, self.session.H)
            self.sync_view(False)
        self.request_render(True)

    def on_slider(self, key, raw):
        sl, val, scale, dec = self.sliders[key]
        v = raw / scale
        val.setText(f"{v:.{dec}f}")
        self.set_value(key, v)

    def on_wheel(self, pre, hue, sat):
        if self.loading_ui or not self.current:
            return
        self.checkpoint("wheel_" + pre)
        s = self.settings[self.current]
        setattr(s, f"{pre}_h", float(hue))
        setattr(s, f"{pre}_s", float(sat))
        self.request_render(True)

    def on_curve(self, key, pts):
        if self.loading_ui or not self.current:
            return
        self.checkpoint("curve_" + key)
        setattr(self.settings[self.current], key, [list(map(float, p)) for p in pts])
        self.request_render(True)

    def reset_curves(self):
        if not self.current:
            return
        self.checkpoint()
        s = self.settings[self.current]
        ident = EditSettings()
        for k in ("curve", "curve_r", "curve_g", "curve_b"):
            setattr(s, k, [list(p) for p in getattr(ident, k)])
        self.curve_ed.set_curves(s)
        self.request_render(False)

    def set_before(self, on):
        self.show_before = on
        self.request_render(False)

    def reset_current(self):
        if self.current:
            self.checkpoint()
            old = self.settings[self.current]
            new = EditSettings()
            for k in LOCAL_KEYS:
                setattr(new, k, [])      # echte Defaults (alle Regler neutral), nicht die Startwerte neuer Bilder
            for k in GEOMETRY_KEYS:   # Zuschnitt/Drehung haben einen eigenen Zuruecksetzen-Knopf
                setattr(new, k, getattr(old, k))
            self.settings[self.current] = new
            self.refresh_controls(self.settings[self.current])
            self.request_render(False)

    def apply_to_all(self):
        if not self.current:
            return
        src = self.settings[self.current]
        n = 0
        for path in self.settings:
            if path == self.current:
                continue
            self._transfer(src, path)
            n += 1
        self.statusBar().showMessage(f"Einstellungen auf {n} weitere Bilder übertragen", 6000)
