"""Farbschema (hell/dunkel). Eigenes Modul, damit sowohl gui.py (main) als auch
editing_mixin.py (toggle_theme) es importieren koennen, ohne einen Zirkelimport zu riskieren."""
from __future__ import annotations

from PySide6.QtGui import QColor, QPalette


def apply_theme(app, dark: bool):
    """Farbschema setzen und alle vorhandenen Widgets neu aufbauen (sonst behalten Stylesheet-Widgets die alten Farben)."""
    app.setStyle("Fusion")
    C = lambda d, l: QColor(*(d if dark else l))   # noqa: E731
    pal = QPalette()
    roles = {
        QPalette.Window: C((40, 40, 40), (240, 240, 240)), QPalette.WindowText: C((220, 220, 220), (30, 30, 30)),
        QPalette.Base: C((28, 28, 28), (255, 255, 255)), QPalette.AlternateBase: C((40, 40, 40), (245, 245, 245)),
        QPalette.Text: C((220, 220, 220), (30, 30, 30)), QPalette.Button: C((58, 58, 58), (226, 226, 226)),
        QPalette.ButtonText: C((225, 225, 225), (30, 30, 30)), QPalette.BrightText: QColor(255, 80, 80),
        QPalette.Light: C((85, 85, 85), (255, 255, 255)), QPalette.Midlight: C((70, 70, 70), (235, 235, 235)),
        QPalette.Mid: C((140, 140, 140), (120, 120, 120)), QPalette.Dark: C((25, 25, 25), (160, 160, 160)),
        QPalette.Shadow: C((0, 0, 0), (100, 100, 100)), QPalette.Highlight: QColor(45, 108, 223),
        QPalette.HighlightedText: QColor(255, 255, 255), QPalette.ToolTipBase: C((60, 60, 60), (255, 255, 220)),
        QPalette.ToolTipText: C((230, 230, 230), (20, 20, 20)), QPalette.PlaceholderText: C((140, 140, 140), (130, 130, 130)),
        QPalette.Link: C((110, 160, 255), (30, 90, 200)),
    }
    for role, col in roles.items():
        pal.setColor(role, col)
    dis = C((120, 120, 120), (150, 150, 150))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        pal.setColor(QPalette.Disabled, role, dis)
    app.setPalette(pal)
    app.setStyleSheet("")
    for w in app.allWidgets():
        w.setPalette(pal) if w.isWindow() else None
        st = w.style()
        st.unpolish(w)
        st.polish(w)
        w.update()
