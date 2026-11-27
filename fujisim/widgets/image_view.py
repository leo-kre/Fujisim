"""Bildanzeige mit Zoom/Pan, Zuschnitt-, Masken- und Retusche-Overlay."""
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
