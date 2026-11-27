"""Filmstreifen-Kachel: Miniaturgroesse, Papierkorb-Erkennung, Delegate fuer die Liste."""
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

THUMB_W, THUMB_H = 200, 134      # Rahmen der Filmstreifen-Vorschau (Hoch- und Querformat passen hinein)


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
