"""Bearbeitungslogik: Regler, HSL, Masken, Stempel, Zuschneiden/Drehen, Weißabgleich, Presets, Rezepte, LUT, Dateien.

Zustand liegt in `Document` (document.py); dieses Objekt verbindet Panel, Bildansicht und Renderer.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QInputDialog, QLabel,
                               QMessageBox, QPlainTextEdit, QVBoxLayout)

from ..core import luts, pipeline
from ..core.settings import EditSettings
from ..core.stages import geometry
from ..files import presets, recipe
from . import document as docops
from .panels import LOCAL_TABS

PICK_R = (4, 12, 30)
MASK_NAMES = {"linear": "Verlauf", "radial": "Radial", "ellipse": "Ellipse", "brush": "Pinsel"}
MASK_DEFAULT_EV = {"linear": -1.0, "radial": 0.5, "ellipse": 0.5, "brush": 0.5}
TOOL_HINTS = {"linear": "Verlauf: ziehen von „voller Wirkung“ nach „keine Wirkung“",
              "radial": "Radial: Mitte klicken und bis zum Rand ziehen",
              "ellipse": "Ellipse: von Ecke zu Ecke aufziehen (Klick = Standardgröße); danach am oberen Griff drehen",
              "brush": "Pinsel: im Bild malen (mehrere Striche möglich), Esc = fertig"}


class Editor:
    MASK_NAMES = MASK_NAMES

    def __init__(self, win):
        self.window = win
        self.win = win
        self.doc = win.doc
        self.view = win.view
        self.hist = win.hist
        self.panel = None                  # wird vom Fenster gesetzt (braucht self.hist)
        self.loading_ui = False
        self.sel_mask = -1
        self.crop_mode = False
        self.pending_spot = None
        self.last_combo = None
        self.clip_overlay = False
        self.split = False
        self.keep_wb = lambda: False       # vom Fenster ersetzt (Checkbox "pro Bild behalten")

    # ------------------------------------------------------------ Hilfen
    def cur(self) -> EditSettings | None:
        return self.doc.cur

    @property
    def session(self):
        return self.win.session

    def status(self, msg: str, ms: int = 0) -> None:
        self.win.statusBar().showMessage(msg, ms)

    def checkpoint(self, key=None) -> None:
        if not self.loading_ui:
            self.doc.checkpoint(key)

    def changed(self, interactive: bool = False) -> None:
        self.doc.touch()
        self.win.request_render(interactive)

    # ------------------------------------------------------------ Panel <-> Einstellungen
    def refresh_panel(self) -> None:
        s = self.cur()
        if s is not None and self.panel is not None:
            self.refresh_controls(s)

    def refresh_controls(self, s: EditSettings) -> None:
        self.loading_ui = True
        try:
            self.sel_mask = self.panel.refresh(s, self.sel_mask)
        finally:
            self.loading_ui = False
        self.sync_overlay(s)

    def sync_overlay(self, s: EditSettings | None = None) -> None:
        s = s or self.cur()
        self.view.masks = s.masks if s else []
        self.view.spots = s.spots if s else []
        self.view.sel_mask = self.sel_mask
        self.view.update()

    def set_value(self, key, value) -> None:
        if self.loading_ui or not self.doc.current:
            return
        self.checkpoint(key)
        setattr(self.cur(), key, value)
        if key == "angle" and self.session is not None:
            geometry.fit_crop(self.cur(), self.session.W, self.session.H)
            self.sync_view(False)
        self.changed(True)

    def remember_combo(self, cb) -> None:
        self.last_combo = cb

    def restore(self) -> None:
        self.refresh_controls(self.cur())
        self.sync_view(False)
        self.win.request_render(False)

    # ------------------------------------------------------------ Rueckgaengig
    def undo(self) -> None:
        n = self.doc.undo()
        if n is None:
            self.status("Nichts rückgängig zu machen", 3000)
            return
        self.restore()
        self.status(f"Rückgängig ({n} weitere Schritte)", 3000)

    def redo(self) -> None:
        if not self.doc.redo():
            self.status("Nichts zu wiederholen", 3000)
            return
        self.restore()
        self.status("Wiederholt", 3000)

    # ------------------------------------------------------------ HSL / Farbrad / Kurven
    def on_hsl(self, n, v) -> None:
        if self.loading_ui or not self.doc.current:
            return
        self.checkpoint("hsl")
        s = self.cur()
        band = self.panel.hsl_band.currentText()
        cur = list(s.hsl.get(band, [0, 0, 0]))
        cur[n] = v
        s.hsl[band] = cur
        self.changed(True)

    def reset_hsl(self) -> None:
        if not self.doc.current:
            return
        self.checkpoint()
        self.cur().hsl = {}
        self.panel.refresh_hsl(self.cur())
        self.changed()

    def on_wheel(self, pre, hue, sat) -> None:
        if self.loading_ui or not self.doc.current:
            return
        self.checkpoint("wheel_" + pre)
        s = self.cur()
        setattr(s, f"{pre}_h", float(hue))
        setattr(s, f"{pre}_s", float(sat))
        self.changed(True)

    def on_curve(self, key, pts) -> None:
        if self.loading_ui or not self.doc.current:
            return
        self.checkpoint("curve_" + key)
        setattr(self.cur(), key, [list(map(float, p)) for p in pts])
        self.changed(True)

    def reset_curves(self) -> None:
        if not self.doc.current:
            return
        self.checkpoint()
        s, ident = self.cur(), EditSettings()
        for k in ("curve", "curve_r", "curve_g", "curve_b"):
            setattr(s, k, [list(p) for p in getattr(ident, k)])
        self.panel.curve_ed.set_curves(s)
        self.changed()

    # ------------------------------------------------------------ Look / Presets / Rezept / LUT
    def on_sim(self, name) -> None:
        self.panel.update_note(name)
        self.set_value("sim", name)

    def choose_lut_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self.win, "Ordner mit den Fuji-LUTs (.cube)", str(luts.lut_dir()))
        if d:
            luts.set_lut_dir(d)
            self.status(f"{len(luts.available_sims())} Fuji-LUTs gefunden in {d}", 8000)
            if self.doc.current:
                self.panel.update_note(self.cur().sim)
                self.win.request_render(False)

    def load_lut(self) -> None:
        if not self.doc.current:
            return
        f, _ = QFileDialog.getOpenFileName(self.win, "3D-LUT", "", "Cube LUT (*.cube)")
        if not f:
            return
        try:
            luts.load_cached(f)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self.win, "LUT", str(exc))
            return
        self.checkpoint()
        self.cur().lut_path = f
        self.panel.lut_label.setText(Path(f).name)
        self.changed()

    def clear_lut(self) -> None:
        if self.doc.current:
            self.checkpoint()
            self.cur().lut_path = ""
            self.panel.lut_label.setText("keine")
            self.changed()

    def paste_recipe(self) -> None:
        if not self.doc.current:
            return
        dlg = QDialog(self.win)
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
        new, applied, unknown = recipe.apply_recipe(self.cur(), edit.toPlainText())
        self.doc.settings[self.doc.current] = new
        self.refresh_controls(new)
        self.changed()
        msg = f"Rezept angewendet ({len(applied)} Werte)"
        if unknown:
            msg += f", nicht erkannt: {len(unknown)} Zeile(n)"
        self.status(msg, 8000)

    def copy_recipe(self) -> None:
        if self.doc.current:
            QApplication.clipboard().setText(recipe.to_text(self.cur()))
            self.status("Rezept in die Zwischenablage kopiert", 5000)

    def on_preset_chosen(self, name: str) -> None:
        if not name or not self.doc.current:
            return
        self.checkpoint()
        try:
            new = presets.apply_preset(self.cur(), presets.load(name))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self.win, "Preset", f"„{name}“ konnte nicht geladen werden: {exc}")
            return
        self.doc.settings[self.doc.current] = new
        self.refresh_controls(new)
        self.changed()
        self.status(f"Preset „{name}“ angewendet (Belichtung bleibt). „Apply to all“ überträgt es auf alle Bilder.", 8000)

    def save_preset_as(self, suggested: str = "") -> str | None:
        if not self.doc.current:
            return None
        name, ok = QInputDialog.getText(self.win, "Preset speichern", "Name des Presets:", text=suggested)
        name = name.strip()
        if not ok or not name:
            return None
        overwrite = False
        if presets.exists(name):
            r = QMessageBox.question(self.win, "Preset überschreiben", f"Ein Preset „{name}“ existiert bereits. Überschreiben?",
                                     QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if r != QMessageBox.Yes:
                return None
            overwrite = True
        presets.save(name, self.cur(), overwrite=overwrite)
        self.status(f"Preset „{name}“ {'überschrieben' if overwrite else 'gespeichert'}", 6000)
        return name

    def overwrite_preset(self, name: str | None) -> bool:
        if not self.doc.current or not name:
            QMessageBox.information(self.win, "Preset", "Wähle zuerst ein Preset aus der Liste.")
            return False
        r = QMessageBox.question(self.win, "Preset überschreiben", f"„{name}“ mit den aktuellen Einstellungen überschreiben?",
                                 QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if r == QMessageBox.Yes:
            presets.save(name, self.cur(), overwrite=True)
            self.status(f"Preset „{name}“ überschrieben", 6000)
            return True
        return False

    def delete_preset(self, name: str | None) -> bool:
        if not name:
            QMessageBox.information(self.win, "Preset", "Wähle zuerst ein Preset aus der Liste.")
            return False
        r = QMessageBox.question(self.win, "Preset löschen", f"Preset „{name}“ endgültig löschen?",
                                 QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if r == QMessageBox.Yes:
            presets.delete(name)
            self.status(f"Preset „{name}“ gelöscht", 6000)
            return True
        return False

    # ------------------------------------------------------------ Einstellungen uebertragen / Dateien
    def copy_settings(self) -> None:
        if self.doc.copy_current():
            self.status("Einstellungen kopiert (Strg/Cmd+Shift+V = einfügen)", 5000)

    def paste_settings(self) -> None:
        if self.doc.paste(self.keep_wb()):
            self.refresh_controls(self.cur())
            self.changed()
            self.status("Einstellungen eingefügt", 4000)

    def sync_selected(self) -> None:
        if not self.doc.current:
            return
        paths = [it.data(Qt.UserRole) for it in self.win.strip.selectedItems()]
        n = self.doc.send(paths, self.keep_wb())
        self.status(f"Einstellungen auf {n} ausgewählte Bilder übertragen "
                    "(mehrere Bilder: Strg/Cmd- oder Shift-Klick im Filmstreifen)", 7000)

    def apply_to_all(self) -> None:
        if not self.doc.current:
            return
        n = self.doc.send(list(self.doc.settings), self.keep_wb())
        self.status(f"Einstellungen auf {n} weitere Bilder übertragen", 6000)

    def reset_current(self) -> None:
        if self.doc.current:
            self.doc.reset_current()
            self.refresh_controls(self.cur())
            self.changed()

    def save_settings_file(self) -> None:
        if not self.doc.current:
            return
        f, _ = QFileDialog.getSaveFileName(self.win, "Einstellungen speichern", "fujisim-settings.json", "JSON (*.json)")
        if f:
            Path(f).write_text(self.cur().to_json())
            self.status(f"Einstellungen gespeichert: {f}", 6000)

    def load_settings_file(self) -> None:
        if not self.doc.current:
            return
        f, _ = QFileDialog.getOpenFileName(self.win, "Einstellungen laden", "", "JSON (*.json)")
        if not f:
            return
        try:
            d = json.loads(Path(f).read_text())
            new = EditSettings.from_dict(d.get("settings", d))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self.win, "Einstellungen", f"Datei konnte nicht gelesen werden: {exc}")
            return
        self.checkpoint()
        self.doc.settings[self.doc.current] = new
        self.refresh_controls(new)
        self.changed()
        self.status(f"Einstellungen geladen: {Path(f).name}", 6000)

    # ------------------------------------------------------------ Ansicht
    def toggle_split(self) -> None:
        self.split = not self.split
        self.view.split = self.split
        self.view.update()
        self.win.request_render(False)
        self.status("Vorher/Nachher-Teilung: links nachher, rechts vorher" if self.split else "Teilung aus", 4000)

    def toggle_clip(self) -> None:
        self.clip_overlay = not self.clip_overlay
        self.win.request_render(False)
        self.status("Clipping-Warnung: rot = Lichter abgeschnitten, blau = Tiefen" if self.clip_overlay
                    else "Clipping-Warnung aus", 4000)

    def view_settings(self, s: EditSettings) -> EditSettings:
        """Im Zuschneiden-Modus wird die ganze (gedrehte) Arbeitsfläche gezeigt, der Rahmen liegt als Overlay darüber."""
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

    def sync_view(self, reset: bool) -> None:
        """Bildgröße der Ansicht, Zuschnitt-Overlay und Seitenverhältnis abgleichen."""
        if self.session is None or not self.doc.current:
            return
        s = self.cur()
        ow, oh = geometry.out_size(self.view_settings(s), self.session.W, self.session.H)
        self.view.set_size(ow, oh, reset=reset)
        self.view.crop_mode = self.crop_mode
        self.view.crop_rect = (s.crop_x, s.crop_y, s.crop_w, s.crop_h)
        self.view.crop_ratio = self._ratio(s)
        W, H = self.session.W, self.session.H
        self.view.crop_ok = lambda r, s=s: geometry.inside_fraction(s, W, H, rect=r) >= 0.9999
        self.view.update()

    def on_tab_changed(self, i: int) -> None:
        on = i in LOCAL_TABS
        self.view.local_visible = on
        if not on and self.view.tool:
            self.view.tool, self.view._tdrag = None, None
            self.view.unsetCursor()
        self.view.update()

    # ------------------------------------------------------------ Weißabgleich
    def toggle_pick(self, on: bool) -> None:
        if on and not self.doc.current:
            self.panel.pick_btn.setChecked(False)
            return
        if on and self.crop_mode:
            self.toggle_crop(False)
        self.view.pick_mode = bool(on)
        self.view.setCursor(Qt.CrossCursor if on else Qt.ArrowCursor)
        if on:
            self.view.setFocus()
            self.status("Pipette: auf eine neutrale Stelle klicken (Esc = abbrechen)", 8000)

    def toggle_pick_shortcut(self) -> None:
        if self.panel.pick_btn is None:
            self.panel.ensure(1)
        self.panel.pick_btn.setChecked(not self.panel.pick_btn.isChecked())

    def _apply_neutral(self, p, label) -> None:
        s = self.cur()
        p = np.asarray(p, np.float64)
        if p.min() <= 1e-4 or p.max() > 0.98:
            self.status(f"{label}: Stelle zu dunkel oder überbelichtet", 6000)
            return
        self.checkpoint()
        g = pipeline.gains_for_neutral(p, luts.available(s.sim))
        s.wb_mode, s.wb_gain_r, s.wb_gain_b = "Custom", float(g[0]), float(g[2])
        s.wb_shift_r = s.wb_shift_b = 0.0
        self.refresh_controls(s)
        self.changed()
        pn = p / p.max()
        self.status(f"{label}: gemessen R {pn[0]:.2f} G {pn[1]:.2f} B {pn[2]:.2f} → Gain R×{g[0]:.2f}, B×{g[2]:.2f}", 8000)

    def on_picked(self, x, y) -> None:
        self.panel.pick_btn.setChecked(False)
        if x < 0 or not self.doc.current or self.session is None:
            return
        r = PICK_R[max(0, self.panel.pick_size.currentIndex())]
        self._apply_neutral(self.session.sample_linear(self.cur(), x, y, r), "Pipette")

    def auto_white_balance(self) -> None:
        if not self.doc.current or self.session is None:
            return
        p = self.session.auto_white()
        if p is None:
            self.status("Auto-Weißabgleich: nicht genug verwertbare Pixel", 6000)
            return
        self._apply_neutral(p, "Auto-WB")

    # ------------------------------------------------------------ Geometrie
    def toggle_crop(self, on: bool) -> None:
        if not self.doc.current:
            return
        self.crop_mode = bool(on)
        self.sync_crop_button()
        if self.session is not None and not self.crop_mode:
            geometry.fit_crop(self.cur(), self.session.W, self.session.H)
            self.doc.touch()
        self.sync_view(True)
        self.win.request_render(False)
        self.view.setFocus()
        self.status("Zuschneiden: Rahmen ziehen, Enter oder Doppelklick = fertig" if self.crop_mode else "Zuschnitt übernommen", 6000)

    def sync_crop_button(self) -> None:
        b = self.panel.crop_btn
        if b is not None and b.isChecked() != self.crop_mode:
            b.blockSignals(True)
            b.setChecked(self.crop_mode)
            b.blockSignals(False)

    def toggle_crop_shortcut(self) -> None:
        if not self.doc.current:
            return
        if self.panel.crop_btn is None:
            self.panel.ensure(3)
        self.panel.crop_btn.setChecked(not self.panel.crop_btn.isChecked())

    def on_view_crop(self, rect) -> None:
        if self.doc.current:
            self.checkpoint("crop")
            s = self.cur()
            s.crop_x, s.crop_y, s.crop_w, s.crop_h = rect
            self.doc.touch()
            if self.session is not None:
                ow, oh = geometry.out_size(s, self.session.W, self.session.H)
                self.status(f"Zuschnitt {ow} × {oh} px")

    def on_aspect(self, name) -> None:
        if self.loading_ui or not self.doc.current or self.session is None:
            return
        self.checkpoint()
        s = self.cur()
        s.crop_aspect = name
        ratio = self._ratio(s)
        if name == "Original":
            s.crop_x = s.crop_y = 0.0
            s.crop_w = s.crop_h = 1.0
            geometry.fit_crop(s, self.session.W, self.session.H)
        elif ratio > 0:
            geometry.aspect_crop(s, self.session.W, self.session.H, ratio)
        self.sync_view(not self.crop_mode)
        self.changed()

    def swap_aspect(self) -> None:
        name = self.panel.aspect_box.currentText()
        if name in docops.INVERSE_ASPECT:
            self.panel.aspect_box.setCurrentText(docops.INVERSE_ASPECT[name])       # löst on_aspect aus

    def _geo(self, fn, refresh: bool = False) -> None:
        if not self.doc.current:
            return
        self.checkpoint()
        fn(self.cur())
        if refresh:
            self.refresh_controls(self.cur())
        self.sync_view(True)
        self.changed()

    def rotate90(self, d: int) -> None:
        self._geo(lambda s: docops.rotate90(s, d))

    def flip(self, axis: str) -> None:
        self._geo(lambda s: docops.flip(s, axis), refresh=True)

    def reset_geometry(self) -> None:
        self._geo(docops.reset_geometry, refresh=True)

    # ------------------------------------------------------------ Masken & Retusche
    def on_brush_size(self, v: int) -> None:
        self.panel.sync_brush(v)
        self.view.tool_r = v / 1000.0

    def _brush_value(self) -> int:
        return self.panel.brush_sizes[0].value() if self.panel.brush_sizes else 30

    def _begin_tool(self, tool: str, hint: str) -> None:
        if not self.doc.current or self.session is None:
            return
        if self.crop_mode:
            self.toggle_crop(False)
        if self.panel.pick_btn is not None:
            self.panel.pick_btn.setChecked(False)
        self.view.tool = tool
        self.view.tool_r = self._brush_value() / 1000.0
        self.view.setCursor(Qt.CrossCursor)
        self.view.setFocus()
        self.status(hint, 10000)

    def start_mask_tool(self, kind: str) -> None:
        self._begin_tool(kind, TOOL_HINTS[kind] + " (Esc = abbrechen)")

    def start_spot_tool(self) -> None:
        if not self.doc.current:
            return
        self.panel.ensure(5)
        self._begin_tool("spot", "Stempel: auf die Störung klicken (ziehen = Größe), danach die Quelle anklicken")

    def _sel(self):
        s = self.cur()
        return s.masks[self.sel_mask] if s and 0 <= self.sel_mask < len(s.masks) else None

    def refresh_masks(self) -> None:
        self.loading_ui = True
        try:
            self.sel_mask = self.panel.refresh_masks(self.cur(), self.sel_mask)
        finally:
            self.loading_ui = False
        self.sync_overlay()

    def on_tool_done(self, kind, data) -> None:
        if not self.doc.current:
            return
        s = self.cur()
        if kind == "cancel":
            self.pending_spot = None
            self.status("Werkzeug beendet", 3000)
            return
        if kind == "spot":
            self.pending_spot = data
            self.view.tool = "spot_src"
            self.view.setCursor(Qt.CrossCursor)
            self.status("Jetzt die Quelle (saubere Stelle) anklicken", 10000)
            return
        self.checkpoint()
        if kind == "spot_src" and self.pending_spot:
            x, y, r = self.pending_spot
            self.pending_spot = None
            s.spots.append({"x": x, "y": y, "r": r, "sx": data[0], "sy": data[1],
                            "mode": "clone" if (self.panel.spot_mode and self.panel.spot_mode.currentIndex() == 1) else "heal"})
        elif kind == "linear":
            s.masks.append({"kind": "linear", "x0": data[0], "y0": data[1], "x1": data[2], "y1": data[3],
                            "ev": MASK_DEFAULT_EV["linear"]})
            self.sel_mask = len(s.masks) - 1
        elif kind == "radial":
            s.masks.append({"kind": "radial", "cx": data[0], "cy": data[1], "rx": data[2], "ry": data[2],
                            "feather": 0.5, "ev": MASK_DEFAULT_EV["radial"]})
            self.sel_mask = len(s.masks) - 1
        elif kind == "ellipse":
            s.masks.append({"kind": "ellipse", "cx": data[0], "cy": data[1], "rx": data[2], "ry": data[3],
                            "feather": 0.5, "ev": MASK_DEFAULT_EV["ellipse"]})
            self.sel_mask = len(s.masks) - 1
        elif kind == "brush":
            m = self._sel()
            if m is None or m.get("kind") != "brush":
                m = {"kind": "brush", "strokes": [], "radius": self._brush_value() / 1000.0, "feather": 0.5,
                     "ev": MASK_DEFAULT_EV["brush"]}
                s.masks.append(m)
                self.sel_mask = len(s.masks) - 1
            m["strokes"].append([list(p) for p in data])
        self.refresh_masks()
        self.changed()

    def on_mask_selected(self, row: int) -> None:
        self.sel_mask = row
        self.view.sel_mask = row
        self.refresh_masks()

    def on_mask_moved(self, i, new) -> None:
        """Griff an der Maske gezogen (new=None: Ziehen beendet)."""
        s = self.cur()
        if new is None:
            self.win.request_render(False)
            return
        if not s or not 0 <= i < len(s.masks):
            return
        self.checkpoint("maskmove")
        s.masks[i].update(new)
        self.view.update()
        self.changed(True)

    def on_mask_slider(self, key, v) -> None:
        m = self._sel()
        if m is None or self.loading_ui:
            return
        self.checkpoint("mask" + key)
        m[key] = v
        self.view.update()
        self.changed(True)

    def duplicate_mask(self) -> None:
        s = self.cur()
        m = self._sel()
        if not s or m is None:
            return
        self.checkpoint()
        s.masks.append(docops.duplicate_mask(m))
        self.sel_mask = len(s.masks) - 1
        self.refresh_masks()
        self.changed()
        self.status(f"Maske {self.sel_mask + 1} dupliziert", 3000)

    def delete_mask(self) -> None:
        s = self.cur()
        if not s or self._sel() is None:
            return
        self.checkpoint()
        del s.masks[self.sel_mask]
        self.sel_mask = min(self.sel_mask, len(s.masks) - 1)
        self.refresh_masks()
        self.changed()

    def delete_last_spot(self) -> None:
        s = self.cur()
        if not s or not s.spots:
            return
        self.checkpoint()
        s.spots.pop()
        self.refresh_masks()
        self.changed()

    # ------------------------------------------------------------ Combo-Durchschalten (↑/↓)
    def cycle_combo(self, d: int) -> None:
        cb = self.last_combo
        fw = QApplication.focusWidget()
        if fw is self.win.strip:
            return                       # Filmstreifen behält die Pfeiltasten
        if cb is None or not isinstance(cb, QComboBox) or not cb.isEnabled():
            return
        i = min(max(cb.currentIndex() + d, 0), cb.count() - 1)
        if i == cb.currentIndex():
            return
        cb.setCurrentIndex(i)
        cb.activated.emit(i)             # Preset-Auswahl u. ä. reagieren nur darauf
        self.status(f"{cb.currentText()}", 2500)

