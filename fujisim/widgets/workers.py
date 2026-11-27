"""Hintergrund-Threads: Laden/Rendern (Worker), Vorschau-Thumbnails (ThumbWorker), Export (ExportTask)."""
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

from .thumb_delegate import THUMB_W, THUMB_H


def to_qimage(arr: np.ndarray) -> QImage:
    arr = np.ascontiguousarray(arr)
    h, w, _ = arr.shape
    img = QImage(arr.data, w, h, 3 * w, QImage.Format_RGB888).copy()
    img.setColorSpace(QColorSpace(QColorSpace.NamedColorSpace.SRgb))
    return img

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
