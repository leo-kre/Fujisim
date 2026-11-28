"""Programmstart: sRGB-Framebuffer, Theme, Fenster, Bilder aus der Kommandozeile oder letzte Sitzung."""
from __future__ import annotations

import os
import sys
import threading


def _warm_up() -> None:
    """numba-Kernel und scipy im Hintergrund vorladen, damit das erste Rendern nicht stockt."""
    try:
        import numpy as np

        from ..core.pipeline import Ctx, process_region
        from ..core.settings import EditSettings
        lin = np.full((48, 48, 3), 0.1, np.float32)
        ctx = Ctx(1.0, 48, 48, 0, 0)
        process_region(lin, EditSettings(sim="Neutral", clarity=1.0, grain_effect="Weak"), ctx)
        process_region(lin, EditSettings(sim="Neutral", oldlens_blur=0.5, oldlens_swirl=0.5), ctx)      # Kernel des Alten Objektivs
        from ..core.stages import grading
        grading.curve_lut([[0, 0], [0.5, 0.6], [1, 1]])
    except Exception:  # noqa: BLE001
        pass


def _setup_debug():
    """Diagnose (FUJISIM_DEBUG=/pfad/log): Thread-Stacktraces + UI-Stall-Messung."""
    import faulthandler
    import time

    from PySide6.QtCore import QTimer
    log = open(os.environ["FUJISIM_DEBUG"], "w")
    faulthandler.dump_traceback_later(6, repeat=True, file=log)
    last = [time.perf_counter()]

    def beat():                          # UI-Thread-Stalls > 250 ms protokollieren
        now = time.perf_counter()
        if now - last[0] > 0.25:
            log.write(f"UI-STALL {1000 * (now - last[0]):.0f} ms bei t={now:.1f}\n")
            log.flush()
        last[0] = now
    hb = QTimer()
    hb.timeout.connect(beat)
    hb.start(50)
    globals()["_hb"] = hb


def main():
    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QSurfaceFormat
    from PySide6.QtWidgets import QApplication

    from ..files import presets
    from .theme import apply_theme
    from .window import MainWindow

    # Ohne dies rendert macOS den Framebuffer im (meist weiteren) Monitor-Farbraum (z.B. Display P3)
    # statt ihn von sRGB umzurechnen -> Editor-Vorschau wirkt deutlich satter als der exportierte sRGB-JPEG.
    fmt = QSurfaceFormat()
    fmt.setColorSpace(QSurfaceFormat.ColorSpace.sRGBColorSpace)
    QSurfaceFormat.setDefaultFormat(fmt)
    app = QApplication(sys.argv)
    if os.environ.get("FUJISIM_DEBUG"):
        _setup_debug()
    presets.install_defaults()
    apply_theme(app, str(QSettings("FujiSim", "FujiSim").value("dark", "true")).lower() == "true")
    win = MainWindow()
    app.aboutToQuit.connect(win.shutdown)
    win.show()
    threading.Thread(target=_warm_up, daemon=True).start()
    if len(sys.argv) > 1:
        win.library.add_paths(sys.argv[1:])
    else:
        win.library.restore_session()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
