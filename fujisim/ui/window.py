"""Hauptfenster: nur Zusammensetzung (Kopfleiste, linke Leiste, Bild, rechte Leiste, Filmstreifen) und Tastenkürzel."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QSettings, Qt
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                               QPlainTextEdit, QPushButton, QScrollArea, QSpinBox, QSplitter, QVBoxLayout, QWidget,
                               QMainWindow)

from ..files import presets
from .document import Document
from .editor import Editor
from .exporting import Exporter
from .library import FILTERS, Library
from .panels import EditPanel
from .renderer import RenderController
from .theme import apply_theme
from ..files.store import Store
from .widgets.filmstrip import FilmStrip
from .widgets.histogram import HistogramWidget
from .widgets.image_view import ImageView
from .widgets.section import Section

HELP = ("<table cellpadding=3>"
        "<tr><td><b>← →</b></td><td>vorheriges / nächstes Bild</td></tr>"
        "<tr><td><b>↑ ↓</b></td><td>zuletzt benutztes Auswahlmenü durchschalten</td></tr>"
        "<tr><td><b>Strg/Cmd+Z, +Shift+Z</b></td><td>Rückgängig / Wiederholen</td></tr>"
        "<tr><td><b>V</b> (halten)</td><td>Bild vor allen Bearbeitungen zeigen (loslassen = zurück)</td></tr>"
        "<tr><td><b>E</b> (halten)</td><td>alle Effekte aus (Korn, Halation, Bloom, Vignette, Altes Objektiv); loslassen = zurück</td></tr>"
        "<tr><td><b>R</b></td><td>Zuschneiden</td></tr>"
        "<tr><td><b>W</b></td><td>Weißabgleich-Pipette</td></tr>"
        "<tr><td><b>S</b></td><td>Stempel (Retusche)</td></tr>"
        "<tr><td><b>\\</b></td><td>Vorher/Nachher-Teilung</td></tr>"
        "<tr><td><b>J</b></td><td>Clipping-Warnung</td></tr>"
        "<tr><td><b>0 / 1</b></td><td>Ansicht einpassen / 100 % (Lupe)</td></tr>"
        "<tr><td><b>Strg/Cmd+0…5</b></td><td>Sterne vergeben / löschen (0)</td></tr>"
        "<tr><td><b>P / X</b></td><td>Pick / Ablehnen</td></tr>"
        "<tr><td><b>Entf</b></td><td>Bild in den Ordner _TRASH verschieben (↩ in der Kachel stellt es wieder her)</td></tr>"
        "<tr><td><b>Strg/Cmd+Shift+C / V</b></td><td>Einstellungen kopieren / einfügen</td></tr>"
        "<tr><td><b>Esc</b></td><td>Werkzeug beenden</td></tr></table>")


class HoldKey(QObject):
    """Tasten, die nur gelten, solange sie gehalten werden: V = Bild vor allen Bearbeitungen, E = ohne Effekte.
    Braucht Press UND Release, daher ein App-weiter Filter (egal, welches Widget den Fokus hat; Auto-Repeat wird
    geschluckt)."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.actions = {Qt.Key_V: win.set_before, Qt.Key_E: win.set_no_effects}
        self.held: set = set()

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t in (QEvent.KeyPress, QEvent.KeyRelease) and ev.key() in self.actions and ev.modifiers() == Qt.NoModifier:
            key = ev.key()
            if ev.isAutoRepeat():
                return key in self.held
            if t == QEvent.KeyPress:
                fw = QApplication.focusWidget()
                if (isinstance(fw, (QLineEdit, QPlainTextEdit, QSpinBox)) or QApplication.activeModalWidget() is not None
                        or not self.win.isActiveWindow() or not self.win.doc.current):
                    return False
                self.held.add(key)
                self.actions[key](True)
                return True
            if key in self.held:
                self.held.discard(key)
                self.actions[key](False)
                return True
            return False
        if t in (QEvent.ApplicationDeactivate, QEvent.WindowDeactivate) and self.held:
            self.release()
        return False

    def release(self):
        for key in list(self.held):
            self.held.discard(key)
            self.actions[key](False)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("FujiSim – Fujifilm-Looks für Sony RAW")
        self.resize(1560, 960)
        self.setAcceptDrops(True)
        self.qs = QSettings("FujiSim", "FujiSim")
        self.doc = Document()
        self.store = Store(self.qs)

        self.view = ImageView()
        self.hist = HistogramWidget()
        self.strip = FilmStrip(self.doc.meta)
        self.library = Library(self.doc, self.store, self.strip)
        self.ed = Editor(self)
        self.render = RenderController(self)
        self.ed.panel = EditPanel(self.ed)
        self.ed.keep_wb = lambda: self.keep_chk.isChecked()
        self.exporter = Exporter(self)

        self._build_ui()
        self._wire()
        self._shortcuts()
        self.refresh_presets()
        self.set_controls_enabled(False)
        self.hold_v = HoldKey(self)
        QApplication.instance().installEventFilter(self.hold_v)
        self.statusBar().showMessage("Bereit")

    # ---- Zugriffe, die die Controller brauchen
    @property
    def session(self):
        return self.render.session

    def request_render(self, interactive: bool) -> None:
        self.render.request(interactive)

    def set_before(self, on: bool) -> None:
        self.render.set_before(on)

    def set_no_effects(self, on: bool) -> None:
        self.render.set_no_effects(on)

    # ---- Aufbau
    def _build_ui(self):
        tb = self.addToolBar("Datei")
        tb.setMovable(False)
        word = QLabel("fujisim")
        word.setObjectName("wordmark")
        tb.addWidget(word)
        for text, fn, tip in (("Öffnen…", self.open_files, "Bilder öffnen"), ("Ordner…", self.open_folder, "Ordner öffnen"),
                              ("LUT-Ordner…", self.ed.choose_lut_dir, "Ordner mit den Fuji-LUTs (.cube)"),
                              (None, None, None),
                              ("↶ Rückgängig", self.ed.undo, "Strg/Cmd+Z"), ("↷ Wiederholen", self.ed.redo, "Strg/Cmd+Shift+Z"),
                              (None, None, None),
                              ("◐ Hell/Dunkel", self.toggle_theme, "Farbschema wechseln"), ("? Kürzel", self.show_help, "F1")):
            if text is None:
                tb.addSeparator()
                continue
            act = QAction(text, self)
            act.setToolTip(tip)
            act.triggered.connect(lambda _c=False, f=fn: f())
            tb.addAction(act)

        self.ed.panel.setFixedWidth(380)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        rl.addWidget(self.hist)
        rl.addWidget(self.ed.panel, 1)
        right.setObjectName("panel")
        right.setFixedWidth(380)

        split = QSplitter()
        split.addWidget(self._left_pane())
        split.addWidget(self.view)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setChildrenCollapsible(False)

        centre = QWidget()
        cl = QVBoxLayout(centre)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        cl.addWidget(split, 1)
        cl.addWidget(self.strip)
        self.setCentralWidget(centre)

    def _left_pane(self) -> QWidget:
        pane = QWidget()
        pane.setObjectName("leftpane")
        lay = QVBoxLayout(pane)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)

        def head(text):
            sec = Section(text)
            lay.addWidget(sec)
            return sec.form

        self.filter_box = QComboBox()
        self.filter_box.addItems(FILTERS)
        self.filter_box.currentIndexChanged.connect(self.library.set_filter)
        self.filter_box.installEventFilter(self)
        self.count_label = QLabel("")
        self.count_label.setObjectName("dim")
        f = head("Bibliothek")
        f.addRow(self.filter_box)
        f.addRow(self.count_label)

        f = head("Presets")
        self.preset_box = QComboBox()
        self.preset_box.activated.connect(self._on_preset_activated)
        self.preset_box.installEventFilter(self)
        f.addRow(self.preset_box)
        row = QHBoxLayout()
        self.preset_btns = []
        for text, fn in (("Speichern", self._save_preset), ("Überschr.", self._overwrite_preset), ("Löschen", self._delete_preset)):
            b = QPushButton(text)
            b.clicked.connect(lambda _c=False, fn=fn: fn())
            row.addWidget(b)
            self.preset_btns.append(b)
        f.addRow(row)

        f = head("Aktionen")
        self.apply_btn = QPushButton("Apply to all  →  auf alle Bilder")
        self.apply_btn.setObjectName("primary")
        self.apply_btn.clicked.connect(self.ed.apply_to_all)
        self.keep_chk = QCheckBox("Belichtung && WB pro Bild behalten")
        f.addRow(self.apply_btn)
        f.addRow(self.keep_chk)
        self.action_btns = [self.apply_btn]

        def row_of(*pairs):
            r = QHBoxLayout()
            for text, fn in pairs:
                b = QPushButton(text)
                b.clicked.connect(lambda _c=False, fn=fn: fn())
                r.addWidget(b)
                self.action_btns.append(b)
            f.addRow(r)

        row_of(("Kopieren", self.ed.copy_settings), ("Einfügen", self.ed.paste_settings))
        row_of(("Auf Auswahl übertragen", self.ed.sync_selected),)
        self.before_btn = QPushButton("Vorher (gedrückt halten · V)")
        self.before_btn.pressed.connect(lambda: self.set_before(True))
        self.before_btn.released.connect(lambda: self.set_before(False))
        self.action_btns.append(self.before_btn)
        f.addRow(self.before_btn)
        row_of(("Zurücksetzen", self.ed.reset_current),)
        row_of(("Rezept einfügen…", self.ed.paste_recipe), ("Rezept kopieren", self.ed.copy_recipe))
        row_of(("Einstellungen…", self.ed.save_settings_file), ("Laden…", self.ed.load_settings_file))
        row_of(("Export…", lambda: self.exporter.export(False)), ("Alle exportieren…", lambda: self.exporter.export(True)))
        lay.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(pane)
        scroll.setFixedWidth(272)
        scroll.setObjectName("leftpane")
        scroll.setFrameShape(QFrame.NoFrame)
        return scroll

    def _wire(self):
        v, ed = self.view, self.ed
        v.viewChanged.connect(lambda: self.request_render(True))
        v.cropChanged.connect(ed.on_view_crop)
        v.cropDone.connect(lambda: ed.toggle_crop(False))
        v.picked.connect(ed.on_picked)
        v.toolDone.connect(ed.on_tool_done)
        v.maskMoved.connect(ed.on_mask_moved)
        self.strip.currentItemChanged.connect(self.render.select)
        lib = self.library
        lib.status.connect(lambda m, ms: self.statusBar().showMessage(m, ms))
        lib.reset.connect(self._on_library_reset)
        lib.emptied.connect(self._on_emptied)
        lib.changed.connect(lambda: self.count_label.setText(f"{lib.shown} von {self.strip.count()} Bildern sichtbar"))

    def _shortcuts(self):
        ed, lib = self.ed, self.library
        for key, fn in ((Qt.Key_Left, lambda: self.step_image(-1)), (Qt.Key_Right, lambda: self.step_image(1))):
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.ApplicationShortcut)
            sc.activated.connect(fn)
        table = [(Qt.Key_R, ed.toggle_crop_shortcut), (Qt.Key_W, ed.toggle_pick_shortcut), (Qt.Key_S, ed.start_spot_tool),
                 (QKeySequence.Undo, ed.undo), (QKeySequence.Redo, ed.redo),
                 (Qt.Key_P, lambda: lib.set_flag("pick")), (Qt.Key_X, lambda: lib.set_flag("reject")),
                 (Qt.Key_Backslash, ed.toggle_split), (Qt.Key_J, ed.toggle_clip), (Qt.Key_F1, self.show_help),
                 (Qt.Key_Delete, lib.trash_current), (Qt.Key_Backspace, lib.trash_current),
                 ("Ctrl+Shift+C", ed.copy_settings), ("Ctrl+Shift+V", ed.paste_settings),
                 (Qt.Key_Up, lambda: ed.cycle_combo(-1)), (Qt.Key_Down, lambda: ed.cycle_combo(1))]
        table += [(f"Ctrl+{i}", lambda i=i: lib.set_rating(i)) for i in range(6)]
        for key, fn in table:
            k = QShortcut(QKeySequence(key), self)
            k.setContext(Qt.WindowShortcut)
            k.activated.connect(fn)

    # ---- Ereignisse
    def eventFilter(self, obj, ev):
        if isinstance(obj, QComboBox) and ev.type() in (QEvent.FocusIn, QEvent.Wheel):
            self.ed.last_combo = obj
        return super().eventFilter(obj, ev)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.open_paths([u.toLocalFile() for u in e.mimeData().urls()])

    def closeEvent(self, e):
        self.library.save_session()
        self.shutdown()
        e.accept()

    def shutdown(self):
        """Alle Hintergrund-Threads beenden, bevor Qt sie zerstört (sonst Abbruch beim Schließen)."""
        if getattr(self, "_down", False):
            return
        self._down = True
        self.library.shutdown()
        self.render.worker.stop()
        self.render.full.stop()
        self.exporter.shutdown()

    # ---- Aktionen
    def _on_library_reset(self):
        self.ed.crop_mode = False
        self.render.clear("Lade…")
        self.set_controls_enabled(False)

    def _on_emptied(self):
        self.render.clear("Kein Bild")
        self.set_controls_enabled(False)

    def open_paths(self, paths):
        self.library.open_paths(paths)

    def open_files(self):
        from PySide6.QtWidgets import QFileDialog
        from ..core import raw_io
        fmt = lambda s: " ".join(f"*{x} *{x.upper()}" for x in sorted(s))  # noqa: E731
        files, _ = QFileDialog.getOpenFileNames(
            self, "Bilder öffnen", "",
            f"Alle Bilder ({fmt(raw_io.ALL_EXT)});;RAW ({fmt(raw_io.RAW_EXT)});;JPEG/PNG/TIFF u. a. ({fmt(raw_io.IMG_EXT)})")
        self.open_paths(files)

    def open_folder(self):
        from PySide6.QtWidgets import QFileDialog
        d = QFileDialog.getExistingDirectory(self, "Ordner mit Bildern")
        if d:
            self.open_paths([d])

    def step_image(self, d: int):
        if QApplication.activeModalWidget() is not None or not self.isActiveWindow():
            return
        n = self.strip.count()
        if not n:
            return
        row = max(0, min(n - 1, self.strip.currentRow() + d))
        if row != self.strip.currentRow():
            self.strip.setCurrentRow(row)       # löst Auswahlwechsel aus -> Bild wird sofort geladen
            self.strip.scrollToItem(self.strip.currentItem())

    def set_controls_enabled(self, on: bool):
        self.ed.panel.set_enabled(on)
        for w in (self.preset_box, *self.preset_btns, *self.action_btns):
            w.setEnabled(on)

    def toggle_theme(self):
        dark = str(self.qs.value("dark", "true")).lower() != "true"
        self.qs.setValue("dark", dark)
        apply_theme(QApplication.instance(), dark)
        self.strip.viewport().update()

    def show_help(self):
        QMessageBox.information(self, "Tastenkürzel", HELP)

    # ---- Presets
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
            self.preset_box.setCurrentIndex(max(self.preset_box.findText(select, Qt.MatchFixedString), 0))
        self.preset_box.blockSignals(False)

    def _selected_preset(self):
        i = self.preset_box.currentIndex()
        return self.preset_box.itemText(i) if i > 0 else None

    def _on_preset_activated(self, idx):
        if idx > 0:
            self.ed.on_preset_chosen(self.preset_box.itemText(idx))

    def _save_preset(self):
        name = self.ed.save_preset_as(self._selected_preset() or "")
        if name:
            self.refresh_presets(name)

    def _overwrite_preset(self):
        name = self._selected_preset()
        if self.ed.overwrite_preset(name):
            self.refresh_presets(name)

    def _delete_preset(self):
        if self.ed.delete_preset(self._selected_preset()):
            self.refresh_presets()
