"""Farbschema und Stylesheet (hell/dunkel) - schlicht, flach, ein Akzent. Alle Farben sind Tokens in TOKENS."""
from __future__ import annotations

from PySide6.QtGui import QColor, QPalette

TOKENS = {
    "dark": dict(bg0="#141518", bg1="#1b1c20", bg2="#24262b", bg3="#2e3037", line="#33353c", text="#d9dade",
                 dim="#8c8e96", accent="#5b93ff", accent_text="#ffffff", warn="#ff6a5f"),
    "light": dict(bg0="#ececee", bg1="#f6f6f7", bg2="#ffffff", bg3="#e6e6e9", line="#d4d4d9", text="#1d1e22",
                  dim="#6c6e77", accent="#2f6fe0", accent_text="#ffffff", warn="#d23b30"),
}

_QSS = """
* {{ font-size: 12px; }}
QMainWindow, QDialog {{ background: {bg0}; }}
QWidget#panel, QWidget#leftpane {{ background: {bg1}; }}
QToolBar {{ background: {bg1}; border: none; border-bottom: 1px solid {line}; padding: 3px 8px; spacing: 6px; }}
QToolBar QToolButton {{ background: transparent; color: {text}; border: none; border-radius: 4px; padding: 4px 8px; }}
QToolBar QToolButton:hover {{ background: {bg3}; }}
QLabel#wordmark {{ color: {text}; font-size: 14px; font-weight: 600; letter-spacing: 1px; padding-right: 10px; }}
QLabel#dim, QLabel#note {{ color: {dim}; }}
QPushButton, QComboBox {{ background: {bg2}; color: {text}; border: 1px solid {line}; border-radius: 4px; padding: 4px 8px; }}
QPushButton:hover, QComboBox:hover {{ background: {bg3}; }}
QPushButton:checked {{ background: {accent}; color: {accent_text}; border-color: {accent}; }}
QPushButton:disabled, QComboBox:disabled {{ color: {dim}; background: {bg1}; }}
QPushButton#primary {{ background: {accent}; color: {accent_text}; border-color: {accent}; font-weight: 600; padding: 6px 10px; }}
QPushButton#chip {{ border-radius: 10px; padding: 2px 9px; }}
QComboBox::drop-down {{ border: none; width: 18px; }}
QComboBox QAbstractItemView {{ background: {bg2}; color: {text}; selection-background-color: {accent}; border: 1px solid {line}; }}
QLineEdit, QPlainTextEdit, QSpinBox {{ background: {bg2}; color: {text}; border: 1px solid {line}; border-radius: 4px; padding: 3px 6px; }}
QCheckBox {{ color: {text}; spacing: 6px; }}
QSlider {{ min-height: 18px; }}
QSlider::groove:horizontal {{ border: 0; height: 4px; background: {bg3}; margin: 0; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ border: 0; background: {dim}; height: 4px; border-radius: 2px; }}
QSlider::add-page:horizontal {{ border: 0; background: {bg3}; height: 4px; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {text}; border: 0; width: 12px; height: 12px; margin: -4px 0; border-radius: 6px; }}
QSlider::handle:horizontal:hover {{ background: {accent}; }}
QSlider::handle:horizontal:disabled {{ background: {dim}; }}
QTabBar::tab {{ background: transparent; color: {dim}; padding: 7px 5px; border: none; border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: {text}; border-bottom: 2px solid {accent}; }}
QTabBar::tab:hover {{ color: {text}; }}
QTabBar {{ border-bottom: 1px solid {line}; }}
QScrollArea {{ border: none; background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 9px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {bg3}; border-radius: 4px; min-height: 24px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 9px; }}
QScrollBar::handle:horizontal {{ background: {bg3}; border-radius: 4px; min-width: 24px; }}
QListWidget {{ background: {bg0}; border: none; outline: none; }}
QListWidget#masks {{ background: {bg2}; border: 1px solid {line}; border-radius: 4px; }}
QListWidget#masks::item:selected {{ background: {accent}; color: {accent_text}; }}
QStatusBar {{ background: {bg1}; color: {dim}; border-top: 1px solid {line}; }}
QProgressBar {{ background: {bg2}; border: 1px solid {line}; border-radius: 4px; text-align: center; color: {text}; }}
QProgressBar::chunk {{ background: {accent}; border-radius: 3px; }}
QSplitter::handle {{ background: {line}; }}
QToolTip {{ background: {bg2}; color: {text}; border: 1px solid {line}; padding: 4px; }}
QLabel#sectionhead {{ color: {dim}; font-size: 10px; font-weight: 600; letter-spacing: 1px; }}
QLineEdit#valedit {{ background: transparent; border: 1px solid transparent; color: {dim}; padding: 1px 2px; }}
QLineEdit#valedit:hover {{ border-color: {line}; }}
QLineEdit#valedit:focus {{ background: {bg2}; border-color: {accent}; color: {text}; }}
QFrame#sectionline {{ background: {line}; max-height: 1px; min-height: 1px; border: none; }}
"""


def tokens(dark: bool) -> dict:
    return TOKENS["dark" if dark else "light"]


def apply_theme(app, dark: bool) -> None:
    """Fusion + Palette + Stylesheet; ein einziger setStyleSheet-Aufruf (Qt poliert alle Widgets selbst neu)."""
    t = tokens(dark)
    app.setStyle("Fusion")
    pal = QPalette()
    q = QColor
    for role, col in {
        QPalette.Window: t["bg0"], QPalette.WindowText: t["text"], QPalette.Base: t["bg2"], QPalette.AlternateBase: t["bg1"],
        QPalette.Text: t["text"], QPalette.Button: t["bg2"], QPalette.ButtonText: t["text"], QPalette.Mid: t["dim"],
        QPalette.Highlight: t["accent"], QPalette.HighlightedText: t["accent_text"], QPalette.ToolTipBase: t["bg2"],
        QPalette.ToolTipText: t["text"], QPalette.PlaceholderText: t["dim"], QPalette.Link: t["accent"],
        QPalette.Light: t["bg3"], QPalette.Midlight: t["bg3"], QPalette.Dark: t["bg0"], QPalette.Shadow: "#000000",
        QPalette.BrightText: t["warn"],
    }.items():
        pal.setColor(role, q(col))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        pal.setColor(QPalette.Disabled, role, q(t["dim"]))
    app.setPalette(pal)
    app.setStyleSheet(_QSS.format(**t))
