"""MainWindow-Mixin: Export-Dialog, Export-Warteschlange, Fortschritt."""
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

from ..widgets.export_dialog import ExportDialog
from ..widgets.workers import ExportTask
from ..widgets.thumb_delegate import is_trashed


class ExportMixin:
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
