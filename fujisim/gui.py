"""PySide6-Editor: Filmstreifen, Vorschau, Regler, 'Apply to all', Export."""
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

THUMB_W, THUMB_H = 200, 134      # Rahmen der Filmstreifen-Vorschau (Hoch- und Querformat passen hinein)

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


def to_qimage(arr: np.ndarray) -> QImage:
    arr = np.ascontiguousarray(arr)
    h, w, _ = arr.shape
    img = QImage(arr.data, w, h, 3 * w, QImage.Format_RGB888).copy()
    img.setColorSpace(QColorSpace(QColorSpace.NamedColorSpace.SRgb))
    return img


# ---------------------------------------------------------------- Worker (ein Thread, "latest wins")
class Worker(QThread):
    """Fuehrt Laden und Rendern nacheinander aus. Es gibt nie eine Warteschlange:
    neue Anfragen ersetzen alte, das Ergebnis veralteter Anfragen wird verworfen."""

    loaded = Signal(int, object)                # load_serial, session
    full_ready = Signal(int)                    # load_serial
    rendered = Signal(int, int, object, object, float)   # load_serial, render_serial, uint8, meta, secs
    failed = Signal(str)

    def __init__(self):
        super().__init__()
        self.cond = threading.Condition()
        self.load_req = None      # (serial, path)
        self.render_req = None    # dict
        self.full_req = None      # (serial, session)
        self.current_load = 0
        self.quit_flag = False

    def post_load(self, serial, path):
        with self.cond:
            self.current_load = serial
            self.load_req = (serial, path)
            self.render_req = None
            self.full_req = None
            self.cond.notify()

    def post_render(self, job):
        with self.cond:
            self.render_req = job
            self.cond.notify()

    def stop(self):
        with self.cond:
            self.quit_flag = True
            self.load_req = self.render_req = self.full_req = None
            self.current_load = -1
            self.cond.notify()
        if not self.wait(1500):          # steckt in einem langen Dekodier-/Lesevorgang
            self.terminate()
            self.wait(1500)

    def run(self):
        while True:
            with self.cond:
                while not (self.load_req or self.render_req or self.full_req or self.quit_flag):
                    self.cond.wait()
                if self.quit_flag:
                    return
                if self.load_req:
                    kind, item, self.load_req = "load", self.load_req, None
                elif self.render_req:
                    kind, item, self.render_req = "render", self.render_req, None
                else:
                    kind, item, self.full_req = "full", self.full_req, None
            try:
                if kind == "load":
                    serial, path = item
                    sess = ImageSession.open_fast(path)
                    if serial == self.current_load:
                        self.loaded.emit(serial, sess)
                        with self.cond:
                            if serial == self.current_load and not self.load_req:
                                self.full_req = (serial, sess)
                elif kind == "render":
                    if item["load"] != self.current_load:
                        continue
                    t0 = time.perf_counter()
                    out = item["session"].render(item["s"], item["z"], item["X0"], item["Y0"], item["cw"], item["ch"])
                    if item.get("s_before") is not None:
                        cut = min(max(item["cut"], 0), out.shape[1])
                        bef = item["session"].render(item["s_before"], item["z"], item["X0"], item["Y0"], item["cw"], item["ch"])
                        out = np.array(out)
                        out[:, cut:] = bef[:, cut:]
                    self.rendered.emit(item["load"], item["serial"], np.ascontiguousarray(out), item["meta"],
                                       time.perf_counter() - t0)
                else:
                    serial, sess = item
                    if serial == self.current_load:
                        sess.load_full()
                        if serial == self.current_load:
                            self.full_ready.emit(serial)
            except Exception as exc:  # noqa: BLE001
                self.failed.emit(f"{type(exc).__name__}: {exc}")
            finally:
                item = sess = out = None   # keine Referenz auf das letzte Bild festhalten


class ThumbWorker(QThread):
    """Liest nur die eingebetteten JPEG-Vorschauen (billig). Haelt keine Bilddaten."""
    thumb = Signal(str, object)

    def __init__(self, paths):
        super().__init__()
        self.paths = paths

    def run(self):
        for p in self.paths:
            if self.isInterruptionRequested():
                return
            data = raw_io.thumb_bytes(p)
            if not data:
                continue
            buf = QBuffer()
            buf.setData(data)
            buf.open(QBuffer.ReadOnly)
            rd = QImageReader(buf)
            rd.setAutoTransform(True)
            img = rd.read()
            if not img.isNull():
                self.thumb.emit(p, img.scaled(QSize(THUMB_W * 2, THUMB_H * 2), Qt.KeepAspectRatio, Qt.SmoothTransformation))


TRASH_DIR = "_TRASH"


def is_trashed(path) -> bool:
    return Path(path).parent.name == TRASH_DIR


class ThumbDelegate(QStyledItemDelegate):
    """Filmstreifen-Kachel: nur die Vorschau; unter dem Mauszeiger erscheinen unten 5 Sterne und ein Papierkorb."""
    STAR_W = 21

    def __init__(self, win):
        super().__init__(win.list)
        self.win = win
        self.hover = None            # (Zeile, Sternindex 0..5 oder -1, ueber Papierkorb)

    @staticmethod
    def thumb_rect(r):
        return r.adjusted(6, 6, -6, -6)

    def bar_rect(self, r):
        t = self.thumb_rect(r)
        return QRect(t.left(), t.bottom() - 25, t.width(), 25)

    def star_rects(self, r):
        b = self.bar_rect(r)
        return [QRect(b.left() + 6 + i * self.STAR_W, b.top(), self.STAR_W, b.height()) for i in range(5)]

    def trash_rect(self, r):
        b = self.bar_rect(r)
        return QRect(b.right() - 30, b.top(), 28, b.height())

    def hit(self, r, pos):
        """-> ('star', n) | ('trash',) | None"""
        if not self.bar_rect(r).contains(pos):
            return None
        for i, sr in enumerate(self.star_rects(r)):
            if sr.contains(pos):
                return ("star", i + 1)
        if self.trash_rect(r).contains(pos):
            return ("trash",)
        return None

    def sizeHint(self, option, index):
        return QSize(THUMB_W + 16, THUMB_H + 16)

    def paint(self, p, opt, index):
        path = index.data(Qt.UserRole)
        m = self.win.meta.get(path, {})
        trashed = is_trashed(path)
        r = opt.rect
        pal = opt.palette
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        t = self.thumb_rect(r)
        p.fillRect(t, QColor(45, 45, 45))
        ic = index.data(Qt.DecorationRole)
        if isinstance(ic, QIcon) and not ic.isNull():
            pm = ic.pixmap(THUMB_W, THUMB_H)
            if not pm.isNull():
                sz = pm.size() / pm.devicePixelRatio()
                sc = min(t.width() / sz.width(), t.height() / sz.height())
                w, h = sz.width() * sc, sz.height() * sc
                target = QRectF(t.center().x() - w / 2, t.center().y() - h / 2, w, h)
                p.setOpacity(0.35 if (trashed or m.get("flag") == "reject") else 1.0)
                p.drawPixmap(target, pm, QRectF(pm.rect()))
                p.setOpacity(1.0)
        if opt.state & QStyle.State_Selected:
            p.setPen(QPen(pal.color(QPalette.Highlight), 3))
            p.setBrush(Qt.NoBrush)
            p.drawRect(t.adjusted(1, 1, -1, -1))
        f = p.font()
        f.setPointSizeF(max(f.pointSizeF(), 9) + 1)
        p.setFont(f)
        if m.get("flag") == "pick":
            p.setPen(QColor(255, 200, 40))
            p.drawText(QRect(t.left() + 4, t.top() + 2, 24, 22), Qt.AlignLeft | Qt.AlignVCenter, "⚑")
        if index.data(Qt.UserRole + 1):
            p.setPen(QColor(200, 220, 255))
            p.drawText(QRect(t.right() - 28, t.top() + 2, 24, 22), Qt.AlignRight | Qt.AlignVCenter, "☁")
        hov = self.hover if (self.hover and self.hover[0] == index.row()) else None
        rating = m.get("rating", 0)
        if hov:
            b = self.bar_rect(r)
            p.fillRect(b, QColor(0, 0, 0, 165))
            shown = hov[1] if hov[1] >= 0 else rating
            for i, sr in enumerate(self.star_rects(r)):
                p.setPen(QColor(255, 200, 40) if i < shown else QColor(190, 190, 190))
                p.drawText(sr, Qt.AlignCenter, "★" if i < shown else "☆")
            p.setPen(QColor(255, 120, 110) if hov[2] else QColor(235, 235, 235))
            p.drawText(self.trash_rect(r), Qt.AlignCenter, "↩" if trashed else "🗑")
        elif rating:
            p.setPen(QColor(255, 200, 40))
            p.drawText(QRect(t.left() + 6, t.bottom() - 24, t.width() - 12, 22), Qt.AlignLeft | Qt.AlignVCenter,
                       "★" * rating)
        p.restore()


class ExportTask(QRunnable):
    """Ein Exportauftrag. Mehrere Auftraege laufen nacheinander (Warteschlange des Thread-Pools)."""

    def __init__(self, win, jobs, outdir, opt):
        super().__init__()
        self.win, self.jobs, self.outdir, self.opt = win, jobs, outdir, opt
        self.cancel = False

    def run(self):
        errors = []
        o = self.opt
        done = 0
        for i, (path, s) in enumerate(self.jobs, 1):
            if self.cancel:
                break
            done = i - 1
            self.win.sig.export_progress.emit(i - 1, os.path.basename(path))
            name = naming.render(o["template"], path, s, i)
            dst = Path(self.outdir) / f"{name}.{o['fmt']}"
            if not o["overwrite"]:
                dst = naming.unique(dst)
            try:
                export_file(path, s, str(dst), o["quality"], resize=o["resize"], no_upscale=o["no_upscale"],
                            colorspace=o["colorspace"])
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{os.path.basename(path)}: {exc}")
            done = i
            self.win.sig.export_progress.emit(i, os.path.basename(path))
        self.win.sig.export_done.emit(done, errors)


class Signals(QObject):
    export_progress = Signal(int, str)
    export_done = Signal(int, list)


# ---------------------------------------------------------------- Bildanzeige mit Zoom/Pan
class ImageView(QWidget):
    """Zeigt das gerenderte Ausschnittsbild. Zoom (Mausrad), Pan (Ziehen), Doppelklick: Fit <-> 100 %.

    Bildkoordinaten sind Originalpixel; `zoom` = Geraetepixel pro Originalpixel.
    """
    viewChanged = Signal()
    cropChanged = Signal(object)      # (x, y, w, h) normiert auf die Arbeitsflaeche
    cropDone = Signal()
    picked = Signal(float, float)     # Pipette: Position in Bildkoordinaten
    toolDone = Signal(str, object)    # Werkzeug ('linear'|'radial'|'brush'|'spot'|'spot_src'), Daten (Bruchteile des Bildes)
    maskMoved = Signal(int, object)   # Maske per Griff verschoben: Index, neue Maske

    def __init__(self):
        super().__init__()
        self.pick_mode = False
        self.tool = None              # lokales Werkzeug (siehe toolDone)
        self.tool_r = 0.03            # Radius (Anteil der langen Kante) fuer Pinsel/Stempel
        self.tool_feather = 0.5
        self._tdrag = None
        self._mdrag = None            # Griff-Ziehen an der ausgewaehlten Maske: (Griff, Index, Ausgangsmaske)
        self.local_visible = False    # Overlay nur sichtbar, solange die Gruppe "Lokal & Retusche" offen ist
        self.masks = []               # Overlay: Masken, ausgewaehlte, Retuschepunkte
        self.sel_mask = -1
        self.spots = []
        self.split = False
        self.setMinimumSize(400, 300)
        self.setMouseTracking(True)
        self.crop_mode = False
        self.crop_rect = (0.0, 0.0, 1.0, 1.0)
        self.crop_ratio = 0.0         # Breite/Hoehe, 0 = frei
        self.crop_ok = None           # Pruefung (rect) -> bool, z. B. "liegt im gedrehten Bild"
        self._cdrag = None
        self.setFocusPolicy(Qt.StrongFocus)
        self.W = self.H = 0
        self.fit = True
        self.zoom = 1.0
        self.cx = self.cy = 0.0
        self.img = None
        self.meta = None
        self.drag = None
        self.message = "Bilder (RAW, JPEG, PNG, TIFF …) hierher ziehen\noder „Öffnen“ wählen"

    # -- Geometrie
    def dev(self):
        r = self.devicePixelRatioF()
        return max(1, int(self.width() * r)), max(1, int(self.height() * r)), r

    def fit_zoom(self):
        dw, dh, _ = self.dev()
        return min(dw / self.W, dh / self.H, 1.0) if self.W else 1.0

    def eff_zoom(self):
        return self.fit_zoom() if self.fit else self.zoom

    def vrect(self):
        """-> (z, left, top, vw, vh) in Bildkoordinaten."""
        dw, dh, _ = self.dev()
        z = self.eff_zoom()
        vw, vh = dw / z, dh / z
        if self.fit or vw >= self.W:
            cx = self.W / 2
        else:
            cx = min(max(self.cx, vw / 2), self.W - vw / 2)
        if self.fit or vh >= self.H:
            cy = self.H / 2
        else:
            cy = min(max(self.cy, vh / 2), self.H - vh / 2)
        self.cx, self.cy = cx, cy
        return z, cx - vw / 2, cy - vh / 2, vw, vh

    def request_params(self, q: float):
        """Ausgabegitter-Ausschnitt fuer den Renderer: (zr, X0, Y0, cw, ch)."""
        z, left, top, vw, vh = self.vrect()
        zr = z * q
        X0, Y0 = max(0, round(left * zr)), max(0, round(top * zr))
        X1 = min(round(self.W * zr), round((left + vw) * zr))
        Y1 = min(round(self.H * zr), round((top + vh) * zr))
        return zr, X0, Y0, max(1, X1 - X0), max(1, Y1 - Y0)

    # -- Anzeige
    def set_size(self, W, H, reset=True):
        if reset or (W, H) != (self.W, self.H):
            sx = W / self.W if self.W else 1
            self.W, self.H = W, H
            if reset:
                self.fit = True
            else:
                self.cx *= sx
                self.cy *= sx

    def set_image(self, qimg, meta):
        self.img, self.meta = qimg, meta
        self.update()

    def clear(self, message=""):
        self.img = self.meta = None
        self.W = self.H = 0
        self.message = message
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.contentsRect(), QColor(24, 24, 24))
        if self.img is None or not self.W:
            p.setPen(QColor(150, 150, 150))
            p.drawText(self.contentsRect(), Qt.AlignCenter, self.message)
            return
        z, left, top, _, _ = self.vrect()
        zr, Xa, Ya = self.meta
        r = self.devicePixelRatioF()
        sx = z / zr
        tgt = QRectF((Xa / zr - left) * z / r, (Ya / zr - top) * z / r,
                     self.img.width() * sx / r, self.img.height() * sx / r)
        p.setRenderHint(QPainter.SmoothPixmapTransform, abs(sx - 1) > 1e-3)
        p.drawImage(tgt, self.img)
        if self.crop_mode:
            self._paint_crop(p)
        else:
            self._paint_local(p)
        if self.split:
            p.setPen(QPen(QColor(255, 255, 255, 200), 1.5))
            p.drawLine(self.width() // 2, 0, self.width() // 2, self.height())

    # -- Lokale Korrekturen: Overlay + Bedienung
    def _w(self, fx, fy):
        z, left, top, _, _ = self.vrect()
        r = self.devicePixelRatioF()
        return (fx * self.W - left) * z / r, (fy * self.H - top) * z / r

    def _wlen(self, frac_long):
        z = self.eff_zoom()
        return frac_long * max(self.W, self.H) * z / self.devicePixelRatioF()

    def _paint_local(self, p):
        if not self.local_visible and not self.tool:
            return
        p.setRenderHint(QPainter.Antialiasing)
        for i, m in enumerate(self.masks):
            sel = i == self.sel_mask
            pen = QPen(QColor(255, 210, 60, 255 if sel else 110), 1.6 if sel else 1)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            k = m.get("kind")
            if k == "linear":
                a, b = self._w(m["x0"], m["y0"]), self._w(m["x1"], m["y1"])
                p.drawLine(QPointF(*a), QPointF(*b))
                for q in (a, b):
                    p.drawEllipse(QPointF(*q), 5, 5)
            elif k in ("radial", "ellipse"):
                c = self._w(m["cx"], m["cy"])
                p.save()
                p.translate(QPointF(*c))
                p.rotate(m.get("angle", 0.0))
                p.drawEllipse(QPointF(0, 0), self._wlen(m["rx"]), self._wlen(m["ry"]))
                p.restore()
                p.drawEllipse(QPointF(*c), 4, 4)
            elif k == "brush" and sel:
                rad = self._wlen(m.get("radius", 0.03))
                for st in m.get("strokes", []):
                    for q in st[::3]:
                        p.drawEllipse(QPointF(*self._w(q[0], q[1])), rad, rad)
        if not self.tool and 0 <= self.sel_mask < len(self.masks):
            p.setPen(QPen(QColor(40, 40, 40), 1))
            p.setBrush(QColor(255, 210, 60))
            for hx, hy in self._mask_handles(self.masks[self.sel_mask]).values():
                p.drawRect(QRectF(hx - 4, hy - 4, 8, 8))
            p.setBrush(Qt.NoBrush)
        for i, sp in enumerate(self.spots):
            r = self._wlen(sp["r"])
            c, s_ = QPointF(*self._w(sp["x"], sp["y"])), QPointF(*self._w(sp["sx"], sp["sy"]))
            p.setPen(QPen(QColor(90, 220, 255, 230), 1.5))
            p.drawEllipse(c, r, r)
            p.setPen(QPen(QColor(90, 220, 255, 140), 1.2, Qt.DashLine))
            p.drawEllipse(s_, r, r)
            p.drawLine(c, s_)
        d = self._tdrag
        if d and d[0] in ("linear", "radial", "ellipse", "spot"):
            p.setPen(QPen(QColor(255, 255, 255, 220), 1.2, Qt.DashLine))
            a, b = self._w(*d[1]), self._w(*d[2])
            if d[0] == "linear":
                p.drawLine(QPointF(*a), QPointF(*b))
            elif d[0] == "ellipse":
                p.drawEllipse(QRectF(QPointF(*a), QPointF(*b)).normalized())
            else:
                rr = math.hypot(b[0] - a[0], b[1] - a[1])
                p.drawEllipse(QPointF(*a), rr, rr)
        if d and d[0] == "brush":
            p.setPen(QPen(QColor(255, 255, 255, 160), 1))
            rad = self._wlen(self.tool_r)
            for q in d[1][::3]:
                p.drawEllipse(QPointF(*self._w(*q)), rad, rad)

    def _mask_handles(self, m):
        """Griffe der Maske in Widget-Koordinaten: {name: (x, y)}."""
        k = m.get("kind")
        if k == "linear":
            a, b = self._w(m["x0"], m["y0"]), self._w(m["x1"], m["y1"])
            return {"p0": a, "p1": b, "mid": ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)}
        if k in ("radial", "ellipse"):
            c = self._w(m["cx"], m["cy"])
            rx, ry = self._wlen(m["rx"]), self._wlen(m["ry"])
            a = math.radians(m.get("angle", 0.0))
            ex, ey = (math.cos(a), math.sin(a)), (-math.sin(a), math.cos(a))
            pt = lambda ux, uy: (c[0] + ex[0] * ux + ey[0] * uy, c[1] + ex[1] * ux + ey[1] * uy)  # noqa: E731
            h = {"c": c, "r": pt(rx, 0), "l": pt(-rx, 0), "b": pt(0, ry), "t": pt(0, -ry)}
            if k == "ellipse":
                h["rot"] = pt(0, -ry - 24)      # Drehgriff ueber dem oberen Griff
            return h
        return {}

    def _mask_hit(self, pos):
        if self.tool or not self.local_visible or self.crop_mode or self.pick_mode:
            return None
        if not 0 <= self.sel_mask < len(self.masks):
            return None
        best, bd = None, 10.0
        for name, (hx, hy) in self._mask_handles(self.masks[self.sel_mask]).items():
            d = max(abs(pos.x() - hx), abs(pos.y() - hy))
            if d <= bd:
                best, bd = name, d
        return best

    def _mask_press(self, name, e):
        i = self.sel_mask
        self._mdrag = (name, i, dict(self.masks[i]), self._frac(e.position()))

    def _mask_move(self, e):
        name, i, m0, f0 = self._mdrag
        fx, fy = self._frac(e.position())
        dx, dy = fx - f0[0], fy - f0[1]
        W, H = float(self.W), float(self.H)
        long = max(W, H)
        m = dict(m0)
        cl = lambda v: min(max(v, 0.0), 1.0)  # noqa: E731
        if m["kind"] == "linear":
            if name in ("p0", "mid"):
                m["x0"], m["y0"] = cl(m0["x0"] + dx), cl(m0["y0"] + dy)
            if name in ("p1", "mid"):
                m["x1"], m["y1"] = cl(m0["x1"] + dx), cl(m0["y1"] + dy)
        elif name == "c":
            m["cx"], m["cy"] = cl(m0["cx"] + dx), cl(m0["cy"] + dy)
        elif name == "rot":
            m["angle"] = math.degrees(math.atan2((fy - m0["cy"]) * H, (fx - m0["cx"]) * W)) + 90.0
            if e.modifiers() & Qt.ShiftModifier:           # Shift: in 15-Grad-Schritten
                m["angle"] = round(m["angle"] / 15.0) * 15.0
            m["angle"] = (m["angle"] + 180.0) % 360.0 - 180.0
        else:
            horiz = name in ("l", "r")
            a = math.radians(m0.get("angle", 0.0))
            px, py = (fx - m0["cx"]) * W, (fy - m0["cy"]) * H
            rx = abs(px * math.cos(a) + py * math.sin(a)) / long
            ry = abs(-px * math.sin(a) + py * math.cos(a)) / long
            if m["kind"] == "radial":      # Kreis: beide Radien gemeinsam
                m["rx"] = m["ry"] = max(rx if horiz else ry, 0.005)
            elif horiz:
                m["rx"] = max(rx, 0.005)
            else:
                m["ry"] = max(ry, 0.005)
        self.maskMoved.emit(i, m)

    def _frac(self, pos):
        X, Y = self._to_image(pos)
        return X / self.W, Y / self.H

    def _tool_press(self, e):
        f = self._frac(e.position())
        if self.tool == "brush":
            self._tdrag = ("brush", [f])
        elif self.tool == "spot_src":
            self.toolDone.emit("spot_src", f)
            self.tool = None
            self.unsetCursor()
        else:
            self._tdrag = (self.tool, f, f)
        self.update()

    def _tool_move(self, e):
        d = self._tdrag
        if not d:
            return
        f = self._frac(e.position())
        if d[0] == "brush":
            d[1].append(f)
        else:
            self._tdrag = (d[0], d[1], f)
        self.update()

    def _tool_release(self, e):
        d, self._tdrag = self._tdrag, None
        if not d:
            return
        if d[0] != "brush":
            self.tool = None
            self.unsetCursor()
        long = float(max(self.W, self.H))
        if d[0] == "brush":
            self.toolDone.emit("brush", d[1])
        else:
            (x0, y0), (x1, y1) = d[1], d[2]
            dist = math.hypot((x1 - x0) * self.W, (y1 - y0) * self.H) / long
            if d[0] == "linear":
                if dist < 0.01:                      # Klick ohne Ziehen: Standard-Verlauf von der Klickstelle nach unten
                    x1, y1 = x0, min(1.0, y0 + 0.3)
                self.toolDone.emit("linear", (x0, y0, x1, y1))
            elif d[0] == "radial":
                r = dist if dist >= 0.01 else 0.15
                self.toolDone.emit("radial", (x0, y0, r))
            elif d[0] == "ellipse":
                if abs(x1 - x0) * self.W / long < 0.01 and abs(y1 - y0) * self.H / long < 0.01:
                    self.toolDone.emit("ellipse", (x0, y0, 0.2, 0.12))   # Klick: Standard-Ellipse
                else:
                    self.toolDone.emit("ellipse", ((x0 + x1) / 2, (y0 + y1) / 2,
                                                   abs(x1 - x0) * self.W / long / 2,
                                                   abs(y1 - y0) * self.H / long / 2))
            else:
                r = dist if dist >= 0.004 else self.tool_r
                self.toolDone.emit("spot", (x0, y0, r))
        self.update()

    # -- Zuschneiden: Overlay + Bedienung
    def _wrect(self):
        """Zuschnitt in Widget-Koordinaten (x0, y0, x1, y1)."""
        z, left, top, _, _ = self.vrect()
        r = self.devicePixelRatioF()
        x, y, w, h = self.crop_rect
        f = lambda X, Y: ((X - left) * z / r, (Y - top) * z / r)  # noqa: E731
        a, b = f(x * self.W, y * self.H)
        c, d = f((x + w) * self.W, (y + h) * self.H)
        return a, b, c, d

    def _paint_crop(self, p):
        x0, y0, x1, y1 = self._wrect()
        W, Hh = self.width(), self.height()
        dim = QColor(0, 0, 0, 150)
        p.fillRect(QRectF(0, 0, W, max(0, y0)), dim)
        p.fillRect(QRectF(0, y1, W, max(0, Hh - y1)), dim)
        p.fillRect(QRectF(0, y0, max(0, x0), y1 - y0), dim)
        p.fillRect(QRectF(x1, y0, max(0, W - x1), y1 - y0), dim)
        p.setPen(QPen(QColor(255, 255, 255, 230), 1.5))
        p.setBrush(Qt.NoBrush)
        p.drawRect(QRectF(x0, y0, x1 - x0, y1 - y0))
        p.setPen(QPen(QColor(255, 255, 255, 90), 1))
        for k in (1, 2):
            p.drawLine(x0 + (x1 - x0) * k / 3, y0, x0 + (x1 - x0) * k / 3, y1)
            p.drawLine(x0, y0 + (y1 - y0) * k / 3, x1, y0 + (y1 - y0) * k / 3)
        p.setPen(QPen(QColor(30, 30, 30), 1))
        p.setBrush(QColor(255, 255, 255))
        for hx, hy in self._handles(x0, y0, x1, y1).values():
            p.drawRect(QRectF(hx - 4, hy - 4, 8, 8))

    @staticmethod
    def _handles(x0, y0, x1, y1):
        mx, my = (x0 + x1) / 2, (y0 + y1) / 2
        return {"tl": (x0, y0), "t": (mx, y0), "tr": (x1, y0), "r": (x1, my),
                "br": (x1, y1), "b": (mx, y1), "bl": (x0, y1), "l": (x0, my)}

    def _hit(self, pos):
        x0, y0, x1, y1 = self._wrect()
        for name, (hx, hy) in self._handles(x0, y0, x1, y1).items():
            if abs(pos.x() - hx) <= 9 and abs(pos.y() - hy) <= 9:
                return name
        if x0 <= pos.x() <= x1 and y0 <= pos.y() <= y1:
            return "move"
        return None

    def _to_image(self, pos):
        z, left, top, _, _ = self.vrect()
        r = self.devicePixelRatioF()
        return left + pos.x() * r / z, top + pos.y() * r / z

    def _crop_press(self, e):
        hit = self._hit(e.position())
        if hit:
            X, Y = self._to_image(e.position())
            x, y, w, h = self.crop_rect
            self._cdrag = (hit, X, Y, (x * self.W, y * self.H, (x + w) * self.W, (y + h) * self.H))

    def _crop_move(self, e):
        W, H = float(self.W), float(self.H)
        if not self._cdrag:
            cur = {"tl": Qt.SizeFDiagCursor, "br": Qt.SizeFDiagCursor, "tr": Qt.SizeBDiagCursor,
                   "bl": Qt.SizeBDiagCursor, "t": Qt.SizeVerCursor, "b": Qt.SizeVerCursor,
                   "l": Qt.SizeHorCursor, "r": Qt.SizeHorCursor, "move": Qt.SizeAllCursor}.get(self._hit(e.position()))
            self.setCursor(QCursor(cur) if cur else QCursor(Qt.ArrowCursor))
            return
        hit, X0, Y0, (a, b, c, d) = self._cdrag
        X, Y = self._to_image(e.position())
        dx, dy = X - X0, Y - Y0
        ratio = self.crop_ratio
        MIN = 24.0
        if hit == "move":
            w, h = c - a, d - b
            na = min(max(a + dx, 0.0), W - w)
            nb = min(max(b + dy, 0.0), H - h)
            cand = (na, nb, na + w, nb + h)
        else:
            if "l" in hit:
                a = min(a + dx, c - MIN)
            if "r" in hit:
                c = max(c + dx, a + MIN)
            if "t" in hit:
                b = min(b + dy, d - MIN)
            if "b" in hit:
                d = max(d + dy, b + MIN)
            if ratio > 0:
                w, h = c - a, d - b
                if len(hit) == 2:                          # Ecke: gegenueberliegende Ecke bleibt
                    if w / h > ratio:
                        w = h * ratio
                    else:
                        h = w / ratio
                    if "l" in hit:
                        a = c - w
                    else:
                        c = a + w
                    if "t" in hit:
                        b = d - h
                    else:
                        d = b + h
                elif hit in ("l", "r"):                  # Kante: Hoehe folgt, um die Mitte
                    h = w / ratio
                    my = (b + d) / 2
                    b, d = my - h / 2, my + h / 2
                else:
                    w = h * ratio
                    mx = (a + c) / 2
                    a, c = mx - w / 2, mx + w / 2
            cand = (a, b, c, d)
        if cand[0] < -1e-6 or cand[1] < -1e-6 or cand[2] > W + 1e-6 or cand[3] > H + 1e-6:
            return
        rect = (cand[0] / W, cand[1] / H, (cand[2] - cand[0]) / W, (cand[3] - cand[1]) / H)
        if self.crop_ok is not None and not self.crop_ok(rect):
            return
        self.crop_rect = rect
        self.cropChanged.emit(rect)
        self.update()

    # -- Interaktion
    def _changed(self):
        self.update()
        self.viewChanged.emit()

    def wheelEvent(self, e):
        if not self.W or self.crop_mode:
            return
        z, left, top, vw, vh = self.vrect()
        r = self.devicePixelRatioF()
        px, py = e.position().x() * r, e.position().y() * r
        ix, iy = left + px / z, top + py / z
        steps = e.angleDelta().y() / 120.0
        z2 = min(max(z * (1.2 ** steps), self.fit_zoom()), 8.0)
        if z2 <= self.fit_zoom() * 1.001:
            self.fit = True
        else:
            self.fit, self.zoom = False, z2
            dw, dh, _ = self.dev()
            self.cx = ix - px / z2 + dw / z2 / 2
            self.cy = iy - py / z2 + dh / z2 / 2
        self._changed()

    def mousePressEvent(self, e):
        if self.tool and self.W:
            if e.button() == Qt.LeftButton:
                self._tool_press(e)
            return
        if self.pick_mode and self.W:
            if e.button() == Qt.LeftButton:
                r = self.devicePixelRatioF()
                z, left, top, _, _ = self.vrect()
                self.picked.emit(left + e.position().x() * r / z, top + e.position().y() * r / z)
            return
        if self.crop_mode and self.W:
            if e.button() == Qt.LeftButton:
                self._crop_press(e)
            return
        if e.button() == Qt.LeftButton and self.W:
            hit = self._mask_hit(e.position())
            if hit:
                self._mask_press(hit, e)
                return
            self.drag = (e.position(), self.cx, self.cy)

    def mouseMoveEvent(self, e):
        if self.tool and self.W:
            self._tool_move(e)
            return
        if self._mdrag:
            self._mask_move(e)
            return
        if self.W and not self.drag and not self.crop_mode and not self.pick_mode:
            self.setCursor(QCursor(Qt.SizeAllCursor) if self._mask_hit(e.position()) else QCursor(Qt.ArrowCursor))
        if self.crop_mode and self.W:
            self._crop_move(e)
            return
        if self.drag and self.W and not self.fit:
            r = self.devicePixelRatioF()
            p0, cx0, cy0 = self.drag
            z = self.eff_zoom()
            self.cx = cx0 - (e.position().x() - p0.x()) * r / z
            self.cy = cy0 - (e.position().y() - p0.y()) * r / z
            self._changed()

    def mouseReleaseEvent(self, e):
        if self._tdrag:
            self._tool_release(e)
        if self._mdrag:
            self._mdrag = None
            self.maskMoved.emit(-1, None)     # Ende des Ziehens: volle Qualitaet rendern
        self.drag = None
        self._cdrag = None

    def mouseDoubleClickEvent(self, e):
        if not self.W:
            return
        if self.crop_mode:
            self.cropDone.emit()
            return
        if self.fit:
            r = self.devicePixelRatioF()
            z, left, top, _, _ = self.vrect()
            self.cx = left + e.position().x() * r / z
            self.cy = top + e.position().y() * r / z
            self.fit, self.zoom = False, 1.0
        else:
            self.fit = True
        self._changed()

    def keyPressEvent(self, e):
        if self.crop_mode and e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Escape):
            self.cropDone.emit()
        elif self.pick_mode and e.key() == Qt.Key_Escape:
            self.picked.emit(-1.0, -1.0)
        elif self.tool and e.key() == Qt.Key_Escape:
            self.tool, self._tdrag = None, None
            self.unsetCursor()
            self.toolDone.emit("cancel", None)
        elif e.key() == Qt.Key_0:
            self.fit = True
            self._changed()
        elif e.key() == Qt.Key_1 and self.W:
            self.fit, self.zoom = False, 1.0
            self._changed()

    def resizeEvent(self, e):
        self.viewChanged.emit()


class ResetSlider(QSlider):
    """Doppelklick setzt den Regler auf den Standardwert zurück."""

    def __init__(self, default):
        super().__init__(Qt.Horizontal)
        self.default = default

    def mouseDoubleClickEvent(self, e):
        self.setValue(self.default)


# ---------------------------------------------------------------- Hauptfenster

# ---------------------------------------------------------------- Graphen: Histogramm, Farbrad, Tonkurve
class HistogramWidget(QWidget):
    """RGB- + Luma-Histogramm des gerade angezeigten Bildes, mit Hinweis auf abgeschnittene Tiefen/Lichter."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(96)
        self.bins = None            # (4, 256): R, G, B, Luma
        self.clip = (0.0, 0.0)

    def set_image(self, arr: np.ndarray):
        a = arr[::3, ::3].reshape(-1, 3)
        luma = (a @ np.array([0.2126, 0.7152, 0.0722], np.float32)).astype(np.uint8)
        h = [np.bincount(a[:, c], minlength=256)[:256] for c in range(3)] + [np.bincount(luma, minlength=256)[:256]]
        self.bins = np.array(h, np.float32)
        n = max(1, a.shape[0])
        self.clip = (float((a.min(1) == 0).sum() / n), float((a.max(1) == 255).sum() / n))
        self.update()

    def luma_bins(self):
        return None if self.bins is None else self.bins[3]

    def paintEvent(self, _):
        p = QPainter(self)
        r = self.rect().adjusted(0, 0, -1, -1)
        p.fillRect(r, QColor(28, 28, 28))
        p.setPen(QColor(60, 60, 60))
        for k in range(1, 4):
            p.drawLine(r.width() * k // 4, 0, r.width() * k // 4, r.height())
        if self.bins is None:
            return
        top = float(np.percentile(self.bins[:3], 99.5)) or 1.0
        W, H = r.width(), r.height() - 2
        xs = np.linspace(0, W, 256)
        cols = [QColor(255, 60, 60, 120), QColor(60, 220, 60, 120), QColor(70, 110, 255, 120), QColor(210, 210, 210, 70)]
        p.setPen(Qt.NoPen)
        for c in (3, 0, 1, 2):
            poly = QPolygonF([QPointF(0, H + 1)] + [QPointF(xs[i], H + 1 - min(1.0, self.bins[c][i] / top) * H) for i in range(256)]
                             + [QPointF(W, H + 1)])
            p.setBrush(cols[c])
            p.drawPolygon(poly)
        if self.clip[0] > 0.005:
            p.setBrush(QColor(80, 140, 255))
            p.drawPolygon(QPolygonF([QPointF(2, 2), QPointF(12, 2), QPointF(2, 12)]))
        if self.clip[1] > 0.005:
            p.setBrush(QColor(255, 120, 80))
            p.drawPolygon(QPolygonF([QPointF(W - 2, 2), QPointF(W - 12, 2), QPointF(W - 2, 12)]))


class ColorWheel(QWidget):
    """Farbrad: Position = Farbton (Winkel) und Saettigung (Abstand). Doppelklick setzt zurueck."""
    changed = Signal(float, float)          # Farbton (Grad), Saettigung 0..100

    def __init__(self, size=132):
        super().__init__()
        self.setFixedSize(size, size)
        self.hue = 0.0
        self.sat = 0.0
        self._bg = None

    def set_value(self, hue: float, sat: float):
        self.hue, self.sat = hue % 360.0, min(max(sat, 0.0), 100.0)
        self.update()

    def _geom(self):
        c = QPointF(self.width() / 2, self.height() / 2)
        return c, min(self.width(), self.height()) / 2 - 5

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c, R = self._geom()
        cg = QConicalGradient(c, 0)
        for k in range(13):
            cg.setColorAt(k / 12.0, QColor.fromHsvF((k % 12) / 12.0, 1.0, 1.0))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(cg))
        p.drawEllipse(c, R, R)
        rg = QRadialGradient(c, R)
        rg.setColorAt(0.0, QColor(128, 128, 128, 255))
        rg.setColorAt(1.0, QColor(128, 128, 128, 0))
        p.setBrush(QBrush(rg))
        p.drawEllipse(c, R, R)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(20, 20, 20), 1.5))
        p.drawEllipse(c, R, R)
        a = math.radians(self.hue)
        d = R * self.sat / 100.0
        pt = QPointF(c.x() + d * math.cos(a), c.y() - d * math.sin(a))
        p.setPen(QPen(QColor(255, 255, 255), 2))
        p.setBrush(QColor(0, 0, 0, 60) if self.sat > 0 else QColor(255, 255, 255, 60))
        p.drawEllipse(pt, 6, 6)

    def _set_from(self, pos):
        c, R = self._geom()
        dx, dy = pos.x() - c.x(), -(pos.y() - c.y())
        sat = min(1.0, math.hypot(dx, dy) / R) * 100.0
        hue = math.degrees(math.atan2(dy, dx)) % 360.0 if sat > 0.5 else self.hue
        self.hue, self.sat = hue, sat
        self.update()
        self.changed.emit(self.hue, self.sat)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._set_from(e.position())

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.LeftButton:
            self._set_from(e.position())

    def mouseDoubleClickEvent(self, e):
        self.hue, self.sat = self.hue, 0.0
        self.update()
        self.changed.emit(self.hue, 0.0)


class CurveEditor(QWidget):
    """Tonkurve: Punkte setzen (Klick), ziehen, entfernen (Doppelklick/Rechtsklick). Kanal: RGB, Rot, Gruen, Blau."""
    changed = Signal(str, object)           # Schluessel ('curve', 'curve_r', ...), Punkteliste

    KEYS = {"RGB": ("curve", QColor(235, 235, 235)), "Rot": ("curve_r", QColor(255, 90, 90)),
            "Grün": ("curve_g", QColor(90, 220, 90)), "Blau": ("curve_b", QColor(100, 140, 255))}

    def __init__(self, hist=None):
        super().__init__()
        self.setFixedSize(300, 300)
        self.hist = hist
        self.channel = "RGB"
        self.curves = {k: [[0.0, 0.0], [1.0, 1.0]] for k, _ in self.KEYS.values()}
        self.drag = None

    def set_curves(self, s):
        self.curves = {k: [list(p) for p in getattr(s, k)] for k, _ in self.KEYS.values()}
        self.update()

    def set_channel(self, name):
        self.channel = name
        self.update()

    @property
    def pts(self):
        return self.curves[self.KEYS[self.channel][0]]

    def _m(self):
        return 10

    def _to_w(self, x, y):
        m = self._m()
        return m + x * (self.width() - 2 * m), self.height() - m - y * (self.height() - 2 * m)

    def _to_n(self, px, py):
        m = self._m()
        return (px - m) / (self.width() - 2 * m), (self.height() - m - py) / (self.height() - 2 * m)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(28, 28, 28))
        x0, y1 = self._to_w(0, 0)
        x1, y0 = self._to_w(1, 1)
        hb = self.hist.luma_bins() if self.hist is not None else None
        if hb is not None:
            top = float(np.percentile(hb, 99.5)) or 1.0
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 28))
            poly = QPolygonF([QPointF(x0, y1)] + [QPointF(x0 + (x1 - x0) * i / 255, y1 - min(1.0, hb[i] / top) * (y1 - y0))
                                                 for i in range(256)] + [QPointF(x1, y1)])
            p.drawPolygon(poly)
        p.setPen(QPen(QColor(65, 65, 65), 1))
        for k in range(5):
            p.drawLine(x0 + (x1 - x0) * k / 4, y0, x0 + (x1 - x0) * k / 4, y1)
            p.drawLine(x0, y0 + (y1 - y0) * k / 4, x1, y0 + (y1 - y0) * k / 4)
        p.setPen(QPen(QColor(90, 90, 90), 1, Qt.DashLine))
        p.drawLine(x0, y1, x1, y0)
        for name, (key, col) in self.KEYS.items():
            if name != self.channel and not grading.curve_is_identity(self.curves[key]):
                self._draw_curve(p, self.curves[key], QColor(col.red(), col.green(), col.blue(), 90), 1.2)
        col = self.KEYS[self.channel][1]
        self._draw_curve(p, self.pts, col, 2.0)
        p.setPen(QPen(QColor(20, 20, 20), 1))
        p.setBrush(col)
        for x, y in self.pts:
            wx, wy = self._to_w(x, y)
            p.drawEllipse(QPointF(wx, wy), 5, 5)

    def _draw_curve(self, p, pts, col, width):
        lut = grading.curve_lut(pts, 256)
        p.setPen(QPen(col, width))
        p.setBrush(Qt.NoBrush)
        last = None
        for i in range(256):
            w = QPointF(*self._to_w(i / 255.0, float(lut[i])))
            if last is not None:
                p.drawLine(last, w)
            last = w

    def _nearest(self, pos, tol=9):
        best, bi = tol, None
        for i, (x, y) in enumerate(self.pts):
            wx, wy = self._to_w(x, y)
            d = math.hypot(pos.x() - wx, pos.y() - wy)
            if d < best:
                best, bi = d, i
        return bi

    def _emit(self):
        self.changed.emit(self.KEYS[self.channel][0], [list(p) for p in self.pts])
        self.update()

    def mousePressEvent(self, e):
        i = self._nearest(e.position())
        if e.button() == Qt.RightButton:
            if i is not None and len(self.pts) > 2:
                del self.pts[i]
                self._emit()
            return
        if i is None:
            x, y = self._to_n(e.position().x(), e.position().y())
            x, y = min(max(x, 0.0), 1.0), min(max(y, 0.0), 1.0)
            if any(abs(px - x) < 0.02 for px, _ in self.pts):
                return
            self.pts.append([x, y])
            self.pts.sort()
            i = self.pts.index([x, y])
            self._emit()
        self.drag = i

    def mouseMoveEvent(self, e):
        if self.drag is None:
            return
        x, y = self._to_n(e.position().x(), e.position().y())
        y = min(max(y, 0.0), 1.0)
        i, pts = self.drag, self.pts
        lo = pts[i - 1][0] + 0.01 if i > 0 else 0.0
        hi = pts[i + 1][0] - 0.01 if i < len(pts) - 1 else 1.0
        if i == 0:
            x = min(max(x, 0.0), hi)
        elif i == len(pts) - 1:
            x = min(max(x, lo), 1.0)
        else:
            x = min(max(x, lo), hi)
        pts[i] = [x, y]
        self._emit()

    def mouseReleaseEvent(self, e):
        self.drag = None

    def mouseDoubleClickEvent(self, e):
        i = self._nearest(e.position())
        if i is not None and len(self.pts) > 2:
            del self.pts[i]
            self._emit()


class ExportDialog(QDialog):
    """Format, Qualitaet und Groesse (Resize) fuer den Export."""
    MODES = [("Originalgröße", None), ("Lange Kante (px)", "long"), ("Kurze Kante (px)", "short"),
             ("Breite (px)", "width"), ("Höhe (px)", "height"), ("Prozent", "percent"), ("In Rahmen B × H (px)", "fit")]

    def __init__(self, parent, qs, size):
        super().__init__(parent)
        self.setWindowTitle("Exportieren")
        self.size_px = size
        form = QFormLayout(self)
        self.fmt = QComboBox()
        self.fmt.addItems(["JPEG", "PNG", "TIFF"])
        self.quality = QSpinBox()
        self.quality.setRange(1, 100)
        self.mode = QComboBox()
        self.mode.addItems([m[0] for m in self.MODES])
        self.v1, self.v2 = QSpinBox(), QSpinBox()
        for sp in (self.v1, self.v2):
            sp.setRange(1, 100000)
        self.noup = QCheckBox("Nicht vergrößern")
        self.info = QLabel("")
        self.info.setStyleSheet("color:palette(mid)")
        row = QHBoxLayout()
        row.addWidget(self.v1)
        row.addWidget(QLabel("×"))
        row.addWidget(self.v2)
        self.preset = QComboBox()
        self.preset.addItems(["– eigene Einstellung –"] + [p[0] for p in self.PRESETS])
        self.preset.activated.connect(self._apply_preset)
        self.cs = QComboBox()
        self.cs.addItems(icc.SPACES)
        self.tpl = QLineEdit()
        self.tpl.setToolTip("Platzhalter: {name} {sim} {n} {date}")
        self.overwrite = QCheckBox("Vorhandene Dateien überschreiben")
        form.addRow("Export-Preset", self.preset)
        form.addRow("Format", self.fmt)
        form.addRow("JPEG-Qualität", self.quality)
        form.addRow("Größe", self.mode)
        form.addRow("Wert", row)
        form.addRow(self.noup)
        form.addRow("Farbraum", self.cs)
        form.addRow("Dateiname", self.tpl)
        form.addRow(self.overwrite)
        form.addRow(self.info)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)
        try:
            self.fmt.setCurrentText(qs.value("exp_fmt", "JPEG"))
            self.quality.setValue(int(qs.value("exp_q", 95)))
            self.mode.setCurrentIndex(int(qs.value("exp_mode", 0)))
            self.v1.setValue(int(qs.value("exp_v1", 2048)))
            self.v2.setValue(int(qs.value("exp_v2", 2048)))
            self.noup.setChecked(str(qs.value("exp_noup", "true")).lower() == "true")
            self.cs.setCurrentText(qs.value("exp_cs", "sRGB"))
            self.tpl.setText(qs.value("exp_tpl", naming.DEFAULT))
            self.overwrite.setChecked(str(qs.value("exp_ow", "false")).lower() == "true")
        except Exception:  # noqa: BLE001
            self.quality.setValue(95)
            self.noup.setChecked(True)
        self._qs = qs
        for w in (self.mode, self.v1, self.v2, self.noup):
            (w.currentIndexChanged if isinstance(w, QComboBox) else w.valueChanged if isinstance(w, QSpinBox)
             else w.toggled).connect(self._update)
        self.fmt.currentTextChanged.connect(lambda t: self.quality.setEnabled(t == "JPEG"))
        self.quality.setEnabled(self.fmt.currentText() == "JPEG")
        self._update()

    # Name, Format, Qualitaet, Groesse-Modus, Wert1, Wert2, Farbraum
    PRESETS = [("Web (2048 px, JPEG 85)", "JPEG", 85, 1, 2048, 2048, "sRGB"),
               ("Instagram 4:5 (1080 × 1350)", "JPEG", 90, 6, 1080, 1350, "sRGB"),
               ("Druck (Original, TIFF, Adobe RGB)", "TIFF", 95, 0, 2048, 2048, "Adobe RGB (1998)"),
               ("Archiv (Original, JPEG 98, Display P3)", "JPEG", 98, 0, 2048, 2048, "Display P3")]

    def _apply_preset(self, i):
        if i <= 0:
            return
        _n, fmt, q, mode, v1, v2, cs = self.PRESETS[i - 1]
        self.fmt.setCurrentText(fmt)
        self.quality.setValue(q)
        self.mode.setCurrentIndex(mode)
        self.v1.setValue(v1)
        self.v2.setValue(v2)
        self.cs.setCurrentText(cs)

    def options(self):
        kind = self.MODES[self.mode.currentIndex()][1]
        resize = None if kind is None else (("fit", self.v1.value(), self.v2.value()) if kind == "fit"
                                            else (kind, self.v1.value()))
        return dict(fmt={"JPEG": "jpg", "PNG": "png", "TIFF": "tif"}[self.fmt.currentText()],
                    quality=self.quality.value(), resize=resize, no_upscale=self.noup.isChecked(),
                    colorspace=self.cs.currentText(), template=self.tpl.text(), overwrite=self.overwrite.isChecked())

    def _update(self, *_):
        kind = self.MODES[self.mode.currentIndex()][1]
        self.v1.setEnabled(kind is not None)
        self.v2.setVisible(kind == "fit")
        ow, oh = self.size_px
        if ow:
            z = resize_zoom(ow, oh, self.options()["resize"])
            if self.noup.isChecked() and z > 1:
                z = 1.0
            self.info.setText(f"Aktuelles Bild: {ow} × {oh} px  →  {max(1, round(ow * z))} × {max(1, round(oh * z))} px")

    def accept(self):
        try:
            self._qs.setValue("exp_fmt", self.fmt.currentText())
            self._qs.setValue("exp_q", self.quality.value())
            self._qs.setValue("exp_mode", self.mode.currentIndex())
            self._qs.setValue("exp_v1", self.v1.value())
            self._qs.setValue("exp_v2", self.v2.value())
            self._qs.setValue("exp_noup", self.noup.isChecked())
            self._qs.setValue("exp_cs", self.cs.currentText())
            self._qs.setValue("exp_tpl", self.tpl.text())
            self._qs.setValue("exp_ow", self.overwrite.isChecked())
        except Exception:  # noqa: BLE001
            pass
        super().accept()


class CollapsibleBox(QGroupBox):
    """GroupBox, dessen Inhalt per Klick auf den Titel ein-/ausgeklappt wird. Eingeklappt: nur die Titelzeile, kein Rahmen."""
    toggled = Signal(bool)

    def __init__(self, title):
        super().__init__(title.replace("&&", "&").replace("&", "&&"))
        self._open = True
        self._base = self.title()
        self._margins = None

    def isChecked(self):
        return self._open

    def setChecked(self, on):
        self.collapse(not on)

    def collapse(self, collapsed=True):
        lay = self.layout()
        if lay is not None and self._margins is None:
            self._margins = lay.contentsMargins()
        self._open = not collapsed
        for w in self.findChildren(QWidget, options=Qt.FindDirectChildrenOnly):
            w.setVisible(self._open)
        self.setTitle(("▾ " if self._open else "▸ ") + self._base)
        self.setFlat(not self._open)
        self.setStyleSheet("" if self._open else "QGroupBox{border:none;margin:0;padding:0;}")
        if lay is not None:
            if self._open:
                lay.setContentsMargins(self._margins)
            else:
                lay.setContentsMargins(0, 0, 0, 0)
        self.setMaximumHeight(16777215 if self._open else self.fontMetrics().height() + 8)
        self.toggled.emit(self._open)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and e.position().y() <= self.fontMetrics().height() + 10:
            self.collapse(self._open)
            return
        super().mousePressEvent(e)


class MainWindow(QMainWindow):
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

    # ---- UI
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

    # ---- Regler-Bausteine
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

    # ---- Rückgängig / Wiederholen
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

    # ---- Auswahlmenüs mit Pfeiltasten durchschalten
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

    # ---- HSL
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

    # ---- Lokale Korrekturen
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

    # ---- Filmstreifen: Sterne / Papierkorb beim Überfahren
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

    # ---- Bewertung, Markierung, Filter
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

    # ---- Sidecar-Dateien (<Bild>.fujisim.json): Bearbeitung wandert mit dem Bild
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

    # ---- Einstellungen kopieren / einfügen / auf Auswahl anwenden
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

    # ---- Ansicht: Vorher/Nachher-Teilung, Clipping-Warnung, Farbschema, Hilfe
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

    # ---- Sitzung merken / wiederherstellen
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

    # ---- Einstellungen als Datei speichern / laden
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

    # ---- Dateien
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

    # ---- Auswahl: altes Bild freigeben, neues laden
    def on_select(self, item, _prev):
        if item is None:
            return
        self.save_edits()
        self.current = item.data(Qt.UserRole)
        if self.crop_mode:
            self.crop_mode = False
            self.crop_btn.blockSignals(True)
            self.crop_btn.setChecked(False)
            self.crop_btn.blockSignals(False)
        self.set_controls_enabled(True)
        self.refresh_controls(self.settings[self.current])
        self.session = None                      # Speicher des vorherigen Bildes freigeben
        self.render_serial += 1
        self.view.clear("Lade…")
        gc.collect()
        self.load_serial += 1
        self.worker.post_load(self.load_serial, self.current)
        self.load_t0 = time.perf_counter()
        self.load_cloud = raw_io.is_dataless(self.current)
        self.load_timer.start()
        self._tick_loading()

    def _tick_loading(self):
        if self.session is not None or not self.current:
            self.load_timer.stop()
            return
        secs = time.perf_counter() - self.load_t0
        what = "wird aus iCloud heruntergeladen" if self.load_cloud else "lädt"
        self.statusBar().showMessage(f"{os.path.basename(self.current)} {what}… {secs:.0f} s")
        self.view.message = f"{os.path.basename(self.current)}\n{what}… {secs:.0f} s"
        self.view.update()

    def on_loaded(self, serial, sess):
        if serial != self.load_serial:
            return                                # veraltet -> sess wird freigegeben
        self.session = sess
        self.load_timer.stop()
        self.sync_view(True)
        self.request_render(False)

    def on_full_ready(self, serial):
        if serial != self.load_serial or self.session is None:
            return
        self.sync_view(False)
        self.request_render(False)

    # ---- Geometrie (Zuschneiden, Drehen, Spiegeln)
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

    # ---- Rendern (Ausschnitt in Bildschirmaufloesung)
    def request_render(self, interactive: bool):
        if self.session is None or not self.current:
            return
        q = 1.0
        if interactive:
            q = float(np.clip(np.sqrt(0.09 / max(self.full_time, 0.01)), 0.4, 1.0))
            self.idle.start()
        zr, X0, Y0, cw, ch = self.view.request_params(q)
        s = self.settings[self.current].copy()
        if self.show_before:
            s = EditSettings(sim="Neutral", exposure=s.exposure, auto_exposure=s.auto_exposure,
                             wb_mode=s.wb_mode, wb_kelvin=s.wb_kelvin,
                             wb_gain_r=s.wb_gain_r, wb_gain_b=s.wb_gain_b,
                             **{k: getattr(s, k) for k in GEOMETRY_KEYS})
        s = self.view_settings(s)
        job = dict(load=self.load_serial, serial=self.render_serial + 1, session=self.session,
                   s=s, z=zr, X0=X0, Y0=Y0, cw=cw, ch=ch, meta=(zr, X0, Y0), q=q)
        if self.split and not self.show_before and not self.crop_mode:
            zz, left, _t, vw, _vh = self.view.vrect()
            sb = self.settings[self.current].copy()
            job["s_before"] = self.view_settings(EditSettings(
                sim="Neutral", exposure=sb.exposure, auto_exposure=sb.auto_exposure, wb_mode=sb.wb_mode,
                wb_kelvin=sb.wb_kelvin, wb_gain_r=sb.wb_gain_r, wb_gain_b=sb.wb_gain_b,
                **{k: getattr(sb, k) for k in GEOMETRY_KEYS}))
            job["cut"] = int(round((left + vw / 2) * zr)) - X0
        self.render_serial += 1
        self.worker.post_render(job)

    def on_rendered(self, load, serial, arr, meta, secs):
        if load != self.load_serial or serial != self.render_serial:
            return                                # veraltetes Ergebnis verwerfen
        q = meta[0] / max(self.view.eff_zoom(), 1e-9)
        self.full_time = 0.6 * self.full_time + 0.4 * secs / max(q * q, 0.1)
        shown = arr
        if self.clip_overlay:
            shown = np.array(arr)
            shown[arr.max(-1) >= 254] = (255, 0, 0)
            shown[arr.max(-1) <= 2] = (0, 90, 255)
        self.view.set_image(to_qimage(shown), meta)
        self.hist.set_image(arr)
        self.curve_ed.update()
        mb = (self.session.W * self.session.H) / 1e6 if self.session else 0
        info = "voll" if (self.session and self.session.has_full) else "Vorschau (volle Auflösung lädt…)"
        if self.session and self.session.gain_info:
            info += f" · {self.session.gain_info}"
        self.statusBar().showMessage(
            f"{os.path.basename(self.current)} · {mb:.0f} MP · Zoom {self.view.eff_zoom() * 100:.0f} % · "
            f"{secs * 1000:.0f} ms · {info}")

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

    # ---- Rezepte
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

    # ---- LUT / Presets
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

    # ---- Presets (speichern / ueberschreiben / loeschen)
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

    # ---- Apply to all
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

    # ---- Rendering
    # ---- Export
    def export(self, all_images: bool):
        if not self.current:
            return
        s0 = self.settings[self.current]
        size = (geometry.out_size(s0, self.session.W, self.session.H) if self.session is not None else (0, 0))
        dlg = ExportDialog(self, self.qs, size)
        if dlg.exec() != QDialog.Accepted:
            return
        opt = dlg.options()
        outdir = QFileDialog.getExistingDirectory(self, "Ausgabeordner")
        if not outdir:
            return
        paths = ([p for p in self.settings if not self.items[p].isHidden() and not is_trashed(p)] if all_images else [self.current])
        jobs = [(p, self.settings[p].copy()) for p in paths]
        task = ExportTask(self, jobs, outdir, opt)
        self.export_tasks.append(task)
        self.export_pending += 1
        self.export_total += len(jobs)
        self.export_bar.setMaximum(self.export_total)
        self.export_bar.setVisible(True)
        self.export_cancel_btn.setVisible(True)
        self.export_pool.start(task)
        self.statusBar().showMessage(f"Export eingereiht: {len(jobs)} Bild(er) · {len(self.export_tasks)} Auftrag/Aufträge in der Warteschlange", 6000)

    def on_export_progress(self, i, name):
        self.export_bar.setValue(min(self.export_finished + i, self.export_total))
        self.export_bar.setFormat(f"Export: {name}  (%v/%m)")

    def on_export_done(self, n, errors):
        self.export_finished += n
        self.export_errors += errors
        self.export_pending -= 1
        if self.export_pending <= 0:
            self.export_bar.setVisible(False)
            self.export_cancel_btn.setVisible(False)
            msg = f"{self.export_finished} Bild(er) exportiert."
            if self.export_errors:
                msg += "\n\nFehler:\n" + "\n".join(self.export_errors)
            self.export_total = self.export_finished = self.export_pending = 0
            self.export_errors = []
            self.export_tasks = []
            QMessageBox.information(self, "Export", msg)

    def cancel_exports(self):
        for t in self.export_tasks:
            t.cancel = True
        self.statusBar().showMessage("Export wird abgebrochen…", 4000)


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


def apply_theme(app, dark: bool):
    """Farbschema setzen und alle vorhandenen Widgets neu aufbauen (sonst behalten Stylesheet-Widgets die alten Farben)."""
    app.setStyle("Fusion")
    C = lambda d, l: QColor(*(d if dark else l))   # noqa: E731
    pal = QPalette()
    roles = {
        QPalette.Window: C((40, 40, 40), (240, 240, 240)), QPalette.WindowText: C((220, 220, 220), (30, 30, 30)),
        QPalette.Base: C((28, 28, 28), (255, 255, 255)), QPalette.AlternateBase: C((40, 40, 40), (245, 245, 245)),
        QPalette.Text: C((220, 220, 220), (30, 30, 30)), QPalette.Button: C((58, 58, 58), (226, 226, 226)),
        QPalette.ButtonText: C((225, 225, 225), (30, 30, 30)), QPalette.BrightText: QColor(255, 80, 80),
        QPalette.Light: C((85, 85, 85), (255, 255, 255)), QPalette.Midlight: C((70, 70, 70), (235, 235, 235)),
        QPalette.Mid: C((140, 140, 140), (120, 120, 120)), QPalette.Dark: C((25, 25, 25), (160, 160, 160)),
        QPalette.Shadow: C((0, 0, 0), (100, 100, 100)), QPalette.Highlight: QColor(45, 108, 223),
        QPalette.HighlightedText: QColor(255, 255, 255), QPalette.ToolTipBase: C((60, 60, 60), (255, 255, 220)),
        QPalette.ToolTipText: C((230, 230, 230), (20, 20, 20)), QPalette.PlaceholderText: C((140, 140, 140), (130, 130, 130)),
        QPalette.Link: C((110, 160, 255), (30, 90, 200)),
    }
    for role, col in roles.items():
        pal.setColor(role, col)
    dis = C((120, 120, 120), (150, 150, 150))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        pal.setColor(QPalette.Disabled, role, dis)
    app.setPalette(pal)
    app.setStyleSheet("")
    for w in app.allWidgets():
        w.setPalette(pal) if w.isWindow() else None
        st = w.style()
        st.unpolish(w)
        st.polish(w)
        w.update()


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
