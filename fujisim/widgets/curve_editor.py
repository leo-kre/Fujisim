"""Tonkurven-Editor (RGB + Einzelkanaele)."""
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
