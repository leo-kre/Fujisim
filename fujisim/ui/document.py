"""Dokumentzustand ohne Qt: Einstellungen, Bewertungen, Rueckgaengig/Wiederholen, Uebertragen, Geometrie-Operationen.

Alles hier ist rein datenbezogen und wird von `tests/test_document.py` getestet; die Oberflaeche ruft nur auf.
"""
from __future__ import annotations

import copy
import time
from dataclasses import asdict

from ..core.settings import GEOMETRY_KEYS, LOCAL_KEYS, PER_IMAGE_KEYS, EditSettings, app_defaults

UNDO_DEPTH = 100
MERGE_SECONDS = 0.8
INVERSE_ASPECT = {"4:5": "5:4", "5:4": "4:5", "3:2": "2:3", "2:3": "3:2", "16:9": "9:16", "9:16": "16:9",
                  "4:3": "3:4", "3:4": "4:3"}


def before_settings(s: EditSettings) -> EditSettings:
    """Das Bild 'vorher': Neutral-Look ohne alle Bearbeitungen; Belichtung, Weissabgleich und Geometrie bleiben,
    damit sich der Bildausschnitt nicht verschiebt (wie der Vorher-Knopf)."""
    return EditSettings(sim="Neutral", exposure=s.exposure, auto_exposure=s.auto_exposure,
                        wb_mode=s.wb_mode, wb_kelvin=s.wb_kelvin, wb_gain_r=s.wb_gain_r, wb_gain_b=s.wb_gain_b,
                        **{k: getattr(s, k) for k in GEOMETRY_KEYS})


EFFECT_FIELDS = ("halation", "bloom", "vignette", "oldlens_blur", "oldlens_swirl", "oldlens_vig")


def without_effects(s: EditSettings) -> EditSettings:
    """Kopie ohne alle Effekte des Reiters 'Effekte' (Filmkorn, Halation, Bloom, Vignette, Altes Objektiv);
    Look, Farbe, Licht usw. bleiben - zum kurzen Vergleichen (Taste E)."""
    new = s.copy()
    new.grain_effect = "Off"
    for k in EFFECT_FIELDS:
        setattr(new, k, 0.0)
    return new


def transfer(src: EditSettings, dst_old: EditSettings, keep_per_image: bool) -> EditSettings:
    """Einstellungen von `src` auf ein anderes Bild: Zuschnitt/Drehung und lokale Korrekturen bleiben beim Ziel;
    optional auch Belichtung und Weissabgleich."""
    new = src.copy()
    keys = GEOMETRY_KEYS + LOCAL_KEYS + (PER_IMAGE_KEYS if keep_per_image else ())
    for k in keys:
        setattr(new, k, getattr(dst_old, k))
    return new


def reset_settings(old: EditSettings) -> EditSettings:
    """'Zuruecksetzen': echte neutrale Defaults (alle Regler 0, keine lokalen Korrekturen), Geometrie bleibt."""
    new = EditSettings()
    for k in LOCAL_KEYS:
        setattr(new, k, [])
    for k in GEOMETRY_KEYS:
        setattr(new, k, getattr(old, k))
    return new


def rotate90(s: EditSettings, d: int) -> None:
    x, y, w, h = s.crop_x, s.crop_y, s.crop_w, s.crop_h
    if d > 0:       # im Uhrzeigersinn: der Zuschnitt dreht mit
        s.crop_x, s.crop_y, s.crop_w, s.crop_h = 1 - y - h, x, h, w
    else:
        s.crop_x, s.crop_y, s.crop_w, s.crop_h = y, 1 - x - w, h, w
    s.rot90 = (s.rot90 + d) % 4


def flip(s: EditSettings, axis: str) -> None:
    """Spiegelt das *Ergebnis*: bei ungerader 90°-Drehung vertauschen sich die Achsen."""
    odd = s.rot90 % 2 == 1
    if axis == "h":
        if odd:
            s.flip_v = not s.flip_v
        else:
            s.flip_h = not s.flip_h
        s.crop_x = 1 - s.crop_x - s.crop_w
    else:
        if odd:
            s.flip_h = not s.flip_h
        else:
            s.flip_v = not s.flip_v
        s.crop_y = 1 - s.crop_y - s.crop_h
    s.angle = -s.angle if s.angle else 0.0


def duplicate_mask(m: dict, offset: float = 0.03) -> dict:
    """Tiefe Kopie einer Maske, um `offset` (Anteil des Bildes) nach rechts unten versetzt, damit sie sichtbar neben
    dem Original liegt. Positionen bleiben im Bild (0..1); Radien/Weichheit/Werte bleiben gleich."""
    new = copy.deepcopy(m)

    def shift(v, d):
        return min(max(v + d, 0.0), 1.0)

    for kx, ky in (("x0", "y0"), ("x1", "y1"), ("cx", "cy")):
        if kx in new and ky in new:
            new[kx], new[ky] = shift(new[kx], offset), shift(new[ky], offset)
    if "strokes" in new:
        new["strokes"] = [[[shift(x, offset), shift(y, offset)] for x, y in stroke] for stroke in new["strokes"]]
    return new


def reset_geometry(s: EditSettings) -> None:
    for k in GEOMETRY_KEYS:
        setattr(s, k, getattr(EditSettings(), k))


class Document:
    """Alle geoeffneten Bilder: Einstellungen, Bewertungen, Undo/Redo je Bild."""

    def __init__(self):
        self.settings: dict[str, EditSettings] = {}
        self.meta: dict[str, dict] = {}          # {Pfad: {"rating": 0..5, "flag": "pick"|"reject"|""}}
        self.undo_stacks: dict[str, list] = {}
        self.redo_stacks: dict[str, list] = {}
        self.dirty: set[str] = set()             # Pfade mit ungespeicherten Aenderungen
        self.current: str | None = None
        self.clip: EditSettings | None = None    # Zwischenablage fuer Einstellungen
        self._last_ck: tuple = (None, 0.0)

    # ---- Zugriff
    @property
    def cur(self) -> EditSettings | None:
        return self.settings.get(self.current) if self.current else None

    def add(self, path: str, s: EditSettings, meta: dict | None = None) -> None:
        self.settings[path] = s
        if meta:
            self.meta[path] = {"rating": int(meta.get("rating", 0)), "flag": meta.get("flag", "")}

    def clear(self) -> None:
        for d in (self.settings, self.meta, self.undo_stacks, self.redo_stacks):
            d.clear()
        self.dirty.clear()
        self.current = None
        self._last_ck = (None, 0.0)

    def rekey(self, old: str, new: str) -> None:
        for d in (self.settings, self.meta, self.undo_stacks, self.redo_stacks):
            if old in d:
                d[new] = d.pop(old)
        if old in self.dirty:
            self.dirty.discard(old)
            self.dirty.add(new)
        if self.current == old:
            self.current = new

    def touch(self, path: str | None = None) -> None:
        p = path or self.current
        if p:
            self.dirty.add(p)

    # ---- Rueckgaengig / Wiederholen
    def checkpoint(self, key=None) -> None:
        """Zustand merken (vor der Aenderung). Gleicher `key` kurz nacheinander (Regler ziehen) = ein Schritt."""
        if not self.current:
            return
        self.touch()
        now = time.monotonic()
        k = (self.current, key)
        if key is not None and k == self._last_ck[0] and now - self._last_ck[1] < MERGE_SECONDS:
            self._last_ck = (k, now)
            return
        self._last_ck = (k, now)
        st = self.undo_stacks.setdefault(self.current, [])
        st.append(self.settings[self.current].copy())
        del st[:-UNDO_DEPTH]
        self.redo_stacks.setdefault(self.current, []).clear()

    def undo(self) -> int | None:
        """-> verbleibende Schritte oder None, wenn nichts rueckgaengig zu machen ist."""
        st = self.undo_stacks.get(self.current)
        if not st:
            return None
        self.redo_stacks.setdefault(self.current, []).append(self.settings[self.current].copy())
        self._set(st.pop())
        return len(st)

    def redo(self) -> bool:
        st = self.redo_stacks.get(self.current)
        if not st:
            return False
        self.undo_stacks.setdefault(self.current, []).append(self.settings[self.current].copy())
        self._set(st.pop())
        return True

    def _set(self, new: EditSettings) -> None:
        self.settings[self.current] = new
        self._last_ck = (None, 0.0)
        self.touch()

    # ---- Uebertragen
    def copy_current(self) -> bool:
        if not self.current:
            return False
        self.clip = self.settings[self.current].copy()
        return True

    def paste(self, keep_per_image: bool) -> bool:
        if not self.current or self.clip is None:
            return False
        self.checkpoint()
        self.settings[self.current] = transfer(self.clip, self.settings[self.current], keep_per_image)
        return True

    def send(self, targets, keep_per_image: bool) -> int:
        """Aktuelle Einstellungen auf andere Bilder (ohne Undo); -> Anzahl."""
        if not self.current:
            return 0
        src = self.settings[self.current]
        n = 0
        for p in targets:
            if p != self.current and p in self.settings:
                self.settings[p] = transfer(src, self.settings[p], keep_per_image)
                self.touch(p)
                n += 1
        return n

    def reset_current(self) -> None:
        self.checkpoint()
        self.settings[self.current] = reset_settings(self.settings[self.current])

    def is_default(self, path: str) -> bool:
        return asdict(self.settings[path]) == asdict(app_defaults())
