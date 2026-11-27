"""RGB- + Luma-Histogramm des angezeigten Bildes."""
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
