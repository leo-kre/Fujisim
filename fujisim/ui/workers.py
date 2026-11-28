"""Hintergrund-Threads: Laden/Rendern (Worker), Vorschau-Thumbnails (ThumbWorker), Export (ExportTask)."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
import numpy as np
from PySide6.QtCore import QBuffer, QObject, QSize, QRunnable, Qt, QThread, Signal
from PySide6.QtGui import QColorSpace, QImage, QImageReader
from ..core import raw_io
from ..core.session import ImageSession
from ..files import naming
from ..files.export import export_file
from .widgets.filmstrip import THUMB_H, THUMB_W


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
    rendered = Signal(int, int, object, object, float)   # load_serial, render_serial, uint8, meta, secs
    failed = Signal(str)

    def __init__(self):
        super().__init__()
        self.cond = threading.Condition()
        self.load_req = None      # (serial, path)
        self.render_req = None    # dict
        self.current_load = 0
        self.quit_flag = False

    def post_load(self, serial, path):
        with self.cond:
            self.current_load = serial
            self.load_req = (serial, path)
            self.render_req = None
            self.cond.notify()

    def post_render(self, job):
        with self.cond:
            self.render_req = job
            self.cond.notify()

    def stop(self):
        with self.cond:
            self.quit_flag = True
            self.load_req = self.render_req = None
            self.current_load = -1
            self.cond.notify()
        if not self.wait(1500):          # steckt in einem langen Dekodier-/Lesevorgang
            self.terminate()
            self.wait(1500)

    def run(self):
        while True:
            with self.cond:
                while not (self.load_req or self.render_req or self.quit_flag):
                    self.cond.wait()
                if self.quit_flag:
                    return
                if self.load_req:
                    kind, item, self.load_req = "load", self.load_req, None
                else:
                    kind, item, self.render_req = "render", self.render_req, None
            try:
                if kind == "load":
                    serial, path = item
                    sess = ImageSession.open_fast(path)
                    if serial == self.current_load:
                        self.loaded.emit(serial, sess)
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
            except Exception as exc:  # noqa: BLE001
                self.failed.emit(f"{type(exc).__name__}: {exc}")
            finally:
                item = sess = out = None   # keine Referenz auf das letzte Bild festhalten

class FullLoader(QThread):
    """Entwickelt die volle Aufloesung in EINEM EIGENEN Thread: Rendern/Zoomen bleibt waehrenddessen fluessig
    (der Render-Worker nutzt solange die halbe Aufloesung). Erst ein schnelles Vollbild-Zwischenbild, dann die echte
    Entwicklung; danach werden Nachbarbilder in den Platten-Cache vorgeladen."""
    draft_ready = Signal(int)                   # load_serial
    full_ready = Signal(int)                    # load_serial
    failed = Signal(str)

    def __init__(self):
        super().__init__()
        self.cond = threading.Condition()
        self.req = None                         # (serial, session, [Nachbarpfade])
        self.latest = 0
        self.quit_flag = False

    def post(self, serial: int, sess, prefetch=()) -> None:
        with self.cond:
            self.latest = serial
            self.req = (serial, sess, list(prefetch))
            self.cond.notify()

    def invalidate(self, serial: int) -> None:
        """Neues Bild gewaehlt: laufende Arbeit am alten Bild ist nicht mehr gefragt."""
        with self.cond:
            self.latest = serial
            self.req = None

    def stop(self) -> None:
        with self.cond:
            self.quit_flag = True
            self.req = None
            self.cond.notify()
        if not self.wait(1500):
            self.terminate()
            self.wait(1500)

    def _superseded(self, serial: int) -> bool:
        return self.quit_flag or self.latest != serial

    def run(self):
        while True:
            with self.cond:
                while self.req is None and not self.quit_flag:
                    self.cond.wait()
                if self.quit_flag:
                    return
                serial, sess, prefetch = self.req
                self.req = None
            try:
                if raw_io.is_raw(sess.path) and not raw_io.is_cached(sess.path):
                    sess.load_draft()
                    if self._superseded(serial):
                        continue
                    self.draft_ready.emit(serial)
                sess.load_full(background=True)
                if self._superseded(serial):
                    continue
                self.full_ready.emit(serial)
                for p in prefetch:                       # Nachbarbilder vorentwickeln (nur in den Cache)
                    if self.quit_flag or self.req is not None or self.latest != serial:
                        break
                    if raw_io.is_raw(p):
                        raw_io.decode_background(p, True)
                        raw_io.decode_background(p, False)
            except Exception as exc:  # noqa: BLE001
                self.failed.emit(f"{type(exc).__name__}: {exc}")
            finally:
                sess = None


class ThumbWorker(QThread):
    """Liest nur die eingebetteten JPEG-Vorschauen (billig). Haelt keine Bilddaten."""
    thumb = Signal(str, object)

    def __init__(self, paths):
        super().__init__()
        self.paths = paths

    def run(self):
        want = QSize(THUMB_W * 2, THUMB_H * 2)
        for p in self.paths:
            if self.isInterruptionRequested():
                return
            rd = None
            buf = None
            if raw_io.is_raw(p):
                data = raw_io.thumb_bytes(p)
                if not data:
                    continue
                buf = QBuffer()
                buf.setData(data)
                buf.open(QBuffer.ReadOnly)
                rd = QImageReader(buf)
            else:                      # normale Bilder: Qt skaliert beim Dekodieren (kein Voll-Decode ueber PIL)
                rd = QImageReader(p)
            rd.setAutoTransform(True)
            sz = rd.size()
            if sz.isValid() and (sz.width() > want.width() or sz.height() > want.height()):
                rd.setScaledSize(sz.scaled(want, Qt.KeepAspectRatio))
            img = rd.read()
            if not img.isNull():
                self.thumb.emit(p, img.scaled(want, Qt.KeepAspectRatio, Qt.SmoothTransformation))

class ExportTask(QRunnable):
    """Ein Exportauftrag. Mehrere Auftraege laufen nacheinander (Warteschlange des Thread-Pools)."""

    def __init__(self, sig, jobs, outdir, opt):
        super().__init__()
        self.sig, self.jobs, self.outdir, self.opt = sig, jobs, outdir, opt
        self.cancel = False

    def run(self):
        errors = []
        o = self.opt
        done = 0
        for i, (path, s) in enumerate(self.jobs, 1):
            if self.cancel:
                break
            done = i - 1
            self.sig.export_progress.emit(i - 1, os.path.basename(path))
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
            self.sig.export_progress.emit(i, os.path.basename(path))
        self.sig.export_done.emit(done, errors)

class Signals(QObject):
    export_progress = Signal(int, str)
    export_done = Signal(int, list)


class CloudFetcher(QThread):
    """Laedt nur in iCloud liegende Dateien im Hintergrund herunter (macOS `brctl download`, sonst Lesen), damit sie
    schon lokal sind, wenn man sie auswaehlt. Hoechstens WINDOW Downloads gleichzeitig; Auswahl hat Vorrang (`bump`)."""
    ready = Signal(str)                  # Datei ist jetzt lokal
    WINDOW = 4
    TIMEOUT = 1800                       # s je Datei, danach aufgeben

    def __init__(self):
        super().__init__()
        self.cond = threading.Condition()
        self.queue: list[str] = []
        self.quit_flag = False

    def request(self, paths) -> None:
        with self.cond:
            self.queue += [p for p in paths if p not in self.queue]
            self.cond.notify()

    def bump(self, path: str) -> None:
        with self.cond:
            if path in self.queue:
                self.queue.remove(path)
                self.queue.insert(0, path)
                self.cond.notify()

    def stop(self) -> None:
        with self.cond:
            self.quit_flag = True
            self.queue.clear()
            self.cond.notify()
        self.wait(2000)

    @staticmethod
    def _trigger(path: str) -> None:
        import subprocess
        try:
            subprocess.run(["brctl", "download", path], check=False, timeout=20,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            try:                         # Fallback: Lesen loest den Download aus
                with open(path, "rb") as fh:
                    fh.read(1)
            except OSError:
                pass

    def run(self):
        active: dict[str, float] = {}    # Pfad -> Startzeit
        while True:
            with self.cond:
                while not self.quit_flag and not self.queue and not active:
                    self.cond.wait()
                if self.quit_flag:
                    return
                starts = []
                while self.queue and len(active) + len(starts) < self.WINDOW:
                    starts.append(self.queue.pop(0))
            now = time.monotonic()
            for p in starts:
                if raw_io.is_dataless(p):
                    self._trigger(p)
                    active[p] = now
                else:
                    self.ready.emit(p)
            for p, t0 in list(active.items()):
                if not raw_io.is_dataless(p):
                    del active[p]
                    self.ready.emit(p)
                elif now - t0 > self.TIMEOUT or not os.path.exists(p):
                    del active[p]
            with self.cond:
                if not self.quit_flag:
                    self.cond.wait(0.7 if active else 0.0)
