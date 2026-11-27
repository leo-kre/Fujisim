"""MainWindow-Mixin: Bildauswahl, Laden, Render-Anfragen (debounced, adaptive Qualitaet)."""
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

from ..widgets.workers import to_qimage


class RenderMixin:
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
