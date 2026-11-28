"""3D-LUTs: .cube-Parser (mit Binaer-Cache), offizielle Fuji-LUTs, gelernte Korrekturgitter, eigene LUTs.

Verfuegbarkeit (`available`) prueft nur, ob die Datei existiert - geparst wird erst bei Bedarf und genau einmal
(Cache im Speicher, dazu ein .npz-Cache auf der Platte, der das ~7 MB grosse Text-Parsing ersetzt).
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

_PKG = Path(__file__).resolve().parent.parent          # fujisim/
_ROOT = _PKG.parent                                     # Projektordner (luts/, presets/)
_CONFIG = Path.home() / ".fujisim.json"
_CACHE_DIR = Path.home() / "Library" / "Caches" / "fujisim" / "luts"


@dataclass
class Lut:
    table: np.ndarray  # [b, g, r, 3]
    dmin: np.ndarray
    dmax: np.ndarray

    @property
    def size(self) -> int:
        return self.table.shape[0]


# ---------------------------------------------------------------- .cube lesen
def parse_cube(path: str) -> Lut:
    size = None
    dmin, dmax = np.zeros(3, np.float32), np.ones(3, np.float32)
    with open(path, "r", errors="ignore") as fh:
        text = fh.read()
    pos = 0
    n = len(text)
    while pos < n:                                     # Kopfzeilen bis zur ersten Datenzeile
        end = text.find("\n", pos)
        end = n if end < 0 else end
        line = text[pos:end].strip()
        if line and not line.startswith("#"):
            c = line[0]
            if c.isdigit() or c in "-+.":
                break
            key = line.split()[0].upper()
            if key == "LUT_3D_SIZE":
                size = int(line.split()[1])
            elif key == "LUT_1D_SIZE":
                raise ValueError("1D-LUTs werden nicht unterstuetzt (nur 3D .cube)")
            elif key == "DOMAIN_MIN":
                dmin = np.array(line.split()[1:4], np.float32)
            elif key == "DOMAIN_MAX":
                dmax = np.array(line.split()[1:4], np.float32)
        pos = end + 1
    if size is None:
        raise ValueError("Ungueltige .cube-Datei (LUT_3D_SIZE fehlt)")
    body = [ln for ln in text[pos:].splitlines() if ln and not ln.lstrip().startswith("#")]
    flat = np.array(" ".join(body).split(), np.float32)
    if flat.size != size ** 3 * 3:
        raise ValueError("Ungueltige .cube-Datei (falsche Anzahl Werte)")
    return Lut(flat.reshape(size, size, size, 3), dmin, dmax)


def _cache_file(path: str) -> Path | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = hashlib.sha1(f"{os.path.abspath(path)}|{st.st_mtime_ns}|{st.st_size}".encode()).hexdigest()[:20]
    return _CACHE_DIR / f"{key}.npz"


def load_cube(path: str) -> Lut:
    """Parst die .cube einmal; danach kommt die Tabelle aus dem Binaer-Cache."""
    cf = _cache_file(path)
    if cf is not None and cf.exists():
        try:
            with np.load(cf) as z:
                return Lut(z["table"], z["dmin"], z["dmax"])
        except Exception:  # noqa: BLE001  - kaputter Cache: neu aufbauen
            pass
    lut = parse_cube(path)
    if cf is not None:
        try:
            _CACHE_DIR.mkdir(parents=True, exist_ok=True)
            tmp = cf.with_suffix(f".{os.getpid()}.tmp.npz")
            np.savez(tmp, table=lut.table, dmin=lut.dmin, dmax=lut.dmax)
            os.replace(tmp, cf)
        except OSError:
            pass
    return lut


def apply(lut: Lut, rgb: np.ndarray) -> np.ndarray:
    """Trilineare Interpolation (numpy) - fuer die eigene Zusatz-LUT."""
    n = lut.size
    flat = rgb.reshape(-1, 3)
    out = np.empty_like(flat)
    t = lut.table
    scale = (n - 1) / np.maximum(lut.dmax - lut.dmin, 1e-6)
    step = 1 << 20
    for s in range(0, len(flat), step):
        c = flat[s:s + step]
        p = np.clip((c - lut.dmin) * scale, 0, n - 1)
        i0 = np.minimum(p.astype(np.int32), n - 2)
        f = (p - i0).astype(np.float32)
        r0, g0, b0 = i0[:, 0], i0[:, 1], i0[:, 2]
        fr, fg, fb = f[:, 0:1], f[:, 1:2], f[:, 2:3]

        def at(dr, dg, db):
            return t[b0 + db, g0 + dg, r0 + dr]

        c00 = at(0, 0, 0) * (1 - fr) + at(1, 0, 0) * fr
        c10 = at(0, 1, 0) * (1 - fr) + at(1, 1, 0) * fr
        c01 = at(0, 0, 1) * (1 - fr) + at(1, 0, 1) * fr
        c11 = at(0, 1, 1) * (1 - fr) + at(1, 1, 1) * fr
        c0 = c00 * (1 - fg) + c10 * fg
        c1 = c01 * (1 - fg) + c11 * fg
        out[s:s + step] = c0 * (1 - fb) + c1 * fb
    return out.reshape(rgb.shape)


# ---------------------------------------------------------------- Offizielle Fuji-LUTs
# Simulation -> moegliche Dateinamen (ohne Beachtung der Gross-/Kleinschreibung)
LUT_FILES = {
    "Provia": ["PROVIA.cube"],
    "Velvia": ["VELVIA.cube"],
    "Astia": ["ASTIA.cube"],
    "Classic Chrome": ["CLASSIC-CHROME.cube"],
    "Pro Neg. Std": ["PRO-Neg.Std.cube"],
    "Classic Neg.": ["CLASSIC-NEGATIVE.cube"],
    "Eterna": ["ETERNA.cube"],
    "Eterna Bleach Bypass": ["ETERNA-BB.cube"],
    "Reala Ace": ["REALA-ACE.cube"],
    "Acros": ["ACROS.cube"],
}

# Looks ohne eigene LUT: Basis-LUT + gelernte Korrektur (aus der 20-Sims-Vergleichsgrafik, siehe calibration/RESULTS.md)
DERIVED = {"Pro Neg. Hi": "Pro Neg. Std", "Nostalgic Neg.": "Reala Ace"}

_lock = threading.Lock()
_mem: dict[tuple, Lut] = {}                  # (Pfad, mtime) -> Lut: EIN Cache fuer offizielle und eigene LUTs
_cfg_dir: list = []                          # [Path|None] - Konfig einmal gelesen
_listing: dict[str, dict[str, Path]] = {}    # Ordner -> {kleingeschriebener Name: Pfad}


def lut_dir() -> Path:
    env = os.environ.get("FUJISIM_LUT_DIR")
    if env:
        return Path(env)
    with _lock:
        if not _cfg_dir:
            try:
                d = json.loads(_CONFIG.read_text()).get("lut_dir")
            except Exception:  # noqa: BLE001
                d = None
            _cfg_dir.append(Path(d) if d else None)
        d = _cfg_dir[0]
    return d or _ROOT / "luts"


def set_lut_dir(path: str) -> None:
    try:
        cfg = json.loads(_CONFIG.read_text())
    except Exception:  # noqa: BLE001
        cfg = {}
    cfg["lut_dir"] = path
    _CONFIG.write_text(json.dumps(cfg))
    with _lock:
        _cfg_dir[:] = [Path(path)]
        _mem.clear()
        _listing.clear()


def _find(sim: str) -> Path | None:
    sim = DERIVED.get(sim, sim)
    d = lut_dir()
    key = str(d)
    with _lock:
        names = _listing.get(key)
        if names is None:
            try:
                names = {q.name.lower(): q for q in d.iterdir()}
            except OSError:
                names = {}
            _listing[key] = names
    for name in LUT_FILES.get(sim, []):
        p = names.get(name.lower())
        if p is not None:
            return p
    return None


def available(sim: str) -> bool:
    """Gibt es eine offizielle LUT-Datei fuer `sim`? (parst nichts)"""
    return _find(sim) is not None


def available_sims() -> list[str]:
    return [s for s in LUT_FILES if available(s)]


def load_cached(path: str) -> Lut:
    """Beliebige .cube (offiziell oder eigene), pro Datei und Aenderungszeit genau einmal im Speicher."""
    try:
        mt = os.stat(path).st_mtime_ns
    except OSError:
        mt = 0
    key = (path, mt)
    with _lock:
        lut = _mem.get(key)
    if lut is None:
        lut = load_cube(path)                  # ausserhalb des Locks: Parsen dauert
        with _lock:
            lut = _mem.setdefault(key, lut)
    return lut


def get_lut(path: str):
    """Eigene LUT (Pfad aus den Einstellungen) oder None."""
    return load_cached(path) if path else None


def official_lut(sim: str):
    """Offizielle Fuji-LUT fuer `sim` oder None."""
    p = _find(sim)
    return load_cached(str(p)) if p is not None else None


# ---------------------------------------------------------------- Gelernte Korrekturen LUT -> Kamera-JPEG
_corr_cache: dict = {}
_corr_lock = threading.Lock()


def official_correction(sim: str):
    """3D-Korrekturgitter (17^3 x 3, additiv in Display-RGB) oder None, wenn fuer den Look keine
    belastbaren Referenzbilder vorliegen."""
    with _corr_lock:
        if sim not in _corr_cache:
            slug = sim.lower().replace(" ", "_").replace(".", "")
            f = _PKG / "data" / f"corr_{slug}.npy"
            _corr_cache[sim] = np.load(f).astype(np.float32) if f.exists() else None
        return _corr_cache[sim]
