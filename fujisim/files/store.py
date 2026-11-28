"""Persistenz der Bearbeitungen: Sidecar <Bild>.fujisim.json (v1) + QSettings-Schluessel `edits`/`meta`/`paths`/`current`.

Qt-frei: `qs` ist ein beliebiges Objekt mit value(key, default), setValue(key, v), sync() (z. B. QSettings).
Geschrieben werden nur Bilder mit Aenderungen (dirty), nicht mehr jedes Mal alle.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict
from pathlib import Path

from ..core.settings import EditSettings, app_defaults


def sidecar_path(path: str) -> str:
    return path + ".fujisim.json"


class Store:
    def __init__(self, qs):
        self.qs = qs
        self._edits: dict | None = None
        self._meta: dict | None = None
        self._written: dict[str, str] = {}      # Pfad -> zuletzt geschriebener Inhalt (ueberfluessige Schreibzugriffe sparen)

    # ---- lesen
    def _json(self, key: str) -> dict:
        try:
            d = json.loads(self.qs.value(key, "{}"))
            return d if isinstance(d, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    @property
    def edits(self) -> dict:
        if self._edits is None:
            self._edits = self._json("edits")
        return self._edits

    @property
    def metas(self) -> dict:
        if self._meta is None:
            self._meta = self._json("meta")
        return self._meta

    def read_sidecar(self, path: str):
        try:
            p = sidecar_path(path)
            if os.path.exists(p):
                return json.loads(Path(p).read_text())
        except Exception:  # noqa: BLE001
            pass
        return None

    def load(self, path: str) -> tuple[EditSettings, dict | None]:
        """Prioritaet: Sidecar -> QSettings-`edits` -> app_defaults(). Gespeichertes wird ueber die Startwerte gelegt."""
        sc = self.read_sidecar(path)
        d = sc.get("settings") if sc else self.edits.get(path)
        s = EditSettings.from_dict({**asdict(app_defaults()), **d}) if d else app_defaults()
        m = (sc or {}).get("meta") or self.metas.get(path)
        return s, m

    # ---- schreiben
    def write_sidecar(self, path: str, s: EditSettings, m: dict) -> None:
        try:
            d = asdict(s)
            has_meta = bool(m.get("rating") or m.get("flag"))
            key = json.dumps([d, m], sort_keys=True)
            if self._written.get(path) == key:
                return
            self._written[path] = key
            p = sidecar_path(path)
            if d == asdict(app_defaults()) and not has_meta:
                if os.path.exists(p):
                    os.remove(p)
                return
            Path(p).write_text(json.dumps({"version": 1, "settings": d, "meta": m}, indent=1, ensure_ascii=False))
        except Exception:  # noqa: BLE001
            pass

    def forget(self, path: str) -> None:
        self._written.pop(path, None)

    def save(self, settings: dict, meta: dict, paths) -> None:
        """Bearbeitungen der Bilder `paths` merken (andere Eintraege bleiben erhalten)."""
        paths = [p for p in paths if p in settings]
        if not paths:
            return
        try:
            base = asdict(app_defaults())
            for p in paths:
                d = asdict(settings[p])
                if d == base:
                    self.edits.pop(p, None)
                else:
                    self.edits[p] = d
                m = meta.get(p, {})
                if m.get("rating") or m.get("flag"):
                    self.metas[p] = m
                else:
                    self.metas.pop(p, None)
            self.qs.setValue("edits", json.dumps(self.edits))
            self.qs.setValue("meta", json.dumps(self.metas))
            self.qs.sync()
        except Exception:  # noqa: BLE001
            pass
        for p in paths:
            self.write_sidecar(p, settings[p], meta.get(p, {}))

    def save_session(self, paths: list[str], current: str | None) -> None:
        try:
            self.qs.setValue("paths", json.dumps(list(paths)))
            self.qs.setValue("current", current or "")
            self.qs.sync()
        except Exception:  # noqa: BLE001
            pass

    def session(self) -> tuple[list[str], str]:
        try:
            paths = [p for p in json.loads(self.qs.value("paths", "[]")) if os.path.exists(p)]
            return paths, str(self.qs.value("current", ""))
        except Exception:  # noqa: BLE001
            return [], ""
