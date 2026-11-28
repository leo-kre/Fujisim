"""RAW-Decoding (Sony ARW u.a.) ueber libraw/rawpy."""
from __future__ import annotations

import hashlib
import io
import os
import subprocess
import sys
import threading
from pathlib import Path

import numpy as np
import rawpy
from PIL import Image, ImageOps

from . import color

RAW_EXT = {".arw", ".srf", ".sr2", ".dng", ".cr2", ".cr3", ".nef", ".raf", ".orf", ".rw2", ".pef", ".srw", ".raw", ".3fr", ".erf", ".kdc", ".mrw", ".x3f"}
IMG_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".bmp"}
try:                                         # HEIC/HEIF nur, wenn pillow-heif installiert ist
    import pillow_heif
    pillow_heif.register_heif_opener()
    IMG_EXT |= {".heic", ".heif"}
except Exception:  # noqa: BLE001
    pass
ALL_EXT = RAW_EXT | IMG_EXT


def is_raw(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in RAW_EXT


def _open_srgb(path: str) -> Image.Image:
    """Normales Bild -> sRGB-RGB (Orientierung angewendet, eingebettetes Profil nach sRGB umgerechnet)."""
    im = Image.open(path)
    im = ImageOps.exif_transpose(im)
    icc = im.info.get("icc_profile")
    if im.mode in ("I;16", "I;16B", "I;16L", "I"):
        im = Image.fromarray((np.asarray(im, np.float32) / 256.0).clip(0, 255).astype(np.uint8))
    if icc:
        try:
            from PIL import ImageCms
            src = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            if "sRGB" not in ImageCms.getProfileDescription(src):
                im = ImageCms.profileToProfile(im.convert("RGB"), src, ImageCms.createProfile("sRGB"), outputMode="RGB")
        except Exception:  # noqa: BLE001
            pass
    if im.mode in ("RGBA", "LA", "P"):
        bg = Image.new("RGB", im.size, (255, 255, 255))
        im = im.convert("RGBA")
        bg.paste(im, mask=im.split()[3])
        return bg
    return im.convert("RGB")


def _decode_image(path: str, half: bool):
    """JPEG/PNG/TIFF/... -> linear ProPhoto uint16 (wie die RAW-Entwicklung); Gamma wird entfernt."""
    im = _open_srgb(path)
    if half:
        im = im.reduce(2)
    c = np.asarray(im, np.float32) / 255.0
    lin = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4).astype(np.float32)
    pro = lin.reshape(-1, 3) @ np.linalg.inv(color.PRO_TO_SRGB).T.astype(np.float32)
    rgb = np.clip(pro.reshape(lin.shape) * 65535.0 + 0.5, 0, 65535).astype(np.uint16)
    return rgb, np.ones(3, np.float32)


def _wb_ratio(raw) -> np.ndarray:
    """Verhaeltnis Tageslicht-/Kamera-Weissabgleich (RGB, Gruen=1) als Naeherung."""
    try:
        cam = np.array(raw.camera_whitebalance[:3], np.float64)
        day = np.array(raw.daylight_whitebalance[:3], np.float64)
        if cam.min() > 0 and day.min() > 0:
            r = day / cam
            return (r / r[1]).astype(np.float32)
    except Exception:  # noqa: BLE001
        pass
    return np.ones(3, np.float32)


def _decode_raw(path: str, half: bool, draft: bool = False):
    """libraw-Entwicklung -> (linear ProPhoto uint16, WB-Verhaeltnis). `draft`: schnelle bilineare Interpolation
    (Vollaufloesung in ~0,5 s statt >10 s) als Zwischenbild, bis die echte Entwicklung fertig ist."""
    kw = {}
    if draft and not half:
        kw["demosaic_algorithm"] = rawpy.DemosaicAlgorithm.LINEAR
    with rawpy.imread(path) as raw:
        ratio = _wb_ratio(raw)
        rgb = raw.postprocess(
            use_camera_wb=True,
            no_auto_bright=True,
            output_bps=16,
            gamma=(1, 1),
            output_color=rawpy.ColorSpace.ProPhoto,
            half_size=half,
            **kw,
        )
    return rgb, ratio


# ---------------------------------------------------------------- Platten-Cache der Entwicklung
# Die volle RAW-Entwicklung dauert je nach Kamera/Rechner 3-15 s. Das Ergebnis (bitgleich) liegt danach im Cache:
# erneutes Oeffnen, Nachbarbilder (Vorladen) und Export sind sofort da. Aelteste Dateien werden bei Ueberlauf geloescht.
CACHE_DIR = Path.home() / "Library" / "Caches" / "fujisim" / "raw"
CACHE_LIMIT = 8 * 1024 ** 3
_CACHE_VERSION = "v1"
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _cache_key(path: str, half: bool) -> str | None:
    if os.environ.get("FUJISIM_NO_CACHE"):
        return None
    try:
        st = os.stat(path)
    except OSError:
        return None
    raw = f"{os.path.abspath(path)}|{st.st_mtime_ns}|{st.st_size}|{'h' if half else 'f'}|{_CACHE_VERSION}|{rawpy.__version__}"
    return hashlib.sha1(raw.encode()).hexdigest()[:24]


def _cache_read(key: str):
    f = CACHE_DIR / f"{key}.npy"
    try:
        rgb = np.load(f, mmap_mode="r")
        ratio = np.load(CACHE_DIR / f"{key}.ratio.npy")
        os.utime(f)                                    # zuletzt benutzt
        return rgb, ratio.astype(np.float32)
    except Exception:  # noqa: BLE001  - fehlend/kaputt: neu entwickeln
        return None


def _cache_write(key: str, rgb: np.ndarray, ratio: np.ndarray) -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_DIR / f"{key}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "wb") as fh:
            np.save(fh, rgb)
        np.save(CACHE_DIR / f"{key}.ratio.npy", np.asarray(ratio, np.float32))
        os.replace(tmp, CACHE_DIR / f"{key}.npy")
        _evict()
    except OSError:
        pass


def _evict() -> None:
    files = [f for f in CACHE_DIR.glob("*.npy") if not f.name.endswith(".ratio.npy")]
    sizes = {f: f.stat().st_size for f in files}
    total = sum(sizes.values())
    for f in sorted(files, key=lambda x: x.stat().st_mtime):
        if total <= CACHE_LIMIT:
            break
        try:
            f.unlink()
            (CACHE_DIR / f"{f.stem}.ratio.npy").unlink(missing_ok=True)
            total -= sizes[f]
        except OSError:
            pass


def is_cached(path: str, half: bool = False) -> bool:
    key = _cache_key(path, half) if is_raw(path) else None
    return key is not None and (CACHE_DIR / f"{key}.npy").exists()


def _decode(path: str, half: bool):
    if not is_raw(path):
        return _decode_image(path, half)
    key = _cache_key(path, half)
    if key is None:
        return _decode_raw(path, half)
    with _locks_guard:
        lock = _locks.setdefault(key, threading.Lock())
    with lock:                                       # dieselbe Datei nie doppelt entwickeln (Vorladen vs. Laden)
        hit = _cache_read(key)
        if hit is not None:
            return hit
        rgb, ratio = _decode_raw(path, half)
        _cache_write(key, rgb, ratio)
        return rgb, ratio


def decode_background(path: str, half: bool = False):
    """Wie _decode, aber die Entwicklung laeuft in einem Unterprozess mit niedriger Prioritaet und halber Kernzahl.
    Sonst rauben libraws OpenMP-Threads dem Vorschau-Rendering (numba) und der Oberflaeche die Rechenzeit."""
    key = _cache_key(path, half) if is_raw(path) else None
    if key is None:
        return _decode(path, half)
    hit = _cache_read(key)
    if hit is not None:
        return hit
    env = dict(os.environ, OMP_NUM_THREADS=str(max(2, (os.cpu_count() or 4) // 2)))
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(Path(__file__).resolve().parents[2]), env.get("PYTHONPATH")]))
    try:
        subprocess.run([sys.executable, "-m", "fujisim.core.raw_worker", path, "h" if half else "f"], env=env, check=True,
                       timeout=900, preexec_fn=lambda: os.nice(10), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        hit = _cache_read(key)
    except (OSError, subprocess.SubprocessError):
        hit = None
    return hit if hit is not None else _decode(path, half)             # Notfall: im eigenen Prozess


def decode_draft(path: str):
    """Schnelles Vollbild-Zwischenbild (nicht gecacht, nur fuer RAW)."""
    return _decode_raw(path, False, draft=True)


def auto_gain(lin: np.ndarray, target: float = 0.13) -> float:
    """Einfache Auto-Belichtung: Median der Luminanz auf ~target (linear)."""
    sub = lin[::4, ::4].astype(np.float32) / 65535.0
    y = sub @ color.LUMA
    med = float(np.percentile(y, 50))
    p995 = float(np.percentile(y, 99.5))
    gain = target / max(med, 1e-4)
    gain = min(gain, 2.2 / max(p995, 1e-4))  # Lichter nicht komplett wegbrennen
    return float(np.clip(gain, 0.6, 6.0))


def read_exif(path: str):
    """EXIF aus dem eingebetteten JPEG, Orientation auf 1 gesetzt."""
    if not is_raw(path):
        try:
            exif = Image.open(path).getexif()
            exif[0x0112] = 1
            return exif.tobytes()
        except Exception:  # noqa: BLE001
            return None
    try:
        with rawpy.imread(path) as raw:
            thumb = raw.extract_thumb()
        if thumb.format != rawpy.ThumbFormat.JPEG:
            return None
        exif = Image.open(io.BytesIO(thumb.data)).getexif()
        exif[0x0112] = 1
        return exif.tobytes()
    except Exception:
        return None


def thumb_bytes(path: str):
    """Eingebettetes JPEG der RAW (schnell, fuer den Filmstreifen) oder None; bei normalen Bildern eine kleine Vorschau."""
    if not is_raw(path):
        try:
            im = _open_srgb(path)
            im.thumbnail((400, 270))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=88)
            return buf.getvalue()
        except Exception:  # noqa: BLE001
            return None
    try:
        with rawpy.imread(path) as raw:
            t = raw.extract_thumb()
        return t.data if t.format == rawpy.ThumbFormat.JPEG else None
    except Exception:  # noqa: BLE001
        return None


def is_dataless(path: str) -> bool:
    """macOS/iCloud: Datei ist nur ein Platzhalter (Lesen loest einen Download aus)."""
    try:
        return bool(os.stat(path).st_flags & 0x40000000)   # SF_DATALESS
    except (AttributeError, OSError):
        return False


# Feste Skalierung RAW -> Szene (wie die Kamera-Engine, kein Bild-Auto-Gain).
# Gemessen: Fuji X-T2 (13 RAF mit eingebettetem Kamera-JPEG): +1.12 EV, Streuung 0.04;
#           Sony A7 III (24 ARW gegen Sony-JPEG, Median-Abgleich): +1.04 EV, Streuung 0.15.
# Unterhalb des Basis-ISO (erweiterter ISO) skaliert die Kamera um die fehlenden Blenden herunter.
CAMERA_K = {"FUJIFILM": (1.12, 200), "SONY": (1.04, 100)}


def camera_gain(path: str):
    """-> (gain, Beschreibung) oder (None, '') wenn Kamera/ISO unbekannt (dann Auto-Gain)."""
    if not is_raw(path):
        return 1.0, "Bild (kein RAW)"
    try:
        with rawpy.imread(path) as raw:
            t = raw.extract_thumb()
        if t.format != rawpy.ThumbFormat.JPEG:
            return None, ""
        ex = Image.open(io.BytesIO(t.data)).getexif()
        make = str(ex.get(0x010F, "")).upper()
        iso = ex.get_ifd(0x8769).get(0x8827)
        for name, (k, base) in CAMERA_K.items():
            if name in make:
                scale = min(1.0, float(iso) / base) if iso else 1.0
                return float(2.0 ** k * scale), f"{name.title()} ISO {iso}"
    except Exception:  # noqa: BLE001
        pass
    return None, ""
