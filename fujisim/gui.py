"""PySide6-Editor: Hauptfenster-Grundgeruest (UI-Aufbau, Shortcuts). Verhalten nach
Zustaendigkeit ausgelagert in app/*_mixin.py (Rendern, Bearbeiten, Presets, Export, Bibliothek)
und widgets/*.py (eigene Qt-Widgets: Bildanzeige, Histogramm, Farbrad, Tonkurve, ...)."""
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
from . import raw_io
from . import adjust, flog, icc, naming, geometry, grading, pipeline, presets, recipe
from .engine import ImageSession, export_file, resize_zoom
from .film import FILMS
from .settings import (DR_CHOICES, EFFECT_CHOICES, GEOMETRY_KEYS, LOCAL_KEYS, GRAIN_SIZES, MONO_FILTERS_LIST, PER_IMAGE_KEYS,
                       WB_MODES, EditSettings, app_defaults)

from .widgets.thumb_delegate import THUMB_W, THUMB_H, ThumbDelegate
from .widgets.workers import Worker, Signals
from .widgets.image_view import ImageView
from .widgets.sliders import ResetSlider
from .widgets.histogram import HistogramWidget
from .widgets.color_wheel import ColorWheel
from .widgets.curve_editor import CurveEditor
from .widgets.collapsible_box import CollapsibleBox
from .app.theme import apply_theme
from .app.library_mixin import LibraryMixin
from .app.editing_mixin import EditingMixin
from .app.render_mixin import RenderMixin
from .app.preset_mixin import PresetMixin
from .app.export_mixin import ExportMixin

# key -> (Label, min, max, scale (Wert = int/scale), Dezimalstellen)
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
    "halation": ("Halation", 0, 100, 100, 2), "bloom": ("Bloom", 0, 100, 100, 2), "vignette": ("Vignette", 0, 100, 100, 2),
    "lens_vig": ("Vignettierung korrigieren", -100, 100, 1, 0), "lens_dist": ("Verzeichnung", -100, 100, 1, 0),
    "lens_ca": ("Farbsäume (CA)", -100, 100, 1, 0), "angle": ("Gerade ausrichten (°)", -450, 450, 10, 1),
}

# key, Label, Auswahl
COMBO_SPECS = [
    ("dynamic_range", "Dynamic Range", DR_CHOICES),
    ("grain_effect", "Grain Effect", EFFECT_CHOICES),
    ("grain_size", "Grain Size", GRAIN_SIZES),
    ("color_chrome", "Color Chrome Effect", EFFECT_CHOICES),
    ("color_chrome_blue", "Color Chrome FX Blue", EFFECT_CHOICES),
    ("wb_mode", "White Balance", WB_MODES),
    ("mono_filter", "Acros-Filter", MONO_FILTERS_LIST),
]


class MainWindow(RenderMixin, EditingMixin, ExportMixin, PresetMixin, LibraryMixin, QMainWindow):
    # Mixins listed BEFORE QMainWindow: Qt's QWidget/QObject already define default no-op
    # versions of some overridden methods (dragEnterEvent, dropEvent, ...); if QMainWindow came
    # first in the MRO those defaults would shadow the mixins' real implementations.
    def __init__(self):
        super().__init__()
        self.setWindowTitle("FujiSim – Fujifilm-Looks für Sony RAW")
        self.resize(1500, 920)
        self.setAcceptDrops(True)

        self.sig = Signals()
        self.export_pool = QThreadPool()
        self.export_pool.setMaxThreadCount(1)
        self.worker = Worker()
        self.worker.loaded.connect(self.on_loaded)
        self.worker.full_ready.connect(self.on_full_ready)
        self.worker.rendered.connect(self.on_rendered)
        self.worker.failed.connect(lambda m: self.statusBar().showMessage(f"Fehler: {m}", 10000))
        self.worker.start()
        self.thumb_worker = None

        self.session: ImageSession | None = None     # das EINZIGE gehaltene Bild
        self.load_serial = 0
        self.render_serial = 0
        self.settings: dict[str, EditSettings] = {}
        self.items: dict[str, QListWidgetItem] = {}
        self.current: str | None = None
        self.loading_ui = False
        self.show_before = False
        self.export_tasks: list = []
        self.export_total = self.export_finished = self.export_pending = 0
        self.export_errors: list = []
        self.full_time = 0.12          # geschaetzte Renderzeit bei voller Qualitaet (s)
        self.last_info = ""

        self.load_timer = QTimer(self)
        self.load_timer.setInterval(500)
        self.load_timer.timeout.connect(self._tick_loading)
        self.load_t0 = 0.0
        self.load_cloud = False
        self.idle = QTimer(self)       # nach Interaktion: Endqualitaet rendern
        self.idle.setSingleShot(True)
        self.idle.setInterval(170)
        self.idle.timeout.connect(lambda: self.request_render(False))

        self.sig.export_progress.connect(self.on_export_progress)
        self.sig.export_done.connect(self.on_export_done)

        self.undo_stacks: dict[str, list] = {}
        self.redo_stacks: dict[str, list] = {}
        self._last_ck = (None, 0.0)
        self.last_combo = None
        self.clip_overlay = False
        self.split = False
        self.sel_mask = -1
        self._pending_spot = None
        self.meta: dict[str, dict] = {}              # Bewertung/Markierung je Bild
        self._build_ui()
        self.refresh_presets()
        for key, step in ((Qt.Key_Left, -1), (Qt.Key_Right, 1)):
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.ApplicationShortcut)
            sc.activated.connect(lambda st=step: self.step_image(st))
        self.qs = QSettings("FujiSim", "FujiSim")
        rs = QShortcut(QKeySequence(Qt.Key_R), self)
        rs.setContext(Qt.WindowShortcut)
        rs.activated.connect(lambda: self.crop_btn.setChecked(not self.crop_btn.isChecked()) if self.current else None)
        ws = QShortcut(QKeySequence(Qt.Key_W), self)
        ws.setContext(Qt.WindowShortcut)
        ws.activated.connect(lambda: self.pick_btn.setChecked(not self.pick_btn.isChecked()))
        for seq, fn in ((QKeySequence.Undo, self.undo), (QKeySequence.Redo, self.redo)):
            u = QShortcut(QKeySequence(seq), self)
            u.setContext(Qt.WindowShortcut)
            u.activated.connect(fn)
        ss = QShortcut(QKeySequence(Qt.Key_S), self)
        ss.setContext(Qt.WindowShortcut)
        ss.activated.connect(self.start_spot_tool)
        for i in range(0, 6):
            k = QShortcut(QKeySequence(f"Ctrl+{i}"), self)
            k.setContext(Qt.WindowShortcut)
            k.activated.connect(lambda i=i: self.set_rating(i))
        for key, fn in ((Qt.Key_P, lambda: self.set_flag("pick")), (Qt.Key_X, lambda: self.set_flag("reject")),
                        (Qt.Key_Backslash, self.toggle_split), (Qt.Key_J, self.toggle_clip),
                        (Qt.Key_F1, self.show_help), (Qt.Key_Delete, self.trash_current), (Qt.Key_Backspace, self.trash_current), ("Ctrl+Shift+C", self.copy_settings),
                        ("Ctrl+Shift+V", self.paste_settings)):
            k = QShortcut(QKeySequence(key), self)
            k.setContext(Qt.WindowShortcut)
            k.activated.connect(fn)
        self._setup_combo_cycling()

    def _build_ui(self):
        tb = self.addToolBar("Datei")
        tb.setMovable(False)
        for text, fn in (("Dateien öffnen…", self.open_files), ("Ordner öffnen…", self.open_folder),
                         ("Fuji-LUT-Ordner…", self.choose_lut_dir)):
            act = QAction(text, self)
            act.triggered.connect(fn)
            tb.addAction(act)
        tb.addSeparator()
        for text, fn, tip in (("↶ Rückgängig", self.undo, "Strg/Cmd+Z"), ("↷ Wiederholen", self.redo, "Strg/Cmd+Shift+Z"),
                              ("◐ Hell/Dunkel", self.toggle_theme, "Farbschema wechseln"),
                              ("? Tastenkürzel", self.show_help, "F1")):
            act = QAction(text, self)
            act.setToolTip(tip)
            act.triggered.connect(lambda _c=False, f=fn: f())
            tb.addAction(act)

        self.list = QListWidget()
        self.list.setSelectionMode(QListWidget.ExtendedSelection)
        self.list.setMouseTracking(True)
        self.list.viewport().setMouseTracking(True)
        self.thumb_delegate = ThumbDelegate(self)
        self.list.setItemDelegate(self.thumb_delegate)
        self.list.viewport().installEventFilter(self)
        self.list.setIconSize(QSize(THUMB_W, THUMB_H))
        self.list.setFixedWidth(THUMB_W + 48)
        self.list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.list.setSpacing(4)
        self.list.currentItemChanged.connect(self.on_select)

        self.view = ImageView()
        self.view.viewChanged.connect(lambda: self.request_render(True))
        self.view.cropChanged.connect(self.on_view_crop)
        self.view.cropDone.connect(lambda: self.toggle_crop(False))
        self.view.picked.connect(self.on_picked)
        self.view.toolDone.connect(self.on_tool_done)
        self.view.maskMoved.connect(self.on_mask_moved)
        self.crop_mode = False

        panel = QWidget()
        pl = QVBoxLayout(panel)
        self.hist = HistogramWidget()

        # Presets
        gp = QGroupBox("Presets")
        pv = QVBoxLayout(gp)
        self.preset_box = QComboBox()
        self.preset_box.activated.connect(self.on_preset_chosen)
        pv.addWidget(self.preset_box)
        prow = QHBoxLayout()
        self.preset_btns = []
        for text, fn in (("Speichern als…", self.save_preset_as), ("Überschreiben", self.overwrite_preset),
                         ("Löschen", self.delete_preset)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            prow.addWidget(b)
            self.preset_btns.append(b)
        pv.addLayout(prow)
        pl.addWidget(gp)

        # Reiter: Basis / Emulation / Effekte
        self.tabs = QTabBar()
        self.tabs.setExpanding(True)
        self.tabs.setDrawBase(True)
        self.tabs.setFont(QFont(self.font().family(), 16))
        for sym, tip in (("◐", "Basis – Licht, Farbe, Detail, Objektiv, Lokal"),
                         ("🎞", "Emulation – Fuji-Simulation und Kameraeinstellungen"),
                         ("✦", "Effekte – Korn, Halation, Bloom, Vignette")):
            self.tabs.setTabToolTip(self.tabs.addTab(sym), tip)
        self.stack = QStackedWidget()
        self.pages = {}
        for key in ("base", "emu", "fx"):
            w = QWidget()
            lay = QVBoxLayout(w)
            lay.setContentsMargins(0, 4, 0, 0)
            self.pages[key] = lay
            self.stack.addWidget(w)
        self.tabs.currentChanged.connect(self.stack.setCurrentIndex)
        pl.addWidget(self.tabs)
        pl.addWidget(self.stack)

        self.sliders: dict[str, tuple[QSlider, QLabel, float, int]] = {}
        self._build_panel(pl)

        for key, lay in self.pages.items():
            lay.addStretch(1)
        for cb_ in self.stack.widget(0).findChildren(CollapsibleBox):
            cb_.collapse(True)
        self.tabs.setCurrentIndex(1)

        # Aktionen
        act = QGroupBox("Aktionen")
        al = QVBoxLayout(act)
        self.apply_btn = QPushButton("Apply to all  →  Einstellungen auf alle Bilder")
        self.apply_btn.setStyleSheet("font-weight:bold; padding:8px; background:#2d6cdf; color:white;")
        self.apply_btn.clicked.connect(self.apply_to_all)
        self.keep_chk = QCheckBox("Belichtung && Weißabgleich pro Bild behalten")
        self.before_btn = QPushButton("Vorher (gedrückt halten)")
        self.before_btn.pressed.connect(lambda: self.set_before(True))
        self.before_btn.released.connect(lambda: self.set_before(False))
        reset = QPushButton("Zurücksetzen")
        reset.clicked.connect(self.reset_current)
        rrow = QHBoxLayout()
        rin, rout = QPushButton("Rezept einfügen…"), QPushButton("Rezept kopieren")
        rin.clicked.connect(self.paste_recipe)
        rout.clicked.connect(self.copy_recipe)
        rrow.addWidget(rin)
        rrow.addWidget(rout)
        srow = QHBoxLayout()
        sf, lf = QPushButton("Einstellungen speichern…"), QPushButton("Einstellungen laden…")
        sf.clicked.connect(self.save_settings_file)
        lf.clicked.connect(self.load_settings_file)
        srow.addWidget(sf)
        srow.addWidget(lf)
        ex1, exa = QPushButton("Aktuelles exportieren…"), QPushButton("Alle exportieren…")
        ex1.clicked.connect(lambda: self.export(False))
        exa.clicked.connect(lambda: self.export(True))
        row2 = QHBoxLayout()
        row2.addWidget(ex1)
        row2.addWidget(exa)
        crow2 = QHBoxLayout()
        for text, fn in (("Kopieren", self.copy_settings), ("Einfügen", self.paste_settings),
                         ("Auf Auswahl", self.sync_selected)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            crow2.addWidget(b)
        for w in (self.apply_btn, self.keep_chk):
            al.addWidget(w)
        al.addLayout(crow2)
        for w in (self.before_btn, reset):
            al.addWidget(w)
        al.addLayout(rrow)
        al.addLayout(srow)
        al.addLayout(row2)
        pl.addWidget(act)
        pl.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(panel)
        right = QWidget()
        right.setFixedWidth(400)
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(2)
        rl.addWidget(self.hist)
        rl.addWidget(scroll, 1)

        split = QSplitter()
        self.filter_box = QComboBox()
        self.filter_box.addItems(["Alle", "★ ≥ 1", "★ ≥ 2", "★ ≥ 3", "★ ≥ 4", "★ 5", "⚑ Picks", "✗ Abgelehnt", "Ohne Abgelehnte", "🗑 Papierkorb"])
        self.filter_box.currentIndexChanged.connect(self.apply_filter)
        lp = QWidget()
        lpl = QVBoxLayout(lp)
        lpl.setContentsMargins(0, 0, 0, 0)
        lpl.setSpacing(2)
        lpl.addWidget(self.filter_box)
        lpl.addWidget(self.list, 1)
        lp.setFixedWidth(THUMB_W + 48)
        split.addWidget(lp)
        split.addWidget(self.view)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        self.setCentralWidget(split)
        self.statusBar().showMessage("Bereit")
        self.export_bar = QProgressBar()
        self.export_bar.setFixedWidth(260)
        self.export_bar.setVisible(False)
        self.export_cancel_btn = QPushButton("Export abbrechen")
        self.export_cancel_btn.setVisible(False)
        self.export_cancel_btn.clicked.connect(self.cancel_exports)
        self.statusBar().addPermanentWidget(self.export_bar)
        self.statusBar().addPermanentWidget(self.export_cancel_btn)
        self.refresh_controls(EditSettings())
        self.set_controls_enabled(False)

    def add_slider(self, form, key):
        label, lo, hi, scale, dec = SLIDERS[key]
        dflt = round(getattr(self._defaults, key) * scale)
        sl = ResetSlider(dflt)
        sl.setRange(lo, hi)
        sl.setValue(dflt)
        val = QLabel("")
        val.setFixedWidth(46)
        val.setAlignment(Qt.AlignRight)
        sl.valueChanged.connect(lambda v, k=key: self.on_slider(k, v))
        row = QHBoxLayout()
        row.addWidget(sl, 1)
        row.addWidget(val)
        form.addRow(label, row)
        self.sliders[key] = (sl, val, scale, dec)
        return sl

    def add_combo(self, form, key):
        for k, label, choices in COMBO_SPECS:
            if k == key:
                cb = QComboBox()
                cb.addItems(choices)
                cb.currentTextChanged.connect(lambda v, k=k: self.set_value(k, v))
                form.addRow(label, cb)
                self.combos[key] = cb
                return cb

    @staticmethod
    def heading(form, text):
        lab = QLabel(text)
        lab.setStyleSheet("color:palette(highlight); font-weight:bold; padding-top:6px")
        form.addRow(lab)

    def _build_panel(self, pl):
        self._defaults = EditSettings()
        self.combos = {}

        # ============ 1. Look (Fuji) ============
        box = CollapsibleBox("Look (Fuji)")
        f = QFormLayout(box)
        self.sim_box = QComboBox()
        self.sim_box.addItems(list(FILMS))
        self.sim_box.currentTextChanged.connect(self.on_sim)
        self.note = QLabel("")
        self.note.setStyleSheet("color:palette(mid)")
        self.note.setWordWrap(True)
        f.addRow("Simulation", self.sim_box)
        f.addRow("", self.note)
        self.add_slider(f, "intensity")
        self.heading(f, "Kameraeinstellungen")
        for k in ("dynamic_range", "color_chrome", "color_chrome_blue"):
            self.add_combo(f, k)
        for k in ("highlight_tone", "shadow_tone", "color", "clarity", "sharpness", "noise_reduction"):
            self.add_slider(f, k)
        self.heading(f, "Monochrom (Acros)")
        self.add_combo(f, "mono_filter")
        for k in ("mono_wc", "mono_mg"):
            self.add_slider(f, k)
        self.heading(f, "Eigene LUT (.cube)")
        row = QHBoxLayout()
        self.lut_label = QLabel("keine")
        b1, b2 = QPushButton("Laden…"), QPushButton("Entfernen")
        b1.clicked.connect(self.load_lut)
        b2.clicked.connect(self.clear_lut)
        row.addWidget(self.lut_label, 1)
        row.addWidget(b1)
        row.addWidget(b2)
        f.addRow(row)
        self.add_slider(f, "lut_strength")
        self.pages["emu"].addWidget(box)

        # ============ 2. Licht & Weißabgleich ============
        box = CollapsibleBox("Licht & Weißabgleich")
        f = QFormLayout(box)
        self.heading(f, "Belichtung")
        self.auto_chk = QCheckBox("Kamera-Belichtung (fest, wie die Kamera)")
        self.auto_chk.toggled.connect(lambda v: self.set_value("auto_exposure", v))
        f.addRow(self.auto_chk)
        self.add_slider(f, "exposure")
        for k in ("contrast", "highlights", "shadows", "whites", "blacks"):
            self.add_slider(f, k)
        self.heading(f, "Weißabgleich")
        self.add_combo(f, "wb_mode")
        self.pick_btn = QPushButton("Pipette (W)")
        self.pick_btn.setToolTip("Auf eine neutrale (graue/weiße) Stelle im Bild klicken")
        self.pick_btn.setCheckable(True)
        self.pick_btn.toggled.connect(self.toggle_pick)
        self.auto_wb_btn = QPushButton("Auto")
        self.auto_wb_btn.setToolTip("Neutralen Weißabgleich aus dem ganzen Bild schätzen (Grau-Welt)")
        self.auto_wb_btn.clicked.connect(self.auto_white_balance)
        self.pick_size = QComboBox()
        self.pick_size.addItems(["Punkt (9×9)", "Fläche (25×25)", "Große Fläche (61×61)"])
        prow = QHBoxLayout()
        prow.addWidget(self.pick_btn, 1)
        prow.addWidget(self.auto_wb_btn)
        f.addRow(prow)
        f.addRow("Pipetten-Größe", self.pick_size)
        for k in ("wb_kelvin", "wb_shift_r", "wb_shift_b"):
            self.add_slider(f, k)
        self.heading(f, "Tonkurve")
        self.curve_ed = CurveEditor(self.hist)
        self.curve_ed.changed.connect(self.on_curve)
        crow = QHBoxLayout()
        self.curve_box = QComboBox()
        self.curve_box.addItems(list(CurveEditor.KEYS))
        self.curve_box.currentTextChanged.connect(self.curve_ed.set_channel)
        creset = QPushButton("Kurve zurücksetzen")
        creset.clicked.connect(self.reset_curves)
        crow.addWidget(self.curve_box, 1)
        crow.addWidget(creset)
        f.addRow(crow)
        f.addRow(self.curve_ed)
        hint = QLabel("Klick = Punkt setzen · ziehen = verschieben · Rechtsklick/Doppelklick = Punkt löschen")
        hint.setStyleSheet("color:palette(mid); font-size:10px")
        hint.setWordWrap(True)
        f.addRow(hint)
        self.pages["base"].addWidget(box)

        # ============ 3. Farbe ============
        box = CollapsibleBox("Farbe")
        f = QFormLayout(box)
        for k in ("saturation", "vibrance"):
            self.add_slider(f, k)
        self.heading(f, "HSL-Mixer")
        self.hsl_band = QComboBox()
        self.hsl_band.addItems(adjust.HSL_BANDS)
        self.hsl_band.currentTextChanged.connect(lambda _t: self.refresh_hsl())
        hrst = QPushButton("Zurücksetzen")
        hrst.clicked.connect(self.reset_hsl)
        hr = QHBoxLayout()
        hr.addWidget(self.hsl_band, 1)
        hr.addWidget(hrst)
        f.addRow(hr)
        self.hsl_sliders = []
        for n, lab in enumerate(("Farbton", "Sättigung", "Luminanz")):
            sl = ResetSlider(0)
            sl.setRange(-100, 100)
            sl.valueChanged.connect(lambda v, n=n: self.on_hsl(n, v))
            self.hsl_sliders.append(sl)
            f.addRow(lab, sl)
        self.heading(f, "Color Grading")
        grid = QGridLayout()
        self.wheels = {}
        for n, (pre, title) in enumerate((("cg_sh", "Schatten"), ("cg_mid", "Mitten"), ("cg_hi", "Lichter"), ("cg_gl", "Global"))):
            cell = QVBoxLayout()
            lab = QLabel(title)
            lab.setAlignment(Qt.AlignCenter)
            wheel = ColorWheel()
            wheel.changed.connect(lambda h, sat, pre=pre: self.on_wheel(pre, h, sat))
            self.wheels[pre] = wheel
            sl = ResetSlider(0)
            sl.setRange(-100, 100)
            sl.setValue(0)
            val = QLabel("0")
            val.setFixedWidth(30)
            val.setAlignment(Qt.AlignRight)
            key = f"{pre}_l"
            sl.valueChanged.connect(lambda v, k=key: self.on_slider(k, v))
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
            self.add_slider(f, k)
        self.pages["base"].addWidget(box)

        # ============ 4. Detail & Rauschen ============
        box = CollapsibleBox("Detail & Rauschen")
        f = QFormLayout(box)
        for k in ("cnr", "cnr_edge", "lnr"):
            self.add_slider(f, k)
        self.hot_chk = QCheckBox("Hot-Pixel entfernen")
        self.hot_chk.toggled.connect(lambda v: self.set_value("hotpix", v))
        f.addRow(self.hot_chk)
        self.pages["base"].addWidget(box)

        # ============ 5. Effekte ============
        box = CollapsibleBox("Effekte")
        f = QFormLayout(box)
        self.heading(f, "Filmkorn")
        for k in ("grain_effect", "grain_size"):
            self.add_combo(f, k)
        self.heading(f, "Licht")
        for k in ("halation", "bloom", "vignette"):
            self.add_slider(f, k)
        self.pages["fx"].addWidget(box)

        # ============ 6. Objektiv & Geometrie ============
        box = CollapsibleBox("Objektiv & Geometrie")
        f = QFormLayout(box)
        self.heading(f, "Objektivkorrektur (manuell)")
        for k in ("lens_vig", "lens_dist", "lens_ca"):
            self.add_slider(f, k)
        self.heading(f, "Zuschneiden & Drehen")
        self.crop_btn = QPushButton("Zuschneiden (R)")
        self.crop_btn.setCheckable(True)
        self.crop_btn.toggled.connect(self.toggle_crop)
        self.aspect_box = QComboBox()
        self.aspect_box.addItems(list(geometry.ASPECTS))
        self.aspect_box.currentTextChanged.connect(self.on_aspect)
        swap = QPushButton("⇄")
        swap.setToolTip("Hoch-/Querformat tauschen")
        swap.setFixedWidth(34)
        swap.clicked.connect(self.swap_aspect)
        arow = QHBoxLayout()
        arow.addWidget(self.aspect_box, 1)
        arow.addWidget(swap)
        f.addRow(self.crop_btn)
        f.addRow("Seitenverhältnis", arow)
        grow = QHBoxLayout()
        for text, tip, fn in (("⟲ 90°", "90° gegen den Uhrzeigersinn", lambda: self.rotate90(-1)),
                              ("⟳ 90°", "90° im Uhrzeigersinn", lambda: self.rotate90(1)),
                              ("↔", "Horizontal spiegeln", lambda: self.flip("h")),
                              ("↕", "Vertikal spiegeln", lambda: self.flip("v"))):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            grow.addWidget(b)
        f.addRow(grow)
        self.add_slider(f, "angle")
        rb = QPushButton("Zuschnitt && Drehung zurücksetzen")
        rb.clicked.connect(self.reset_geometry)
        f.addRow(rb)
        self.geo_widgets = [self.crop_btn, self.aspect_box, swap, rb]
        self.pages["base"].addWidget(box)

        # ============ 7. Lokal & Retusche ============
        box = CollapsibleBox("Lokal & Retusche")
        f = QFormLayout(box)
        self.heading(f, "Lokale Korrekturen")
        brow = QHBoxLayout()
        self.mask_btns = []
        for text, kind in (("+ Verlauf", "linear"), ("+ Radial", "radial"), ("+ Ellipse", "ellipse"), ("+ Pinsel", "brush")):
            b = QPushButton(text)
            b.clicked.connect(lambda _c=False, k=kind: self.start_mask_tool(k))
            brow.addWidget(b)
            self.mask_btns.append(b)
        f.addRow(brow)
        self.mask_list = QListWidget()
        self.mask_list.setFixedHeight(70)
        self.mask_list.currentRowChanged.connect(self.on_mask_selected)
        f.addRow(self.mask_list)
        self.mask_sliders = {}
        for key, label, lo, hi, scale in (("ev", "Belichtung (EV)", -300, 300, 100), ("temp", "Temperatur", -100, 100, 1),
                                          ("tint", "Tint", -100, 100, 1), ("sat", "Sättigung", -100, 100, 1),
                                          ("feather", "Weiche Kante", 0, 100, 100), ("amount", "Stärke", 0, 100, 100)):
            sl = ResetSlider(round({"feather": 0.5, "amount": 1.0}.get(key, 0.0) * scale))
            sl.setRange(lo, hi)
            sl.valueChanged.connect(lambda v, k=key, sc=scale: self.on_mask_slider(k, v / sc))
            self.mask_sliders[key] = (sl, scale)
            f.addRow(label, sl)
        mrow = QHBoxLayout()
        self.mask_invert = QCheckBox("Invertieren")
        self.mask_invert.toggled.connect(lambda v: self.on_mask_slider("invert", v))
        self.mask_on = QCheckBox("Aktiv")
        self.mask_on.setChecked(True)
        self.mask_on.toggled.connect(lambda v: self.on_mask_slider("on", v))
        mdel = QPushButton("Löschen")
        mdel.clicked.connect(self.delete_mask)
        for w in (self.mask_invert, self.mask_on, mdel):
            mrow.addWidget(w)
        f.addRow(mrow)
        self.brush_size = ResetSlider(30)
        self.brush_size.setRange(5, 200)
        self.brush_size.setValue(30)
        self.brush_size.valueChanged.connect(lambda v: setattr(self.view, "tool_r", v / 1000.0))
        f.addRow("Pinsel-/Stempelgröße", self.brush_size)
        self.heading(f, "Retusche (Stempel)")
        self.spot_mode = QComboBox()
        self.spot_mode.addItems(["Heilen", "Klonen"])
        self.spot_btn = QPushButton("Stempel setzen (S)")
        self.spot_btn.clicked.connect(self.start_spot_tool)
        spdel = QPushButton("Letzten löschen")
        spdel.clicked.connect(self.delete_last_spot)
        self.spot_label = QLabel("0 Stellen")
        srow2 = QHBoxLayout()
        srow2.addWidget(self.spot_btn, 1)
        srow2.addWidget(spdel)
        f.addRow("Modus", self.spot_mode)
        f.addRow(srow2)
        f.addRow(self.spot_label)
        self.pages["base"].addWidget(box)

        self.local_box = box
        box.toggled.connect(self._local_toggled)
        self.local_widgets = [*self.mask_btns, self.mask_list, self.spot_btn, mdel]
        self.panel_boxes = [b for b in pl.parentWidget().findChildren(CollapsibleBox)] if pl.parentWidget() else []

    def _setup_combo_cycling(self):
        for cb in self.findChildren(QComboBox):
            cb.activated.connect(lambda _i, c=cb: setattr(self, "last_combo", c))
            cb.installEventFilter(self)
        for key, d in ((Qt.Key_Up, -1), (Qt.Key_Down, 1)):
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.WindowShortcut)
            sc.activated.connect(lambda d=d: self.cycle_combo(d))

    def eventFilter(self, obj, ev):
        if obj is self.list.viewport() and self._thumb_event(ev):
            return True
        if isinstance(obj, QComboBox) and ev.type() in (ev.Type.FocusIn, ev.Type.Wheel):
            self.last_combo = obj
        return super().eventFilter(obj, ev)

    def cycle_combo(self, d):
        cb = self.last_combo
        fw = QApplication.focusWidget()
        if isinstance(fw, QListWidget) and fw is self.list:
            return                       # Filmstreifen behält Pfeiltasten
        if cb is None or not cb.isEnabled():
            return
        i = min(max(cb.currentIndex() + d, 0), cb.count() - 1)
        if i == cb.currentIndex():
            return
        cb.setCurrentIndex(i)
        cb.activated.emit(i)             # Preset-Auswahl u. ä. reagieren nur darauf
        self.statusBar().showMessage(f"{cb.currentText()}", 2500)


def _shutdown(self):
    """Alle Hintergrund-Threads beenden, bevor Qt sie zerstoert (sonst Abbruch beim Schliessen)."""
    if getattr(self, "_down", False):
        return
    self._down = True
    for tw in getattr(self, "_thumb_refs", []):
        try:
            tw.requestInterruption()
        except RuntimeError:
            pass
    self.worker.stop()
    for tw in getattr(self, "_thumb_refs", []):
        try:
            if not tw.wait(1500):
                tw.terminate()
                tw.wait(1000)
        except RuntimeError:
            pass
    for t in self.export_tasks:
        t.cancel = True
    self.export_pool.waitForDone(3000)

def _close(self, e):
    self.save_session()
    self.shutdown()
    e.accept()

MainWindow.shutdown = _shutdown

MainWindow.closeEvent = _close

def _setup_debug():
    """Diagnose (FUJISIM_DEBUG=/pfad/log): Thread-Stacktraces + UI-Stall-Messung."""
    import faulthandler
    _log = open(os.environ["FUJISIM_DEBUG"], "w")
    faulthandler.dump_traceback_later(6, repeat=True, file=_log)
    _last = [time.perf_counter()]

    def _beat():                         # UI-Thread-Stalls > 250 ms protokollieren
        now = time.perf_counter()
        if now - _last[0] > 0.25:
            _log.write(f"UI-STALL {1000 * (now - _last[0]):.0f} ms bei t={now:.1f}\n")
            _log.flush()
        _last[0] = now
    _hb = QTimer()
    _hb.timeout.connect(_beat)
    _hb.start(50)
    globals()["_hb"] = _hb


def main():
    # Ohne dies rendert macOS den Framebuffer im (meist weiteren) Monitor-Farbraum (z.B. Display P3)
    # statt ihn von sRGB umzurechnen -> Editor-Vorschau wirkt deutlich satter als der exportierte sRGB-JPEG.
    fmt = QSurfaceFormat()
    fmt.setColorSpace(QSurfaceFormat.ColorSpace.sRGBColorSpace)
    QSurfaceFormat.setDefaultFormat(fmt)
    app = QApplication(sys.argv)
    if os.environ.get("FUJISIM_DEBUG"):
        _setup_debug()
    presets.install_defaults()
    apply_theme(app, str(QSettings("FujiSim", "FujiSim").value("dark", "true")).lower() == "true")
    win = MainWindow()
    app.aboutToQuit.connect(win.shutdown)
    win.show()
    if len(sys.argv) > 1:
        win.add_paths(sys.argv[1:])
    else:
        win.restore_session()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
