"""Bildauswahl, Laden und Render-Anfragen (entprellt, adaptive Vorschauqualität) + Vorher-Ansicht."""
from __future__ import annotations

import os
import time

import numpy as np
from PySide6.QtCore import QObject, Qt, QTimer

from ..core import raw_io
from . import document as docops
from .workers import FullLoader, Worker, to_qimage


class RenderController(QObject):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.session = None                      # das EINZIGE gehaltene Bild
        self.load_serial = 0
        self.render_serial = 0
        self.full_time = 0.12                    # geschätzte Renderzeit bei voller Qualität (s)
        self.show_before = False
        self.no_effects = False
        self.load_t0 = 0.0
        self.load_cloud = False

        self.worker = Worker()
        self.worker.loaded.connect(self.on_loaded)
        self.full = FullLoader()
        self.full.draft_ready.connect(self.on_full_ready)
        self.full.full_ready.connect(self.on_full_ready)
        self.full.failed.connect(lambda m: win.statusBar().showMessage(f"Fehler: {m}", 10000))
        self.full.start()
        self.worker.rendered.connect(self.on_rendered)
        self.worker.failed.connect(lambda m: win.statusBar().showMessage(f"Fehler: {m}", 10000))
        self.worker.start()

        self.load_timer = QTimer(self)
        self.load_timer.setInterval(500)
        self.load_timer.timeout.connect(self._tick_loading)
        self.idle = QTimer(self)                 # nach Interaktion: Endqualität rendern
        self.idle.setSingleShot(True)
        self.idle.setInterval(170)
        self.idle.timeout.connect(lambda: self.request(False))

    # ---- Bildwechsel
    def select(self, item, _prev=None) -> None:
        if item is None:
            return
        w = self.win
        w.library.save()
        w.doc.current = item.data(Qt.UserRole)
        if w.ed.crop_mode:
            w.ed.crop_mode = False
            w.ed.sync_crop_button()
        w.set_controls_enabled(True)
        w.ed.refresh_controls(w.doc.cur)
        self.start_load(w.doc.current)

    def start_load(self, path: str) -> None:
        self.session = None                      # Speicher des vorherigen Bildes freigeben
        self.render_serial += 1
        self.win.view.clear("Lade…")
        self.load_serial += 1
        self.full.invalidate(self.load_serial)
        self.worker.post_load(self.load_serial, path)
        self.load_t0 = time.perf_counter()
        self.load_cloud = raw_io.is_dataless(path)
        if self.load_cloud:
            self.win.library.cloud.bump(path)
        self.load_timer.start()
        self._tick_loading()

    def clear(self, message: str) -> None:
        self.session = None
        self.render_serial += 1
        self.load_serial += 1
        self.full.invalidate(self.load_serial)
        self.win.view.clear(message)

    def _tick_loading(self) -> None:
        cur = self.win.doc.current
        if self.session is not None or not cur:
            self.load_timer.stop()
            return
        secs = time.perf_counter() - self.load_t0
        what = "wird aus iCloud heruntergeladen" if self.load_cloud else "lädt"
        self.win.statusBar().showMessage(f"{os.path.basename(cur)} {what}… {secs:.0f} s")
        self.win.view.message = f"{os.path.basename(cur)}\n{what}… {secs:.0f} s"
        self.win.view.update()

    def on_loaded(self, serial, sess) -> None:
        if serial != self.load_serial:
            return                                # veraltet -> sess wird freigegeben
        self.session = sess
        self.load_timer.stop()
        self.full.post(serial, sess, self.win.library.neighbors(sess.path))
        self.win.ed.sync_view(True)
        self.request(False)

    def on_full_ready(self, serial) -> None:
        if serial != self.load_serial or self.session is None:
            return
        self.win.ed.sync_view(False)
        self.request(False)

    # ---- Vorher
    def set_before(self, on: bool) -> None:
        if on == self.show_before:
            return
        self.show_before = on
        self._update_badge()
        self.request(False)

    def set_no_effects(self, on: bool) -> None:
        if on == self.no_effects:
            return
        self.no_effects = on
        self._update_badge()
        self.request(False)

    def _update_badge(self) -> None:
        self.win.view.badge = "VORHER" if self.show_before else ("OHNE EFFEKTE" if self.no_effects else "")
        self.win.view.update()

    # ---- Rendern
    def request(self, interactive: bool) -> None:
        w = self.win
        if self.session is None or not w.doc.current:
            return
        q = 1.0
        if interactive:
            q = float(np.clip(np.sqrt(0.09 / max(self.full_time, 0.01)), 0.4, 1.0))
            self.idle.start()
        zr, X0, Y0, cw, ch = w.view.request_params(q)
        cur = w.doc.cur
        if self.show_before:
            s = docops.before_settings(cur)
        else:
            s = docops.without_effects(cur) if self.no_effects else cur.copy()
        s = w.ed.view_settings(s)
        job = dict(load=self.load_serial, serial=self.render_serial + 1, session=self.session,
                   s=s, z=zr, X0=X0, Y0=Y0, cw=cw, ch=ch, meta=(zr, X0, Y0), q=q)
        if w.ed.split and not self.show_before and not w.ed.crop_mode:
            _zz, left, _t, vw, _vh = w.view.vrect()
            job["s_before"] = w.ed.view_settings(docops.before_settings(cur))
            job["cut"] = int(round((left + vw / 2) * zr)) - X0
        self.render_serial += 1
        self.worker.post_render(job)

    def on_rendered(self, load, serial, arr, meta, secs) -> None:
        w = self.win
        if load != self.load_serial or serial != self.render_serial:
            return                                # veraltetes Ergebnis verwerfen
        q = meta[0] / max(w.view.eff_zoom(), 1e-9)
        self.full_time = 0.6 * self.full_time + 0.4 * secs / max(q * q, 0.1)
        shown = arr
        if w.ed.clip_overlay:
            shown = np.array(arr)
            shown[arr.max(-1) >= 254] = (255, 0, 0)
            shown[arr.max(-1) <= 2] = (0, 90, 255)
        w.view.set_image(to_qimage(shown), meta)
        w.hist.set_image(arr)
        if w.ed.panel.curve_ed is not None:
            w.ed.panel.curve_ed.update()
        sess = self.session
        mb = (sess.W * sess.H) / 1e6 if sess else 0
        info = "voll" if (sess and sess.has_full) else "Vorschau (volle Auflösung lädt…)"
        if sess and sess.gain_info:
            info += f" · {sess.gain_info}"
        w.statusBar().showMessage(
            f"{os.path.basename(w.doc.current)} · {mb:.0f} MP · Zoom {w.view.eff_zoom() * 100:.0f} % · "
            f"{secs * 1000:.0f} ms · {info}")
