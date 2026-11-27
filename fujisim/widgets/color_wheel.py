"""Farbrad fuer Color Grading (Farbton/Saettigung per Position)."""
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
