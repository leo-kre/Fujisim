"""Export-Dialog, Warteschlange (ein Thread, Aufträge nacheinander), Fortschritt, Abbruch."""
from __future__ import annotations

from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox, QProgressBar, QPushButton

from ..core.stages import geometry
from .widgets.export_dialog import ExportDialog
from .workers import ExportTask, Signals


class Exporter:
    def __init__(self, win):
        self.win = win
        self.sig = Signals()
        self.pool = QThreadPool()
        self.pool.setMaxThreadCount(1)
        self.tasks: list = []
        self.total = self.finished = self.pending = 0
        self.errors: list = []
        self.bar = QProgressBar()
        self.bar.setFixedWidth(260)
        self.bar.setVisible(False)
        self.cancel_btn = QPushButton("Export abbrechen")
        self.cancel_btn.setVisible(False)
        self.cancel_btn.clicked.connect(self.cancel)
        win.statusBar().addPermanentWidget(self.bar)
        win.statusBar().addPermanentWidget(self.cancel_btn)
        self.sig.export_progress.connect(self.on_progress)
        self.sig.export_done.connect(self.on_done)

    def export(self, all_images: bool) -> None:
        w = self.win
        if not w.doc.current:
            return
        s0 = w.doc.cur
        size = geometry.out_size(s0, w.session.W, w.session.H) if w.session is not None else (0, 0)
        dlg = ExportDialog(w, w.qs, size)
        if dlg.exec() != QDialog.Accepted:
            return
        opt = dlg.options()
        outdir = QFileDialog.getExistingDirectory(w, "Ausgabeordner")
        if not outdir:
            return
        paths = w.library.visible_paths() if all_images else [w.doc.current]
        jobs = [(p, w.doc.settings[p].copy()) for p in paths]
        task = ExportTask(self.sig, jobs, outdir, opt)
        self.tasks.append(task)
        self.pending += 1
        self.total += len(jobs)
        self.bar.setMaximum(self.total)
        self.bar.setVisible(True)
        self.cancel_btn.setVisible(True)
        self.pool.start(task)
        w.statusBar().showMessage(f"Export eingereiht: {len(jobs)} Bild(er) · {len(self.tasks)} Auftrag/Aufträge in der Warteschlange", 6000)

    def on_progress(self, i, name) -> None:
        self.bar.setValue(min(self.finished + i, self.total))
        self.bar.setFormat(f"Export: {name}  (%v/%m)")

    def on_done(self, n, errors) -> None:
        self.finished += n
        self.errors += errors
        self.pending -= 1
        if self.pending <= 0:
            self.bar.setVisible(False)
            self.cancel_btn.setVisible(False)
            msg = f"{self.finished} Bild(er) exportiert."
            if self.errors:
                msg += "\n\nFehler:\n" + "\n".join(self.errors)
            self.total = self.finished = self.pending = 0
            self.errors, self.tasks = [], []
            QMessageBox.information(self.win, "Export", msg)

    def cancel(self) -> None:
        for t in self.tasks:
            t.cancel = True
        self.win.statusBar().showMessage("Export wird abgebrochen…", 4000)

    def shutdown(self) -> None:
        for t in self.tasks:
            t.cancel = True
        self.pool.waitForDone(3000)
