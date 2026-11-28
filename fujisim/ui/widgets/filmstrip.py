"""Filmstreifen-Kachel: Miniaturgroesse, Papierkorb-Erkennung, Delegate fuer die Liste."""
from __future__ import annotations

from pathlib import Path
from PySide6.QtCore import QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QPen, QColor, QIcon, QPainter, QPalette
from PySide6.QtWidgets import QListWidget, QStyle, QStyledItemDelegate

THUMB_W, THUMB_H = 150, 100      # Rahmen der Filmstreifen-Vorschau (Hoch- und Querformat passen hinein)


TRASH_DIR = "_TRASH"

def is_trashed(path) -> bool:
    return Path(path).parent.name == TRASH_DIR

class ThumbDelegate(QStyledItemDelegate):
    """Filmstreifen-Kachel: nur die Vorschau; unter dem Mauszeiger erscheinen unten 5 Sterne und ein Papierkorb."""
    STAR_W = 21

    def __init__(self, view, meta: dict):
        super().__init__(view)
        self.meta = meta                 # {Pfad: {rating, flag}} - dasselbe dict wie im Dokument
        self.hover = None            # (Zeile, Sternindex 0..5 oder -1, ueber Papierkorb)

    @staticmethod
    def thumb_rect(r):
        return r.adjusted(6, 6, -6, -6)

    def bar_rect(self, r):
        t = self.thumb_rect(r)
        return QRect(t.left(), t.bottom() - 25, t.width(), 25)

    def star_rects(self, r):
        b = self.bar_rect(r)
        return [QRect(b.left() + 6 + i * self.STAR_W, b.top(), self.STAR_W, b.height()) for i in range(5)]

    def trash_rect(self, r):
        b = self.bar_rect(r)
        return QRect(b.right() - 30, b.top(), 28, b.height())

    def hit(self, r, pos):
        """-> ('star', n) | ('trash',) | None"""
        if not self.bar_rect(r).contains(pos):
            return None
        for i, sr in enumerate(self.star_rects(r)):
            if sr.contains(pos):
                return ("star", i + 1)
        if self.trash_rect(r).contains(pos):
            return ("trash",)
        return None

    def sizeHint(self, option, index):
        return QSize(THUMB_W + 16, THUMB_H + 16)

    def paint(self, p, opt, index):
        path = index.data(Qt.UserRole)
        m = self.meta.get(path, {})
        trashed = is_trashed(path)
        r = opt.rect
        pal = opt.palette
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        t = self.thumb_rect(r)
        p.fillRect(t, QColor(45, 45, 45))
        ic = index.data(Qt.DecorationRole)
        if isinstance(ic, QIcon) and not ic.isNull():
            pm = ic.pixmap(THUMB_W, THUMB_H)
            if not pm.isNull():
                sz = pm.size() / pm.devicePixelRatio()
                sc = min(t.width() / sz.width(), t.height() / sz.height())
                w, h = sz.width() * sc, sz.height() * sc
                target = QRectF(t.center().x() - w / 2, t.center().y() - h / 2, w, h)
                p.setOpacity(0.35 if (trashed or m.get("flag") == "reject") else 1.0)
                p.drawPixmap(target, pm, QRectF(pm.rect()))
                p.setOpacity(1.0)
        if opt.state & QStyle.State_Selected:
            p.setPen(QPen(pal.color(QPalette.Highlight), 3))
            p.setBrush(Qt.NoBrush)
            p.drawRect(t.adjusted(1, 1, -1, -1))
        f = p.font()
        f.setPointSizeF(max(f.pointSizeF(), 9) + 1)
        p.setFont(f)
        if m.get("flag") == "pick":
            p.setPen(QColor(255, 200, 40))
            p.drawText(QRect(t.left() + 4, t.top() + 2, 24, 22), Qt.AlignLeft | Qt.AlignVCenter, "⚑")
        if index.data(Qt.UserRole + 1):
            p.setPen(QColor(200, 220, 255))
            p.drawText(QRect(t.right() - 28, t.top() + 2, 24, 22), Qt.AlignRight | Qt.AlignVCenter, "☁")
        hov = self.hover if (self.hover and self.hover[0] == index.row()) else None
        rating = m.get("rating", 0)
        if hov:
            b = self.bar_rect(r)
            p.fillRect(b, QColor(0, 0, 0, 165))
            shown = hov[1] if hov[1] >= 0 else rating
            for i, sr in enumerate(self.star_rects(r)):
                p.setPen(QColor(255, 200, 40) if i < shown else QColor(190, 190, 190))
                p.drawText(sr, Qt.AlignCenter, "★" if i < shown else "☆")
            p.setPen(QColor(255, 120, 110) if hov[2] else QColor(235, 235, 235))
            p.drawText(self.trash_rect(r), Qt.AlignCenter, "↩" if trashed else "🗑")
        elif rating:
            p.setPen(QColor(255, 200, 40))
            p.drawText(QRect(t.left() + 6, t.bottom() - 24, t.width() - 12, 22), Qt.AlignLeft | Qt.AlignVCenter,
                       "★" * rating)
        p.restore()


class FilmStrip(QListWidget):
    """Waagerechter Filmstreifen am unteren Fensterrand. Sterne/Papierkorb der Kachel unter dem Mauszeiger sind klickbar."""
    rate = Signal(str, int)          # Pfad, Sterne (0 = loeschen)
    trashToggled = Signal(str)       # Pfad

    def __init__(self, meta: dict):
        super().__init__()
        self.setFlow(QListWidget.LeftToRight)
        self.setWrapping(False)
        self.setSelectionMode(QListWidget.ExtendedSelection)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setHorizontalScrollMode(QListWidget.ScrollPerPixel)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setUniformItemSizes(True)
        self.setSpacing(4)
        self.setIconSize(QSize(THUMB_W, THUMB_H))
        self.setFixedHeight(THUMB_H + 16 + 22)
        self.delegate = ThumbDelegate(self, meta)
        self.setItemDelegate(self.delegate)

    def _hit(self, ev):
        it = self.itemAt(ev.position().toPoint())
        if it is None:
            return None, None, None
        return it, self.indexFromItem(it), self.delegate.hit(self.visualItemRect(it), ev.position().toPoint())

    def mouseMoveEvent(self, ev):
        d = self.delegate
        it, idx, h = self._hit(ev)
        new = None if it is None else (idx.row(), h[1] - 1 if h and h[0] == "star" else -1, bool(h and h[0] == "trash"))
        if new != d.hover:
            d.hover = new
            self.viewport().update()
        super().mouseMoveEvent(ev)

    def mousePressEvent(self, ev):
        it, _idx, h = self._hit(ev)
        if h and ev.button() == Qt.LeftButton:
            path = it.data(Qt.UserRole)
            if h[0] == "star":
                self.rate.emit(path, h[1])
            else:
                self.trashToggled.emit(path)
            return
        super().mousePressEvent(ev)

    def leaveEvent(self, ev):
        if self.delegate.hover:
            self.delegate.hover = None
            self.viewport().update()
        super().leaveEvent(ev)
