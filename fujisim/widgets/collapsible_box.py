"""GroupBox, die sich per Klick auf den Titel ein-/ausklappt."""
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
