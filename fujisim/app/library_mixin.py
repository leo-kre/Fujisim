"""MainWindow-Mixin: Dateien/Ordner oeffnen, Filmstreifen, Papierkorb, Bewertung/Markierung,
Sidecar-Dateien, Sitzung merken/wiederherstellen."""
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

from ..widgets.thumb_delegate import TRASH_DIR, is_trashed, THUMB_W, THUMB_H
from ..widgets.workers import ThumbWorker


class LibraryMixin:
    def _thumb_event(self, ev) -> bool:
        d, vp = self.thumb_delegate, self.list.viewport()
        t = ev.type()
        if t in (QEvent.MouseMove, QEvent.MouseButtonPress):
            pos = ev.position().toPoint()
            it = self.list.itemAt(pos)
            if it is None:
                if d.hover:
                    d.hover = None
                    vp.update()
                return False
            idx = self.list.indexFromItem(it)
            r = self.list.visualItemRect(it)
            h = d.hit(r, pos)
            if t == QEvent.MouseMove:
                new = (idx.row(), h[1] - 1 if h and h[0] == "star" else -1, bool(h and h[0] == "trash"))
                if new != d.hover:
                    d.hover = new
                    vp.update()
                return False
            if h and ev.button() == Qt.LeftButton:
                path = it.data(Qt.UserRole)
                if h[0] == "star":
                    cur = self.meta.get(path, {}).get("rating", 0)
                    self.set_rating(0 if cur == h[1] else h[1], path)
                else:
                    self.restore_path(path) if is_trashed(path) else self.trash_path(path)
                return True
            return False
        if t == QEvent.Leave and d.hover:
            d.hover = None
            vp.update()
        return False

    def _gather(self, paths):
        files, seen = [], set()
        for p in map(Path, paths):
            if p.is_dir():
                folders = [p]
            elif p.suffix.lower() in raw_io.ALL_EXT:
                files.append(p)
                folders = [p.parent]
            else:
                continue
            for d in folders:
                if p.is_dir():
                    files += sorted(q for q in d.iterdir() if q.suffix.lower() in raw_io.ALL_EXT)
                tr = d / TRASH_DIR
                if tr.is_dir() and tr not in seen:
                    seen.add(tr)
                    files += sorted(q for q in tr.iterdir() if q.suffix.lower() in raw_io.ALL_EXT)
        out, done = [], set()
        for f in files:
            if str(f) not in done:
                done.add(str(f))
                out.append(f)
        return out

    def _rekey(self, old, new):
        for dct in (self.settings, self.items, self.meta, self.undo_stacks, self.redo_stacks):
            if old in dct:
                dct[new] = dct.pop(old)
        if old in self.items or new in self.items:
            self.items[new].setData(Qt.UserRole, new)
        if self.current == old:
            self.current = new
        self.__dict__.setdefault("_sc_cache", {}).pop(old, None)

    def _move_file(self, path, dst_dir):
        src = Path(path)
        dst_dir.mkdir(exist_ok=True)
        dst = naming.unique(dst_dir / src.name)
        shutil.move(str(src), str(dst))
        sc = Path(self.sidecar_path(str(src)))
        if sc.exists():
            shutil.move(str(sc), str(self.sidecar_path(str(dst))))
        return str(dst)

    def _after_move(self, old, new):
        was_current = self.current == old
        self._rekey(old, new)
        self.update_item(new)
        self.apply_filter()
        if was_current:
            nxt = None
            row = self.list.row(self.items[new])
            for k in list(range(row + 1, self.list.count())) + list(range(row - 1, -1, -1)):
                if not self.list.item(k).isHidden():
                    nxt = self.list.item(k)
                    break
            if nxt is not None:
                self.list.setCurrentItem(nxt)
            else:
                self.current, self.session = None, None
                self.render_serial += 1
                self.load_serial += 1
                self.set_controls_enabled(False)
                self.view.clear("Kein Bild")
                self.list.clearSelection()
        self.save_edits()

    def trash_path(self, path):
        """Bild in <Ordner>/_TRASH verschieben (nichts wird geloescht)."""
        try:
            new = self._move_file(path, Path(path).parent / TRASH_DIR)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Papierkorb", f"Konnte nicht verschoben werden: {exc}")
            return
        self.statusBar().showMessage(f"{Path(path).name} → {TRASH_DIR} (Filter „Papierkorb“ zeigt es, ↩ stellt es wieder her)", 8000)
        self._after_move(path, new)

    def restore_path(self, path):
        try:
            new = self._move_file(path, Path(path).parent.parent)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Papierkorb", f"Konnte nicht wiederhergestellt werden: {exc}")
            return
        self.statusBar().showMessage(f"{Path(new).name} wiederhergestellt", 6000)
        self._after_move(path, new)

    def trash_current(self):
        if self.current:
            self.restore_path(self.current) if is_trashed(self.current) else self.trash_path(self.current)

    def _saved_meta(self) -> dict:
        if not hasattr(self, "_smeta"):
            try:
                self._smeta = json.loads(self.qs.value("meta", "{}"))
            except Exception:  # noqa: BLE001
                self._smeta = {}
        return self._smeta

    def update_item(self, path):
        it = self.items.get(path)
        if it is not None:
            it.setText("")
            it.setToolTip(Path(path).name)
            self.list.viewport().update()

    def set_rating(self, r, path=None):
        path = path or self.current
        if not path:
            return
        self.meta.setdefault(path, {})["rating"] = r
        self.update_item(path)
        self.apply_filter()
        self.save_edits()

    def set_flag(self, flag):
        if not self.current:
            return
        m = self.meta.setdefault(self.current, {})
        m["flag"] = "" if m.get("flag") == flag else flag
        self.update_item(self.current)
        self.apply_filter()
        self.save_edits()

    def apply_filter(self, *_):
        k = self.filter_box.currentIndex()
        for path, it in self.items.items():
            m = self.meta.get(path, {})
            r, f = m.get("rating", 0), m.get("flag", "")
            show = (k == 0 or (1 <= k <= 4 and r >= k) or (k == 5 and r == 5) or (k == 6 and f == "pick")
                    or (k == 7 and f == "reject") or (k == 8 and f != "reject"))
            tr = is_trashed(path)
            it.setHidden(not (tr if k == 9 else (show and not tr)))

    @staticmethod
    def sidecar_path(path):
        return path + ".fujisim.json"

    def read_sidecar(self, path):
        try:
            p = self.sidecar_path(path)
            if os.path.exists(p):
                return json.loads(Path(p).read_text())
        except Exception:  # noqa: BLE001
            pass
        return None

    def write_sidecar(self, path):
        try:
            s, m = self.settings[path], self.meta.get(path, {})
            d = asdict(s)
            base = asdict(app_defaults())
            has_meta = bool(m.get("rating") or m.get("flag"))
            key = json.dumps([d, m], sort_keys=True)
            cache = self.__dict__.setdefault("_sc_cache", {})
            if cache.get(path) == key:
                return
            cache[path] = key
            p = self.sidecar_path(path)
            if d == base and not has_meta:
                if os.path.exists(p):
                    os.remove(p)
                return
            Path(p).write_text(json.dumps({"version": 1, "settings": d, "meta": m}, indent=1, ensure_ascii=False))
        except Exception:  # noqa: BLE001
            pass

    def _saved_edits(self) -> dict:
        if not hasattr(self, "_saved"):
            try:
                self._saved = json.loads(self.qs.value("edits", "{}"))
            except Exception:  # noqa: BLE001
                self._saved = {}
        return self._saved

    def save_edits(self):
        """Bearbeitungen aller geladenen Bilder merken (Bilder ausserhalb der Liste bleiben erhalten)."""
        try:
            saved = self._saved_edits()
            base = asdict(app_defaults())
            for path, s in self.settings.items():
                d = asdict(s)
                if d == base:
                    saved.pop(path, None)
                else:
                    saved[path] = d
            self.qs.setValue("edits", json.dumps(saved))
            allmeta = self._saved_meta()
            for p, m in self.meta.items():
                if m.get("rating") or m.get("flag"):
                    allmeta[p] = m
                else:
                    allmeta.pop(p, None)
            self.qs.setValue("meta", json.dumps(allmeta))
            self.qs.sync()
        except Exception:  # noqa: BLE001
            pass
        for path in list(self.settings):
            self.write_sidecar(path)

    def save_session(self):
        self.save_edits()
        try:
            self.qs.setValue("paths", json.dumps(list(self.settings)))
            self.qs.setValue("current", self.current or "")
            self.qs.sync()
        except Exception:  # noqa: BLE001
            pass

    def restore_session(self):
        try:
            paths = [p for p in json.loads(self.qs.value("paths", "[]")) if os.path.exists(p)]
            cur = self.qs.value("current", "")
        except Exception:  # noqa: BLE001
            return
        if not paths:
            return
        self.add_paths(paths)
        if cur in self.items:
            self.list.setCurrentItem(self.items[cur])
            self.list.scrollToItem(self.items[cur])

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.open_paths([u.toLocalFile() for u in e.mimeData().urls()])

    def _collect(self, paths):
        return self._gather(paths)

    def open_paths(self, paths):
        """Dateien/Ordner oeffnen: ersetzt die aktuelle Liste und zeigt das erste Bild (wie Lightroom)."""
        paths = [p for p in paths if p]
        if not self._collect(paths):
            self.statusBar().showMessage("Keine unterstützten Bilddateien gefunden", 8000)
            return
        self.save_edits()
        self.list.blockSignals(True)
        self.list.clear()
        self.list.blockSignals(False)
        self.settings.clear()
        self.items.clear()
        self.current = None
        self.session = None
        self.render_serial += 1
        self.load_serial += 1
        self.set_controls_enabled(False)
        self.view.clear("Lade…")
        gc.collect()
        self.add_paths(paths)
        if self.list.count() and self.current is None:
            self.list.setCurrentRow(0)

    def open_files(self):
        fmt = lambda s: " ".join(f"*{x} *{x.upper()}" for x in sorted(s))  # noqa: E731
        files, _ = QFileDialog.getOpenFileNames(
            self, "Bilder öffnen", "",
            f"Alle Bilder ({fmt(raw_io.ALL_EXT)});;RAW ({fmt(raw_io.RAW_EXT)});;JPEG/PNG/TIFF u. a. ({fmt(raw_io.IMG_EXT)})")
        self.open_paths(files)

    def open_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Ordner mit Bildern")
        if d:
            self.open_paths([d])

    def add_paths(self, paths):
        files = self._gather(paths)
        new = []
        for f in files:
            sp = str(f)
            if sp in self.settings:
                continue
            sc = self.read_sidecar(sp)
            d = sc.get("settings") if sc else self._saved_edits().get(sp)
            self.settings[sp] = (EditSettings.from_dict({**asdict(app_defaults()), **d})
                                 if d else app_defaults())
            m = (sc or {}).get("meta") or self._saved_meta().get(sp)
            if m:
                self.meta[sp] = {"rating": int(m.get("rating", 0)), "flag": m.get("flag", "")}
            it = QListWidgetItem(f.name)
            it.setData(Qt.UserRole, sp)
            it.setSizeHint(QSize(THUMB_W + 16, THUMB_H + 16))
            it.setIcon(self._placeholder())
            self.list.addItem(it)
            self.items[sp] = it
            self.update_item(sp)
            if raw_io.is_dataless(sp):
                it.setData(Qt.UserRole + 1, True)
                self.update_item(sp)
                it.setToolTip("Nur in iCloud – wird beim Öffnen heruntergeladen")
            else:
                new.append(sp)       # nur lokale Dateien: Vorschau lesen
        if new:
            tw = ThumbWorker(new)          # nur eingebettete JPEG-Vorschauen, keine Rohdaten
            tw.thumb.connect(self.on_thumb)
            self._thumb_refs = [x for x in getattr(self, "_thumb_refs", []) if x.isRunning()] + [tw]
            tw.start()
        if new and self.current is None:
            self.list.setCurrentRow(0)
        self.statusBar().showMessage(f"{self.list.count()} Bilder geladen")

    def _placeholder(self):
        if not hasattr(self, "_ph"):
            pm = QPixmap(THUMB_W, THUMB_H)
            pm.fill(QColor(50, 50, 50))
            self._ph = QIcon(pm)
        return self._ph

    def on_thumb(self, path, img):
        it = self.items.get(path)
        if it is not None:
            pm = QPixmap.fromImage(img)
            pm.setDevicePixelRatio(2.0)   # Vorschau ist 2x gross -> scharf auf Retina
            it.setIcon(QIcon(pm))
