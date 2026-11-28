"""Rechte Seitenleiste: Reiter Look / Entwickeln / Effekte / Geometrie / Lokal / Retusche.

Die Seiten werden erst beim ersten Anzeigen gebaut (Startzeit). Alle Regler sind in `sliders` / `combos` registriert;
`refresh(s)` schreibt Einstellungen in die Regler, `Editor` (editor.py) reagiert auf die Aenderungen.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QGridLayout, QHBoxLayout, QLabel, QListWidget,
                               QPushButton, QScrollArea, QStackedWidget, QTabBar, QVBoxLayout, QWidget)

from ..core import luts
from ..core.looks import FILMS
from ..core.settings import (DR_CHOICES, EFFECT_CHOICES, GRAIN_SIZES, MONO_FILTERS_LIST, WB_MODES, EditSettings)
from ..core.stages import geometry, local
from .widgets.color_wheel import ColorWheel
from .widgets.curve_editor import CurveEditor
from .widgets.section import Section
from .widgets.sliders import ResetSlider, ValueEdit

# key -> (Label, min, max, scale (gespeicherter Wert = Regler-int/scale), Dezimalstellen der Anzeige)
SLIDERS = {
    "highlight_tone": ("Highlight Tone", -4, 8, 2, 1), "shadow_tone": ("Shadow Tone", -4, 8, 2, 1),
    "color": ("Color", -4, 4, 1, 0), "clarity": ("Clarity", -5, 5, 1, 0), "sharpness": ("Sharpness", -4, 4, 1, 0),
    "noise_reduction": ("Noise Reduction", -4, 4, 1, 0), "intensity": ("Look-Intensität", 0, 100, 100, 2),
    "mono_wc": ("Mono Color WC", -18, 18, 1, 0), "mono_mg": ("Mono Color MG", -18, 18, 1, 0),
    "lut_strength": ("LUT-Stärke", 0, 100, 100, 2),
    "exposure": ("Belichtung (EV)", -300, 300, 100, 2), "wb_kelvin": ("Kelvin", 25, 100, 0.01, 0),
    "wb_shift_r": ("WB Shift Red", -9, 9, 1, 0), "wb_shift_b": ("WB Shift Blue", -9, 9, 1, 0),
    "contrast": ("Kontrast", -100, 100, 1, 0), "highlights": ("Lichter", -100, 100, 1, 0),
    "shadows": ("Schatten", -100, 100, 1, 0), "whites": ("Weiß", -100, 100, 1, 0), "blacks": ("Schwarz", -100, 100, 1, 0),
    "saturation": ("Sättigung", -100, 100, 1, 0), "vibrance": ("Dynamik (Vibrance)", -100, 100, 1, 0),
    "cg_blend": ("Überblendung", 0, 100, 1, 0), "cg_balance": ("Balance (Schatten ↔ Lichter)", -100, 100, 1, 0),
    "cnr": ("Farbrauschen: Stärke", 0, 100, 100, 2), "cnr_edge": ("Farbrauschen: Kantenschutz", 0, 100, 100, 2),
    "lnr": ("Helligkeitsrauschen", 0, 100, 100, 2),
    # Halation/Bloom: Regler 0..100 deckt den gespeicherten Wert 0..0.05 ab (alt 1 % = neu 20), d. h. feine Abstufung im
    # kleinen Bereich; gespeichert wird weiterhin der unveraenderte Wert -> Presets/Bearbeitungen sehen gleich aus.
    "halation": ("Halation", 0, 100, 2000, 0), "bloom": ("Bloom", 0, 100, 2000, 0),
    "vignette": ("Vignette", 0, 100, 100, 2),
    "oldlens_blur": ("Randunschärfe", 0, 100, 100, 2), "oldlens_swirl": ("Swirl", 0, 100, 100, 2),
    "oldlens_vig": ("Vignette (leicht)", 0, 100, 100, 2),
    "lens_vig": ("Vignettierung korrigieren", -100, 100, 1, 0), "lens_dist": ("Verzeichnung", -100, 100, 1, 0),
    "lens_ca": ("Farbsäume (CA)", -100, 100, 1, 0), "angle": ("Gerade ausrichten (°)", -450, 450, 10, 1),
}

# key, Label, Auswahl
COMBO_SPECS = {
    "dynamic_range": ("Dynamic Range", DR_CHOICES),
    "grain_effect": ("Grain Effect", EFFECT_CHOICES),
    "grain_size": ("Grain Size", GRAIN_SIZES),
    "color_chrome": ("Color Chrome Effect", EFFECT_CHOICES),
    "color_chrome_blue": ("Color Chrome FX Blue", EFFECT_CHOICES),
    "wb_mode": ("White Balance", WB_MODES),
    "mono_filter": ("Acros-Filter", MONO_FILTERS_LIST),
}

MASK_SLIDERS = (("ev", "Belichtung (EV)", -300, 300, 100), ("temp", "Temperatur", -100, 100, 1),
                ("tint", "Tint", -100, 100, 1), ("sat", "Sättigung", -100, 100, 1),
                ("feather", "Weiche Kante", 0, 100, 100), ("amount", "Stärke", 0, 100, 100))
MASK_DEFAULTS = {"feather": 0.5, "amount": 1.0}
TABS = (("Look", "Film-Simulation und Kameraeinstellungen"),
        ("Entwickeln", "Licht, Weißabgleich, Tonkurve, Farbe, Detail"),
        ("Effekte", "Korn, Halation, Bloom, Vignette"),
        ("Geometrie", "Objektivkorrektur, Zuschneiden, Drehen"),
        ("Lokal", "Lokale Korrekturen (Masken)"),
        ("Retusche", "Stempel: Heilen / Klonen"))
LOCAL_TABS = (4, 5)
DISPLAY = {"halation": 2000.0, "bloom": 2000.0}   # Anzeige = gespeicherter Wert x Faktor (Standard 1)


class EditPanel(QWidget):
    def __init__(self, ed):
        super().__init__()
        self.setObjectName("panel")
        self.ed = ed
        self.sliders: dict[str, tuple] = {}          # key -> (QSlider, QLabel, scale, dec)
        self.combos: dict[str, QComboBox] = {}
        self.controls: list = []                     # alles, was mit/ohne Bild (de)aktiviert wird
        self.wheels: dict[str, ColorWheel] = {}
        self.hsl_sliders: list = []
        self.mask_sliders: dict[str, tuple] = {}
        self.curve_ed = self.hsl_band = self.mask_list = self.mask_invert = self.mask_on = None
        self.spot_label = self.spot_mode = self.lut_label = self.aspect_box = None
        self.sim_box = self.note = self.auto_chk = self.hot_chk = None
        self.pick_btn = self.crop_btn = self.pick_size = None
        self.brush_sizes: list = []
        self.enabled = False
        self._built: set[int] = set()
        self._pages: list[QVBoxLayout] = []
        self._builders = [self._look, self._develop, self._fx, self._geometry, self._local, self._retouch]

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.tabs = QTabBar()
        self.tabs.setExpanding(True)
        self.tabs.setDrawBase(False)
        self.tabs.setUsesScrollButtons(False)
        self.stack = QStackedWidget()
        for name, tip in TABS:
            self.tabs.setTabToolTip(self.tabs.addTab(name), tip)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            page = QWidget()
            pl = QVBoxLayout(page)
            pl.setContentsMargins(12, 4, 12, 12)
            pl.setSpacing(0)
            scroll.setWidget(page)
            self._pages.append(pl)
            self.stack.addWidget(scroll)
        self.tabs.currentChanged.connect(self._on_tab)
        lay.addWidget(self.tabs)
        lay.addWidget(self.stack, 1)
        self.ensure(0)

    # ------------------------------------------------------------ Aufbau auf Abruf
    def ensure(self, i: int) -> None:
        if i in self._built:
            return
        self._built.add(i)
        self._builders[i](self._pages[i])
        self._pages[i].addStretch(1)
        for w in self.controls:
            w.setEnabled(self.enabled)
        self.ed.refresh_panel()

    def _on_tab(self, i: int) -> None:
        self.ensure(i)
        self.stack.setCurrentIndex(i)
        self.ed.on_tab_changed(i)

    def set_tab(self, i: int) -> None:
        self.tabs.setCurrentIndex(i)

    def set_enabled(self, on: bool) -> None:
        self.enabled = on
        for w in self.controls:
            w.setEnabled(on)
        for sl, val, *_ in self.sliders.values():
            sl.setEnabled(on)
            val.setEnabled(on)

    # ------------------------------------------------------------ Bausteine
    def _section(self, page: QVBoxLayout, title: str, open_: bool = True) -> QFormLayout:
        sec = Section(title, open_)
        page.addWidget(sec)
        return sec.form

    def _reg(self, w):
        self.controls.append(w)
        return w

    def slider(self, form, key):
        label, lo, hi, scale, dec = SLIDERS[key]
        dflt = round(getattr(EditSettings(), key) * scale)
        sl = ResetSlider(dflt)
        sl.setRange(lo, hi)
        sl.setValue(dflt)
        val = ValueEdit()
        sl.valueChanged.connect(lambda v, k=key: self.on_slider(k, v))
        val.committed.connect(lambda txt, k=key: self.on_value_typed(k, txt))
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(sl, 1)
        row.addWidget(val)
        form.addRow(self.label(label), row)
        self.sliders[key] = (sl, val, scale, dec)
        sl.setEnabled(self.enabled)
        val.setEnabled(self.enabled)
        return sl

    def on_slider(self, key, raw):
        _sl, val, scale, dec = self.sliders[key]
        v = raw / scale
        val.setText(self.fmt(key, v))
        self.ed.set_value(key, v)

    def fmt(self, key, stored: float) -> str:
        """Anzeige neben dem Regler (auf den Reglerbereich begrenzt)."""
        sl, _val, scale, dec = self.sliders[key]
        v = min(max(stored, sl.minimum() / scale), sl.maximum() / scale)
        return f"{v * DISPLAY.get(key, 1):.{dec}f}"

    def on_value_typed(self, key, text: str):
        """Zahl eingetippt: an den Reglerbereich anpassen und uebernehmen (Anzeige immer neu formatieren)."""
        sl, val, scale, dec = self.sliders[key]
        try:
            typed = float(text.strip().replace(",", ".").rstrip("%").strip())
        except ValueError:
            val.setText(self.fmt(key, sl.value() / scale))
            return
        raw = min(max(round(typed / DISPLAY.get(key, 1) * scale), sl.minimum()), sl.maximum())
        if raw == sl.value():
            val.setText(self.fmt(key, raw / scale))
        else:
            sl.setValue(raw)               # loest on_slider aus -> Anzeige + Einstellung

    def combo(self, form, key):
        label, choices = COMBO_SPECS[key]
        cb = QComboBox()
        cb.addItems(choices)
        cb.currentTextChanged.connect(lambda v, k=key: self.ed.set_value(k, v))
        cb.activated.connect(lambda _i, c=cb: self.ed.remember_combo(c))
        cb.installEventFilter(self.ed.window)
        form.addRow(self.label(label), cb)
        self.combos[key] = self._reg(cb)
        return cb

    def check(self, form, text, key):
        c = QCheckBox(text)
        c.toggled.connect(lambda v, k=key: self.ed.set_value(k, v))
        form.addRow(c)
        self._reg(c)
        return c

    def button(self, text, fn, tip=""):
        b = QPushButton(text)
        if tip:
            b.setToolTip(tip)
        b.clicked.connect(lambda _c=False: fn())
        self._reg(b)
        return b

    @staticmethod
    def label(text):
        """Einheitlich breite Beschriftung, damit alle Regler in jedem Abschnitt bündig beginnen."""
        lab = QLabel(text)
        lab.setFixedWidth(132)
        lab.setWordWrap(True)
        return lab

    @staticmethod
    def hint(form, text):
        lab = QLabel(text)
        lab.setObjectName("dim")
        lab.setWordWrap(True)
        form.addRow(lab)
        return lab

    # ------------------------------------------------------------ Seiten
    def _look(self, page):
        f = self._section(page, "Film-Simulation")
        self.sim_box = self._reg(QComboBox())
        self.sim_box.addItems(list(FILMS))
        self.sim_box.currentTextChanged.connect(self.ed.on_sim)
        self.sim_box.activated.connect(lambda _i, c=self.sim_box: self.ed.remember_combo(c))
        self.sim_box.installEventFilter(self.ed.window)
        self.note = QLabel("")
        self.note.setObjectName("note")
        self.note.setWordWrap(True)
        f.addRow(self.label("Simulation"), self.sim_box)
        f.addRow(self.note)
        self.slider(f, "intensity")
        f = self._section(page, "Kameraeinstellungen")
        for k in ("dynamic_range", "color_chrome", "color_chrome_blue"):
            self.combo(f, k)
        for k in ("highlight_tone", "shadow_tone", "color", "clarity", "sharpness", "noise_reduction"):
            self.slider(f, k)
        f = self._section(page, "Monochrom (Acros)")
        self.combo(f, "mono_filter")
        for k in ("mono_wc", "mono_mg"):
            self.slider(f, k)
        f = self._section(page, "Eigene LUT (.cube)")
        row = QHBoxLayout()
        self.lut_label = QLabel("keine")
        self.lut_label.setObjectName("dim")
        row.addWidget(self.lut_label, 1)
        row.addWidget(self.button("Laden…", self.ed.load_lut))
        row.addWidget(self.button("Entfernen", self.ed.clear_lut))
        f.addRow(row)
        self.slider(f, "lut_strength")

    def _develop(self, page):
        f = self._section(page, "Licht")
        self.auto_chk = self._reg(QCheckBox("Kamera-Belichtung (fest, wie die Kamera)"))
        self.auto_chk.toggled.connect(lambda v: self.ed.set_value("auto_exposure", v))
        f.addRow(self.auto_chk)
        for k in ("exposure", "contrast", "highlights", "shadows", "whites", "blacks"):
            self.slider(f, k)

        f = self._section(page, "Weißabgleich")
        self.combo(f, "wb_mode")
        self.pick_btn = self.button("Pipette (W)", lambda: None, "Auf eine neutrale (graue/weiße) Stelle im Bild klicken")
        self.pick_btn.setCheckable(True)
        self.pick_btn.clicked.disconnect()
        self.pick_btn.toggled.connect(self.ed.toggle_pick)
        auto = self.button("Auto", self.ed.auto_white_balance, "Neutralen Weißabgleich aus dem ganzen Bild schätzen (Grau-Welt)")
        self.pick_size = self._reg(QComboBox())
        self.pick_size.addItems(["Punkt (9×9)", "Fläche (25×25)", "Große Fläche (61×61)"])
        row = QHBoxLayout()
        row.addWidget(self.pick_btn, 1)
        row.addWidget(auto)
        f.addRow(row)
        f.addRow(self.label("Pipetten-Größe"), self.pick_size)
        for k in ("wb_kelvin", "wb_shift_r", "wb_shift_b"):
            self.slider(f, k)

        f = self._section(page, "Tonkurve", open_=False)
        self.curve_ed = CurveEditor(self.ed.hist)
        self.curve_ed.changed.connect(self.ed.on_curve)
        box = self._reg(QComboBox())
        box.addItems(list(CurveEditor.KEYS))
        box.currentTextChanged.connect(self.curve_ed.set_channel)
        row = QHBoxLayout()
        row.addWidget(box, 1)
        row.addWidget(self.button("Zurücksetzen", self.ed.reset_curves))
        f.addRow(row)
        f.addRow(self.curve_ed)
        self.hint(f, "Klick = Punkt setzen · ziehen = verschieben · Rechtsklick/Doppelklick = Punkt löschen")

        f = self._section(page, "Farbe", open_=False)
        for k in ("saturation", "vibrance"):
            self.slider(f, k)

        f = self._section(page, "HSL-Mixer", open_=False)
        self.hsl_band = self._reg(QComboBox())
        self.hsl_band.addItems(local.HSL_BANDS)
        self.hsl_band.currentTextChanged.connect(lambda _t: self.refresh_hsl(self.ed.cur()))
        row = QHBoxLayout()
        row.addWidget(self.hsl_band, 1)
        row.addWidget(self.button("Zurücksetzen", self.ed.reset_hsl))
        f.addRow(row)
        self.hsl_sliders = []
        for n, lab in enumerate(("Farbton", "Sättigung", "Luminanz")):
            sl = ResetSlider(0)
            sl.setRange(-100, 100)
            sl.valueChanged.connect(lambda v, n=n: self.ed.on_hsl(n, v))
            self.hsl_sliders.append(self._reg(sl))
            f.addRow(self.label(lab), sl)

        f = self._section(page, "Color Grading", open_=False)
        grid = QGridLayout()
        for n, (pre, title) in enumerate((("cg_sh", "Schatten"), ("cg_mid", "Mitten"), ("cg_hi", "Lichter"), ("cg_gl", "Global"))):
            cell = QVBoxLayout()
            lab = QLabel(title)
            lab.setObjectName("dim")
            lab.setAlignment(Qt.AlignCenter)
            wheel = ColorWheel()
            wheel.changed.connect(lambda h, sat, pre=pre: self.ed.on_wheel(pre, h, sat))
            self.wheels[pre] = self._reg(wheel)
            sl = ResetSlider(0)
            sl.setRange(-100, 100)
            val = ValueEdit(34)
            key = f"{pre}_l"
            sl.valueChanged.connect(lambda v, k=key: self.on_slider(k, v))
            val.committed.connect(lambda txt, k=key: self.on_value_typed(k, txt))
            self.sliders[key] = (sl, val, 1, 0)
            srow = QHBoxLayout()
            srow.addWidget(QLabel("Lum"))
            srow.addWidget(sl, 1)
            srow.addWidget(val)
            cell.addWidget(lab)
            cell.addWidget(wheel, 0, Qt.AlignHCenter)
            cell.addLayout(srow)
            grid.addLayout(cell, n // 2, n % 2)
        f.addRow(grid)
        for k in ("cg_blend", "cg_balance"):
            self.slider(f, k)

        f = self._section(page, "Detail & Rauschen", open_=False)
        for k in ("cnr", "cnr_edge", "lnr"):
            self.slider(f, k)
        self.hot_chk = self.check(f, "Hot-Pixel entfernen", "hotpix")

    def _fx(self, page):
        f = self._section(page, "Filmkorn")
        for k in ("grain_effect", "grain_size"):
            self.combo(f, k)
        f = self._section(page, "Licht")
        for k in ("halation", "bloom", "vignette"):
            self.slider(f, k)
        f = self._section(page, "Altes Objektiv")
        self.hint(f, "Fehler alter Linsen: Rand und Ecken werden unscharf, optional dreht sich der Hintergrund (Swirl) um die Bildmitte.")
        for k in ("oldlens_blur", "oldlens_swirl", "oldlens_vig"):
            self.slider(f, k)

    def _geometry(self, page):
        f = self._section(page, "Objektivkorrektur (manuell)")
        for k in ("lens_vig", "lens_dist", "lens_ca"):
            self.slider(f, k)
        f = self._section(page, "Zuschneiden & Drehen")
        self.crop_btn = self.button("Zuschneiden (R)", lambda: None)
        self.crop_btn.setCheckable(True)
        self.crop_btn.clicked.disconnect()
        self.crop_btn.toggled.connect(self.ed.toggle_crop)
        self.aspect_box = self._reg(QComboBox())
        self.aspect_box.addItems(list(geometry.ASPECTS))
        self.aspect_box.currentTextChanged.connect(self.ed.on_aspect)
        swap = self.button("⇄", self.ed.swap_aspect, "Hoch-/Querformat tauschen")
        swap.setFixedWidth(34)
        row = QHBoxLayout()
        row.addWidget(self.aspect_box, 1)
        row.addWidget(swap)
        f.addRow(self.crop_btn)
        f.addRow(self.label("Seitenverhältnis"), row)
        grow = QHBoxLayout()
        for text, tip, fn in (("⟲ 90°", "90° gegen den Uhrzeigersinn", lambda: self.ed.rotate90(-1)),
                              ("⟳ 90°", "90° im Uhrzeigersinn", lambda: self.ed.rotate90(1)),
                              ("↔", "Horizontal spiegeln", lambda: self.ed.flip("h")),
                              ("↕", "Vertikal spiegeln", lambda: self.ed.flip("v"))):
            grow.addWidget(self.button(text, fn, tip))
        f.addRow(grow)
        self.slider(f, "angle")
        f.addRow(self.button("Zuschnitt && Drehung zurücksetzen", self.ed.reset_geometry))

    def _brush_slider(self, form):
        sl = ResetSlider(30)
        sl.setRange(5, 200)
        sl.setValue(self.brush_sizes[0].value() if self.brush_sizes else 30)
        sl.valueChanged.connect(self.ed.on_brush_size)
        self.brush_sizes.append(self._reg(sl))
        form.addRow(self.label("Pinsel-/Stempelgröße"), sl)

    def sync_brush(self, v: int) -> None:
        for sl in self.brush_sizes:
            if sl.value() != v:
                sl.blockSignals(True)
                sl.setValue(v)
                sl.blockSignals(False)

    def _local(self, page):
        f = self._section(page, "Lokale Korrekturen")
        row = QHBoxLayout()
        for text, kind in (("+ Verlauf", "linear"), ("+ Radial", "radial"), ("+ Ellipse", "ellipse"), ("+ Pinsel", "brush")):
            row.addWidget(self.button(text, lambda k=kind: self.ed.start_mask_tool(k)))
        f.addRow(row)
        self.mask_list = self._reg(QListWidget())
        self.mask_list.setObjectName("masks")
        self.mask_list.setFixedHeight(76)
        self.mask_list.currentRowChanged.connect(self.ed.on_mask_selected)
        f.addRow(self.mask_list)
        for key, label, lo, hi, scale in MASK_SLIDERS:
            sl = ResetSlider(round(MASK_DEFAULTS.get(key, 0.0) * scale))
            sl.setRange(lo, hi)
            sl.valueChanged.connect(lambda v, k=key, sc=scale: self.ed.on_mask_slider(k, v / sc))
            self.mask_sliders[key] = (sl, scale)
            f.addRow(self.label(label), sl)
        mrow = QHBoxLayout()
        self.mask_invert = self._reg(QCheckBox("Invertieren"))
        self.mask_invert.toggled.connect(lambda v: self.ed.on_mask_slider("invert", v))
        self.mask_on = self._reg(QCheckBox("Aktiv"))
        self.mask_on.setChecked(True)
        self.mask_on.toggled.connect(lambda v: self.ed.on_mask_slider("on", v))
        mrow.addWidget(self.mask_invert)
        mrow.addWidget(self.mask_on)
        mrow.addWidget(self.button("Duplizieren", self.ed.duplicate_mask, "Gewählte Maske kopieren (leicht versetzt)"))
        mrow.addWidget(self.button("Löschen", self.ed.delete_mask))
        f.addRow(mrow)
        self._brush_slider(f)

    def _retouch(self, page):
        f = self._section(page, "Retusche (Stempel)")
        self.spot_mode = self._reg(QComboBox())
        self.spot_mode.addItems(["Heilen", "Klonen"])
        self.spot_label = QLabel("0 Stellen")
        self.spot_label.setObjectName("dim")
        row = QHBoxLayout()
        row.addWidget(self.button("Stempel setzen (S)", self.ed.start_spot_tool), 1)
        row.addWidget(self.button("Letzten löschen", self.ed.delete_last_spot))
        f.addRow(self.label("Modus"), self.spot_mode)
        f.addRow(row)
        f.addRow(self.spot_label)
        self._brush_slider(f)

    # ------------------------------------------------------------ Einstellungen -> Regler
    def refresh(self, s: EditSettings, sel_mask: int = -1) -> int:
        if self.sim_box is not None:
            self.sim_box.setCurrentText(s.sim)
            self.update_note(s.sim)
        for key, cb in self.combos.items():
            cb.setCurrentText(getattr(s, key))
        if self.auto_chk is not None:
            self.auto_chk.setChecked(s.auto_exposure)
        if self.hot_chk is not None:
            self.hot_chk.setChecked(s.hotpix)
        for key, (sl, val, scale, dec) in self.sliders.items():
            sl.setValue(round(getattr(s, key) * scale))
            val.setText(self.fmt(key, getattr(s, key)))
        if self.lut_label is not None:
            self.lut_label.setText(Path(s.lut_path).name if s.lut_path else "keine")
        if self.aspect_box is not None:
            self.aspect_box.setCurrentText(s.crop_aspect)
        for pre, wheel in self.wheels.items():
            wheel.set_value(getattr(s, f"{pre}_h"), getattr(s, f"{pre}_s"))
        if self.curve_ed is not None:
            self.curve_ed.set_curves(s)
        self.refresh_hsl(s)
        return self.refresh_masks(s, sel_mask)

    def refresh_hsl(self, s) -> None:
        if self.hsl_band is None:
            return
        vals = s.hsl.get(self.hsl_band.currentText(), [0, 0, 0]) if s else [0, 0, 0]
        for sl, v in zip(self.hsl_sliders, vals):
            sl.blockSignals(True)
            sl.setValue(int(v))
            sl.blockSignals(False)

    def refresh_masks(self, s, sel_mask: int) -> int:
        """Maskenliste + Regler der gewaehlten Maske; -> gueltiger Index der Auswahl."""
        masks = s.masks if s else []
        sel = min(sel_mask, len(masks) - 1)
        if self.mask_list is not None:
            self.mask_list.blockSignals(True)
            self.mask_list.clear()
            for i, m in enumerate(masks):
                self.mask_list.addItem(f"{i + 1}. {self.ed.MASK_NAMES.get(m.get('kind'), '?')}")
            self.mask_list.setCurrentRow(sel)
            self.mask_list.blockSignals(False)
            m = masks[sel] if 0 <= sel < len(masks) else None
            for key, (sl, scale) in self.mask_sliders.items():
                sl.blockSignals(True)
                sl.setValue(round((m.get(key, MASK_DEFAULTS.get(key, 0.0)) if m else MASK_DEFAULTS.get(key, 0.0)) * scale))
                sl.setEnabled(m is not None)
                sl.blockSignals(False)
            for cb, key, d in ((self.mask_invert, "invert", False), (self.mask_on, "on", True)):
                cb.blockSignals(True)
                cb.setChecked(bool(m.get(key, d)) if m else d)
                cb.setEnabled(m is not None)
                cb.blockSignals(False)
        if self.spot_label is not None:
            self.spot_label.setText(f"{len(s.spots) if s else 0} Stellen")
        return sel

    def update_note(self, name: str) -> None:
        """Herkunft des Looks - prueft nur, ob die LUT-Datei existiert (kein Parsen)."""
        if self.note is None:
            return
        src = ("Offizielle Fuji-LUT" if name in luts.LUT_FILES and luts.available(name)
               else f"abgeleitet aus {luts.DERIVED[name]}-LUT + gelernte Korrektur" if name in luts.DERIVED
               else "Näherung (keine Fuji-LUT vorhanden)")
        self.note.setText(f"{src} – {FILMS[name].note}" if name in FILMS else src)
