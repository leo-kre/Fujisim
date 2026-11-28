"""Bibliothek: Dateien oeffnen/sammeln, Filmstreifen, Filter, Bewertung, Papierkorb, Sitzung speichern/wiederherstellen."""
from __future__ import annotations

import shutil
from pathlib import Path

from PySide6.QtCore import QObject, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import QListWidgetItem, QMessageBox

from ..core import raw_io
from ..files import naming
from ..files.store import Store, sidecar_path
from .document import Document
from .widgets.filmstrip import THUMB_H, THUMB_W, TRASH_DIR, FilmStrip, is_trashed
from .workers import CloudFetcher, ThumbWorker

FILTERS = ["Alle", "★ ≥ 1", "★ ≥ 2", "★ ≥ 3", "★ ≥ 4", "★ 5", "⚑ Picks", "✗ Abgelehnt", "Ohne Abgelehnte", "🗑 Papierkorb"]


def visible(k: int, rating: int, flag: str, trashed: bool) -> bool:
    """Filter-Logik (k = Index in FILTERS)."""
    show = (k == 0 or (1 <= k <= 4 and rating >= k) or (k == 5 and rating == 5) or (k == 6 and flag == "pick")
            or (k == 7 and flag == "reject") or (k == 8 and flag != "reject"))
    return trashed if k == 9 else (show and not trashed)


class Library(QObject):
    status = Signal(str, int)          # Text, Millisekunden
    reset = Signal()                   # Liste wird ersetzt -> Anzeige leeren
    emptied = Signal()                 # kein weiteres Bild nach Papierkorb -> Anzeige leeren
    changed = Signal()                 # Zahl/Sichtbarkeit der Bilder geaendert

    def __init__(self, doc: Document, store: Store, strip: FilmStrip):
        super().__init__()
        self.doc, self.store, self.strip = doc, store, strip
        self.items: dict[str, QListWidgetItem] = {}
        self.filter = 0
        self.shown = 0
        self._threads: list[ThumbWorker] = []
        self._ph: QIcon | None = None
        self.cloud = CloudFetcher()
        self.cloud.ready.connect(self.on_cloud_ready)
        self.cloud.start()
        strip.rate.connect(self.set_rating_toggle)
        strip.trashToggled.connect(self.toggle_trash)

    # ---- Dateien sammeln
    @staticmethod
    def gather(paths) -> list[Path]:
        files, seen = [], set()
        for p in map(Path, paths):
            if p.is_dir():
                folders = [p]
            elif p.suffix.lower() in raw_io.ALL_EXT:
                files.append(p)
                folders = [p.parent]
            else:
                continue
            for d in folders:
                if p.is_dir():
                    files += sorted(q for q in d.iterdir() if q.suffix.lower() in raw_io.ALL_EXT)
                tr = d / TRASH_DIR
                if tr.is_dir() and tr not in seen:
                    seen.add(tr)
                    files += sorted(q for q in tr.iterdir() if q.suffix.lower() in raw_io.ALL_EXT)
        out, done = [], set()
        for f in files:
            if str(f) not in done:
                done.add(str(f))
                out.append(f)
        return out

    def open_paths(self, paths) -> bool:
        """Ersetzt die aktuelle Liste (wie Lightroom). -> False, wenn nichts Passendes gefunden wurde."""
        files = self.gather([p for p in paths if p])
        if not files:
            self.status.emit("Keine unterstützten Bilddateien gefunden", 8000)
            return False
        self.save()
        self.reset.emit()
        self.strip.blockSignals(True)
        self.strip.clear()
        self.strip.blockSignals(False)
        self.items.clear()
        self.doc.clear()
        self._add(files, select=None)
        return True

    def add_paths(self, paths, select: str | None = None) -> None:
        self._add(self.gather(paths), select)

    def _add(self, files, select: str | None) -> None:
        new, cloud, store, doc = [], [], self.store, self.doc
        self.strip.blockSignals(True)
        for f in files:
            sp = str(f)
            if sp in doc.settings:
                continue
            s, m = store.load(sp)
            doc.add(sp, s, m)
            it = QListWidgetItem(f.name)
            it.setData(Qt.UserRole, sp)
            it.setSizeHint(QSize(THUMB_W + 16, THUMB_H + 16))
            it.setIcon(self._placeholder())
            self.strip.addItem(it)
            self.items[sp] = it
            self.update_item(sp)
            if raw_io.is_dataless(sp):
                it.setData(Qt.UserRole + 1, True)
                it.setToolTip("Nur in iCloud – wird im Hintergrund heruntergeladen")
                cloud.append(sp)
            else:
                new.append(sp)
        self.strip.blockSignals(False)
        self.apply_filter()
        if cloud:                                 # iCloud-Dateien im Hintergrund holen (das aktuelle Bild zuerst)
            if select in cloud:
                cloud.remove(select)
                cloud.insert(0, select)
            self.cloud.request(cloud)
        if new:                                   # Vorschauen: zuerst das Bild, das gleich angezeigt wird
            first = select if select in new else None
            if first:
                i = new.index(first)
                new = new[i:] + new[:i]
            tw = ThumbWorker(new)
            tw.thumb.connect(self.on_thumb)
            self._threads = [x for x in self._threads if x.isRunning()] + [tw]
            tw.start()
        if self.strip.count() and doc.current is None:       # genau EIN Auswahlwechsel -> genau ein Ladevorgang
            target = self.items.get(select) if select else None
            if target is None or target.isHidden():
                target = next((self.strip.item(k) for k in range(self.strip.count()) if not self.strip.item(k).isHidden()),
                              self.strip.item(0))
            self.strip.setCurrentItem(target)
            self.strip.scrollToItem(target)
        self.status.emit(f"{self.strip.count()} Bilder geladen", 6000)
        self.changed.emit()

    def _placeholder(self) -> QIcon:
        if self._ph is None:
            pm = QPixmap(THUMB_W, THUMB_H)
            pm.fill(QColor(50, 50, 50))
            self._ph = QIcon(pm)
        return self._ph

    def on_thumb(self, path, img) -> None:
        it = self.items.get(path)
        if it is not None:
            pm = QPixmap.fromImage(img)
            pm.setDevicePixelRatio(2.0)   # Vorschau ist 2x gross -> scharf auf Retina
            it.setIcon(QIcon(pm))

    def on_cloud_ready(self, path: str) -> None:
        """Datei ist jetzt lokal: Wolken-Marke weg, Vorschau nachladen."""
        it = self.items.get(path)
        if it is None:
            return
        it.setData(Qt.UserRole + 1, False)
        it.setToolTip(Path(path).name)
        self.strip.viewport().update()
        tw = ThumbWorker([path])
        tw.thumb.connect(self.on_thumb)
        self._threads = [x for x in self._threads if x.isRunning()] + [tw]
        tw.start()

    def update_item(self, path) -> None:
        it = self.items.get(path)
        if it is not None:
            it.setText("")
            it.setToolTip(Path(path).name)
            self.strip.viewport().update()

    # ---- Filter / Bewertung
    def set_filter(self, k: int) -> None:
        self.filter = k
        self.apply_filter()

    def apply_filter(self) -> None:
        n = 0
        for path, it in self.items.items():
            m = self.doc.meta.get(path, {})
            hide = not visible(self.filter, m.get("rating", 0), m.get("flag", ""), is_trashed(path))
            it.setHidden(hide)
            n += not hide
        self.shown = n
        self.changed.emit()

    def visible_paths(self) -> list[str]:
        return [p for p, it in self.items.items() if not it.isHidden() and not is_trashed(p)]

    def neighbors(self, path: str, n: int = 1) -> list[str]:
        """Naechstes/vorheriges sichtbares RAW (zum Vorentwickeln in den Cache), lokale Dateien zuerst naechste."""
        it = self.items.get(path)
        if it is None:
            return []
        row = self.strip.row(it)
        out = []
        for step in (1, -1):
            k, found = row + step, 0
            while 0 <= k < self.strip.count() and found < n:
                other = self.strip.item(k)
                p = other.data(Qt.UserRole)
                if not other.isHidden() and not other.data(Qt.UserRole + 1) and raw_io.is_raw(p) and not raw_io.is_dataless(p):
                    out.append(p)
                    found += 1
                k += step
        return out

    def set_rating(self, r: int, path: str | None = None) -> None:
        path = path or self.doc.current
        if not path:
            return
        self.doc.meta.setdefault(path, {})["rating"] = r
        self.doc.touch(path)
        self.update_item(path)
        self.apply_filter()
        self.save()

    def set_rating_toggle(self, path: str, n: int) -> None:
        cur = self.doc.meta.get(path, {}).get("rating", 0)
        self.set_rating(0 if cur == n else n, path)

    def set_flag(self, flag: str) -> None:
        p = self.doc.current
        if not p:
            return
        m = self.doc.meta.setdefault(p, {})
        m["flag"] = "" if m.get("flag") == flag else flag
        self.doc.touch(p)
        self.update_item(p)
        self.apply_filter()
        self.save()

    # ---- Papierkorb
    def _move_file(self, path: str, dst_dir: Path) -> str:
        src = Path(path)
        dst_dir.mkdir(exist_ok=True)
        dst = naming.unique(dst_dir / src.name)
        shutil.move(str(src), str(dst))
        sc = Path(sidecar_path(str(src)))
        if sc.exists():
            shutil.move(str(sc), sidecar_path(str(dst)))
        return str(dst)

    def _after_move(self, old: str, new: str) -> None:
        was_current = self.doc.current == old
        self.doc.rekey(old, new)
        if old in self.items:
            self.items[new] = self.items.pop(old)
            self.items[new].setData(Qt.UserRole, new)
        self.store.forget(old)
        self.doc.touch(new)
        self.update_item(new)
        self.apply_filter()
        if was_current:
            nxt = None
            row = self.strip.row(self.items[new])
            for k in list(range(row + 1, self.strip.count())) + list(range(row - 1, -1, -1)):
                if not self.strip.item(k).isHidden():
                    nxt = self.strip.item(k)
                    break
            if nxt is not None:
                self.strip.setCurrentItem(nxt)
            else:
                self.doc.current = None
                self.strip.clearSelection()
                self.emptied.emit()
        self.save()

    def trash_path(self, path: str) -> None:
        """Bild in <Ordner>/_TRASH verschieben (nichts wird geloescht)."""
        try:
            new = self._move_file(path, Path(path).parent / TRASH_DIR)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self.strip, "Papierkorb", f"Konnte nicht verschoben werden: {exc}")
            return
        self.status.emit(f"{Path(path).name} → {TRASH_DIR} (Filter „Papierkorb“ zeigt es, ↩ stellt es wieder her)", 8000)
        self._after_move(path, new)

    def restore_path(self, path: str) -> None:
        try:
            new = self._move_file(path, Path(path).parent.parent)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self.strip, "Papierkorb", f"Konnte nicht wiederhergestellt werden: {exc}")
            return
        self.status.emit(f"{Path(new).name} wiederhergestellt", 6000)
        self._after_move(path, new)

    def toggle_trash(self, path: str) -> None:
        self.restore_path(path) if is_trashed(path) else self.trash_path(path)

    def trash_current(self) -> None:
        if self.doc.current:
            self.toggle_trash(self.doc.current)

    # ---- Speichern / Sitzung
    def save(self) -> None:
        self.store.save(self.doc.settings, self.doc.meta, self.doc.dirty)
        self.doc.dirty.clear()

    def save_session(self) -> None:
        self.save()
        self.store.save_session(list(self.doc.settings), self.doc.current)

    def restore_session(self) -> None:
        paths, cur = self.store.session()
        if paths:
            self.add_paths(paths, select=cur if cur in paths else None)

    def shutdown(self) -> None:
        self.cloud.stop()
        for tw in self._threads:
            try:
                tw.requestInterruption()
            except RuntimeError:
                pass
        for tw in self._threads:
            try:
                if not tw.wait(1500):
                    tw.terminate()
                    tw.wait(1000)
            except RuntimeError:
                pass
