"""Kern: haelt genau EIN Bild (ImageSession), rendert beliebige Ausschnitte in Zielaufloesung.

* Pyramide aus linearen uint16-Stufen (1/1, 1/2, 1/4, ...): je nach Zoom wird die passende
  Stufe verwendet -> Vorschauqualitaet haengt vom sichtbaren Bereich ab.
* render() liefert nur den sichtbaren Ausschnitt (Groesse ~ Bildschirmpixel), egal wie gross das Foto ist.
* Export arbeitet kachelweise (geringer Speicherbedarf).
"""
from __future__ import annotations

import math
import zlib
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PIL import Image

from . import luts, raw_io
from .pipeline import Ctx, margin_px, process_region
from .settings import EditSettings
from .stages import denoise, geometry

_pool = ThreadPoolExecutor(3)
CAP_DEEP_ZOOM_MARGIN = True   # ab 2x Zoom nie mehr Kontextrand als bei 2x
BILINEAR = Image.Resampling.BILINEAR


def seed_for(path: str) -> int:
    return zlib.crc32(path.encode()) & 0x7FFFFFFF


def _down2(a: np.ndarray) -> np.ndarray:
    h2, w2 = a.shape[0] // 2, a.shape[1] // 2
    b = a[: h2 * 2, : w2 * 2].astype(np.uint32)
    return ((b[0::2, 0::2] + b[1::2, 0::2] + b[0::2, 1::2] + b[1::2, 1::2] + 2) >> 2).astype(np.uint16)


class ImageSession:
    """Das aktuell bearbeitete Bild. Alles andere wird nicht im Speicher gehalten."""

    def __init__(self, path: str):
        self.path = path
        self.levels: dict[int, np.ndarray] = {}
        self.W = self.H = 0
        self.gain = 1.0
        self.ratio = None
        self.seed = seed_for(path)
        self.gain_info = ""
        self.draft = False
        self.nr_stats = None       # global ueber 3x3 Stichproben gemessen (_ensure_nr_stats) -> Vorschau und Export gleich
        self._nr_key = None

    # ---- Laden ----
    @staticmethod
    def open_fast(path: str) -> "ImageSession":
        """Halbe Aufloesung (ohne Demosaicing-Aufwand): sofort editierbar."""
        s = ImageSession(path)
        rgb, s.ratio = raw_io._decode(path, half=True)
        s.levels[1] = rgb
        s.W, s.H = rgb.shape[1] * 2, rgb.shape[0] * 2
        cg, s.gain_info = raw_io.camera_gain(path)
        s.gain = cg if cg else raw_io.auto_gain(rgb[::2, ::2])
        if not cg:
            s.gain_info = "Auto (Kamera unbekannt)"
        s._build(1)
        return s

    def _install(self, rgb, ratio, draft: bool) -> None:
        """Pyramide aus `rgb` bauen und atomar einsetzen."""
        lv = {0: rgb}
        a = rgb
        for k in range(1, 7):
            if min(a.shape[:2]) < 400:
                break
            a = _down2(a)
            lv[k] = a
        self.W, self.H = rgb.shape[1], rgb.shape[0]
        self.ratio = ratio
        self.draft = draft
        self._nr_key = None        # Rauschwerte neu messen: das Zwischenbild hatte anderes Rauschen
        self.levels = lv  # atomar ersetzen

    def load_draft(self) -> None:
        """Schnelles Vollbild (bilineares Demosaicing): macht Zoom > 50 % sofort scharf genug, bis load_full fertig ist."""
        rgb, ratio = raw_io.decode_draft(self.path)
        self._install(rgb, ratio, draft=True)

    def load_full(self, background: bool = False) -> None:
        """Volle Aufloesung nachladen. `background`: Entwicklung im Unterprozess (Oberflaeche bleibt fluessig)."""
        dec = raw_io.decode_background if background else raw_io._decode
        rgb, ratio = dec(self.path, half=False)
        self._install(rgb, ratio, draft=False)

    @property
    def has_full(self) -> bool:
        return 0 in self.levels and not self.draft

    def _build(self, start: int) -> None:
        a = self.levels[start]
        for k in range(start + 1, 7):
            if min(a.shape[:2]) < 400:
                break
            a = _down2(a)
            self.levels[k] = a

    # ---- Ausschnitt in Ausgabeaufloesung holen ----
    def _extract(self, z: float, xa: int, ya: int, w: int, h: int) -> np.ndarray:
        levels = self.levels
        want = max(0, int(math.floor(math.log2(1.0 / z)))) if z < 1 else 0
        keys = sorted(levels)
        L = next((k for k in keys if k >= want), keys[-1])
        arr = levels[L]
        Hl, Wl = arr.shape[:2]
        f = z * (2 ** L)  # Ausgabepixel pro Level-Pixel
        lx0, lx1 = xa / f, (xa + w) / f
        ly0, ly1 = ya / f, (ya + h) / f
        ix0, iy0 = max(0, int(math.floor(lx0)) - 1), max(0, int(math.floor(ly0)) - 1)
        ix1, iy1 = min(Wl, int(math.ceil(lx1)) + 1), min(Hl, int(math.ceil(ly1)) + 1)
        crop = arr[iy0:iy1, ix0:ix1]
        cw, chh = crop.shape[1], crop.shape[0]
        box = (min(max(lx0 - ix0, 0.0), cw - 1e-3), min(max(ly0 - iy0, 0.0), chh - 1e-3),
               min(max(lx1 - ix0, 1e-3), cw), min(max(ly1 - iy0, 1e-3), chh))

        def one(c):
            im = Image.fromarray(crop[..., c].astype(np.float32))
            return np.array(im.resize((w, h), BILINEAR, box=box))

        chans = list(_pool.map(one, range(3)))
        out = np.stack(chans, -1)
        out *= np.float32(1.0 / 65535.0)
        return out

    def _region_lin(self, s: EditSettings, z: float, xa: int, ya: int, w: int, h: int) -> np.ndarray:
        if geometry.is_identity(s):
            return self._extract(z, xa, ya, w, h)
        sw, sh = self.W * z, self.H * z
        bbox = geometry.source_bbox(s, sw, sh, z, xa, ya, w, h)
        src = self._extract(z, *bbox)
        return geometry.warp(src, s, sw, sh, z, bbox, xa, ya, w, h)

    def _apply_spots(self, lin, s, z, xa, ya, iw, ih):
        """Retusche: Quelle klonen (ggf. auf Zielfarbe angleichen). Patches werden global geholt -> kachelunabhaengig."""
        h, w, _ = lin.shape
        long = max(iw, ih)
        out = None
        for sp in s.spots:
            r = max(sp["r"] * long, 2.0)
            R = int(math.ceil(r * 1.3))
            n = 2 * R
            dx0 = int(round(sp["x"] * iw - R))
            dy0 = int(round(sp["y"] * ih - R))
            if dx0 + n <= xa or dx0 >= xa + w or dy0 + n <= ya or dy0 >= ya + h:
                continue
            dx0, dy0 = min(max(dx0, 0), max(iw - n, 0)), min(max(dy0, 0), max(ih - n, 0))
            sx0 = min(max(int(round(sp["sx"] * iw - R)), 0), max(iw - n, 0))
            sy0 = min(max(int(round(sp["sy"] * ih - R)), 0), max(ih - n, 0))
            nw, nh = min(n, iw - dx0), min(n, ih - dy0)
            src = self._region_lin(s, z, sx0, sy0, nw, nh)
            dst = self._region_lin(s, z, dx0, dy0, nw, nh)
            yy, xx = np.mgrid[:nh, :nw].astype(np.float32)
            d = np.hypot(xx + 0.5 - (sp["x"] * iw - dx0), yy + 0.5 - (sp["y"] * ih - dy0)) / r
            t = np.clip((d - 0.7) / 0.3, 0, 1)
            alpha = (1 - t * t * (3 - 2 * t))[..., None].astype(np.float32)
            if sp.get("mode", "heal") == "heal":
                ring = ((d > 0.9) & (d < 1.25))[..., None]
                if ring.any():
                    cnt = ring.sum()
                    off = ((dst * ring).sum((0, 1)) - (src * ring).sum((0, 1))) / cnt
                    src = np.maximum(src + off.astype(np.float32), 0)
            patch = dst + (src - dst) * alpha
            if out is None:
                out = lin.copy()
            ix0, iy0 = max(dx0, xa), max(dy0, ya)
            ix1, iy1 = min(dx0 + nw, xa + w), min(dy0 + nh, ya + h)
            if ix1 > ix0 and iy1 > iy0:
                out[iy0 - ya: iy1 - ya, ix0 - xa: ix1 - xa] = patch[iy0 - dy0: iy1 - dy0, ix0 - dx0: ix1 - dx0]
        return lin if out is None else out

    def auto_white(self):
        """Grau-Welt-Schaetzung (lineare Werte vor WB) ohne Ausreisser; None wenn nicht moeglich."""
        a = self.levels[max(self.levels)].astype(np.float32)[::2, ::2] / 65535.0
        px = a.reshape(-1, 3)
        y = px.mean(1)
        ok = (y > 0.03) & (px.max(1) < 0.95)
        if ok.sum() < 100:
            return None
        px, y = px[ok], y[ok]
        lo, hi = np.percentile(y, [10, 90])
        sel = px[(y >= lo) & (y <= hi)]
        return sel.mean(0)

    def sample_linear(self, s: EditSettings, x: float, y: float, r: int = 4):
        """Medianwert (linear, vor WB) eines (2r+1)^2-Feldes um (x, y) im Ausgabegitter bei Zoom 1."""
        ow, oh = self.out_size(s)
        xa, ya = int(min(max(x - r, 0), ow - 1)), int(min(max(y - r, 0), oh - 1))
        w, h = min(2 * r + 1, ow - xa), min(2 * r + 1, oh - ya)
        lin = self._region_lin(s, 1.0, xa, ya, w, h)
        return np.median(lin.reshape(-1, 3), axis=0)

    def measure_noise(self, s: EditSettings, z: float, iw: int, ih: int, size: int = 768):
        """Rauschwerte der Farbrauschreduzierung global schaetzen: 3x3 verteilte Stichproben des fertigen Bildes."""
        if s.cnr <= 0 and s.lnr <= 0:
            return None
        tiles = []
        for fy in (0.2, 0.5, 0.8):
            for fx in (0.2, 0.5, 0.8):
                w, h = min(size, iw), min(size, ih)
                xa = int(min(max(fx * iw - w / 2, 0), iw - w)) // 32 * 32
                ya = int(min(max(fy * ih - h / 2, 0), ih - h)) // 32 * 32
                tiles.append(self._region_lin(s, z, xa, ya, min(w, iw - xa), min(h, ih - ya)))
        return denoise.noise_stats(tiles, s.cnr, s.cnr_edge, z, s.lnr)

    def _ensure_nr_stats(self, s: EditSettings, z: float, iw: int, ih: int) -> None:
        """Haelt self.nr_stats aktuell: dieselbe global gemessene Schwelle fuer Vorschau UND Export,
        statt (wie frueher) in der Vorschau je Kachel neu und im Export einmal global zu schaetzen."""
        if s.cnr <= 0 and s.lnr <= 0:
            self.nr_stats, self._nr_key = None, None
            return
        key = (round(z, 4), s.cnr, s.cnr_edge, s.lnr, s.hotpix, s.angle, s.rot90, s.flip_h, s.flip_v,
               round(s.crop_x, 6), round(s.crop_y, 6), round(s.crop_w, 6), round(s.crop_h, 6))
        if key != self._nr_key:
            self.nr_stats = self.measure_noise(s, z, iw, ih)
            self._nr_key = key

    # ---- Rendern ----
    def out_size(self, s: EditSettings) -> tuple[int, int]:
        """Groesse des bearbeiteten Bildes (nach Drehen/Zuschnitt) bei Zoom 1."""
        return geometry.out_size(s, self.W, self.H)

    def render(self, s: EditSettings, z: float, X0: int, Y0: int, cw: int, ch: int) -> np.ndarray:
        """Ausschnitt [X0,X0+cw) x [Y0,Y0+ch) im Ausgabegitter (Ergebnisbild = out_size * z)."""
        ow, oh = self.out_size(s)
        Wz, Hz = ow * z, oh * z
        iw, ih = max(1, int(round(Wz))), max(1, int(round(Hz)))
        X0, Y0 = max(0, X0), max(0, Y0)
        cw, ch = min(cw, iw - X0), min(ch, ih - Y0)
        self._ensure_nr_stats(s, z, iw, ih)
        m = margin_px(s, max(Wz, Hz))
        # Die Kontextraender (Unschaerfe-Effekte ~ lange Kante) wachsen mit dem Zoom - bei 8x waeren es ~80 MP fuer 1 MP
        # Sichtbares. Ab dem Rand, der bei 2x noetig waere, aendert mehr Kontext das Bild um <= 1 Stufe (gemessen) -> kappen.
        if CAP_DEEP_ZOOM_MARGIN and z > 2.0 and not (s.oldlens_blur or s.oldlens_swirl):   # Swirl/Randunschaerfe brauchen den vollen Rand
            m = min(m, margin_px(s, 2.0 * max(self.W, self.H)))
        xa, ya = max(0, X0 - m), max(0, Y0 - m)
        if s.cnr > 0 or s.lnr > 0:       # Kachelursprung auf festes Raster -> identische Skalenzerlegung in allen Kacheln
            xa, ya = xa // 32 * 32, ya // 32 * 32
        xb, yb = min(iw, X0 + cw + m), min(ih, Y0 + ch + m)
        ctx = Ctx(z, iw, ih, xa, ya, self.seed, self.gain, self.ratio, self.nr_stats)
        lin = self._region_lin(s, z, xa, ya, xb - xa, yb - ya)
        if s.spots:
            lin = self._apply_spots(lin, s, z, xa, ya, iw, ih)
        out = process_region(lin, s, ctx, luts.official_lut(s.sim), luts.get_lut(s.lut_path))
        return out[Y0 - ya: Y0 - ya + ch, X0 - xa: X0 - xa + cw]
