"""Weitere Bearbeitungen: HSL-Mixer, Lichter/Schatten, Objektivkorrektur, lokale Masken, Hot-Pixel.

Koordinaten von Masken/Spots sind Anteile des Ausgabebildes (nach Zuschnitt) -> unabhaengig von Zoom und Export.
"""
from __future__ import annotations

import math

import numpy as np

from .effects import blur, smoothstep

F32 = np.float32
from ..color import LUMA

HSL_BANDS = ["Rot", "Orange", "Gelb", "Grün", "Aqua", "Blau", "Violett", "Magenta"]
HSL_CENTERS = np.array([0, 30, 60, 120, 180, 240, 280, 320], np.float32)
HSL_WIDTH = np.array([40, 30, 45, 70, 55, 60, 45, 55], np.float32)      # halbe Breite (Grad)


# ------------------------------------------------------------------ HSL
def has_hsl(s) -> bool:
    return any(any(v) for v in s.hsl.values())


def hsl_mix(e: np.ndarray, s) -> np.ndarray:
    """e: display-referenziert 0..1 (h,w,3). Farbton/Saettigung/Luminanz je Farbband."""
    e = np.clip(e, 0, 1).astype(F32)
    mx, mn = e.max(-1), e.min(-1)
    d = mx - mn
    sat = d / np.maximum(mx, 1e-5)
    r, g, b = e[..., 0], e[..., 1], e[..., 2]
    dd = np.maximum(d, 1e-6)
    h = np.where(mx == r, ((g - b) / dd) % 6, np.where(mx == g, (b - r) / dd + 2, (r - g) / dd + 4)) * 60.0
    h = h.astype(F32)
    dh = np.zeros_like(h)
    ds = np.zeros_like(h)
    dl = np.zeros_like(h)
    wsum = np.zeros_like(h)
    ws = []
    for i, name in enumerate(HSL_BANDS):
        dist = np.abs(((h - HSL_CENTERS[i] + 180.0) % 360.0) - 180.0)
        w = np.clip(1.0 - dist / HSL_WIDTH[i], 0, 1)
        w = w * w * (3 - 2 * w)
        ws.append(w)
        wsum += w
    wsum = np.maximum(wsum, 1.0)
    for w, name in zip(ws, HSL_BANDS):
        hh, ss, ll = s.hsl.get(name, (0, 0, 0))
        if not (hh or ss or ll):
            continue
        w = w / wsum
        dh += w * hh * 0.30          # +-100 -> +-30 Grad
        ds += w * ss / 100.0
        dl += w * ll / 100.0
    # nur farbige Pixel beeinflussen (Grau hat keinen Farbton)
    chroma_w = np.clip(sat * 4.0, 0, 1)
    h2 = (h + dh * chroma_w) % 360.0
    s2 = np.clip(sat * (1.0 + ds * chroma_w), 0, 1)
    v2 = np.clip(mx * (1.0 + 0.5 * dl * chroma_w), 0, 1)
    # HSV -> RGB
    c = v2 * s2
    hp = h2 / 60.0
    x = c * (1 - np.abs(hp % 2 - 1))
    m = v2 - c
    z = np.zeros_like(c)
    i = np.floor(hp).astype(np.int32) % 6
    rr = np.choose(i, [c, x, z, z, x, c])
    gg = np.choose(i, [x, c, c, x, z, z])
    bb = np.choose(i, [z, z, x, c, c, x])
    return (np.stack([rr, gg, bb], -1) + m[..., None]).astype(F32)


# ------------------------------------------------------------------ Lichter / Schatten
def tone_recovery(e: np.ndarray, highlights: float, shadows: float, long_px: float) -> np.ndarray:
    """Lokal (Maske aus unscharfer Helligkeit) -> kein flaches Bild. e: display 0..1."""
    e = np.clip(e, 0, 1).astype(F32)
    y = e @ LUMA
    base = blur(y, max(1.0, 0.012 * long_px))
    ev = np.zeros_like(y)
    if shadows:
        ev += (1.3 * shadows / 100.0) * (1.0 - smoothstep(base, 0.02, 0.6))
    if highlights:
        ev += (1.0 * highlights / 100.0) * smoothstep(base, 0.4, 1.0)
    return np.clip(e * np.exp2(ev)[..., None], 0, 1).astype(F32)


# ------------------------------------------------------------------ Objektiv
def lens_frame(s, ctx):
    """Mitte der Arbeitsflaeche und Normradius (halbe Diagonale) in Ausgabepixeln (globale Koordinaten)."""
    cw = ctx.full_w / max(s.crop_w, 1e-6)
    chh = ctx.full_h / max(s.crop_h, 1e-6)
    cx = (0.5 - s.crop_x) / max(s.crop_w, 1e-6) * ctx.full_w
    cy = (0.5 - s.crop_y) / max(s.crop_h, 1e-6) * ctx.full_h
    return cx, cy, math.hypot(cw, chh) / 2.0


def has_lens(s) -> bool:
    return bool(s.lens_vig or s.lens_dist or s.lens_ca)


def lens_margin(s, long_px: float) -> int:
    if not (s.lens_dist or s.lens_ca):
        return 0
    return int(0.12 * 0.6 * long_px * abs(s.lens_dist) / 100.0 + 0.005 * 0.6 * long_px * abs(s.lens_ca) / 100.0) + 4


def lens_correct(lin: np.ndarray, s, ctx) -> np.ndarray:
    from scipy.ndimage import map_coordinates
    h, w, _ = lin.shape
    cx, cy, R = lens_frame(s, ctx)
    gx = (np.arange(w, dtype=F32) + F32(ctx.ox + 0.5 - cx))[None, :]
    gy = (np.arange(h, dtype=F32) + F32(ctx.oy + 0.5 - cy))[:, None]
    r2 = (gx * gx + gy * gy) / F32(R * R)
    out = lin
    if s.lens_vig:
        out = out * (1.0 + (s.lens_vig / 100.0) * 1.6 * r2)[..., None].astype(F32)
    if s.lens_dist or s.lens_ca:
        k = s.lens_dist / 100.0 * 0.12
        ca = s.lens_ca / 100.0 * 0.005
        res = np.empty_like(out)
        base = 1.0 - k * r2
        yy = (np.arange(h, dtype=F32))[:, None]
        xx = (np.arange(w, dtype=F32))[None, :]
        for c, f in ((0, 1.0 + ca), (1, 1.0), (2, 1.0 - ca)):
            sc = (base * f).astype(F32)
            coords = np.stack([np.broadcast_to(yy + gy * (sc - 1.0), (h, w)), np.broadcast_to(xx + gx * (sc - 1.0), (h, w))])
            res[..., c] = map_coordinates(out[..., c], coords, order=1, mode="nearest")
        out = res
    return out.astype(F32)


# ------------------------------------------------------------------ Hot-Pixel
def remove_hot_pixels(lin: np.ndarray, z: float) -> np.ndarray:
    from scipy.ndimage import median_filter
    if z < 0.5:
        return lin
    out = lin.copy()
    for c in range(3):
        ch = lin[..., c]
        med = median_filter(ch, size=3, mode="nearest")
        hot = ch > med * 2.5 + 0.01
        out[..., c] = np.where(hot, med, ch)
    return out


# ------------------------------------------------------------------ Lokale Masken
def mask_alpha(m: dict, h: int, w: int, ctx) -> np.ndarray:
    ox, oy, fw, fh = ctx.ox, ctx.oy, ctx.full_w, ctx.full_h
    long = max(fw, fh)
    X = (np.arange(w, dtype=F32) + F32(ox + 0.5))[None, :]
    Y = (np.arange(h, dtype=F32) + F32(oy + 0.5))[:, None]
    kind = m.get("kind", "linear")
    if kind == "linear":
        x0, y0, x1, y1 = m["x0"] * fw, m["y0"] * fh, m["x1"] * fw, m["y1"] * fh
        dx, dy = x1 - x0, y1 - y0
        L2 = max(dx * dx + dy * dy, 1e-6)
        t = np.clip(((X - x0) * dx + (Y - y0) * dy) / L2, 0, 1)
        a = 1.0 - t * t * (3 - 2 * t)
    elif kind in ("radial", "ellipse"):
        cx, cy = m["cx"] * fw, m["cy"] * fh
        rx, ry = max(m["rx"] * long, 1.0), max(m["ry"] * long, 1.0)
        ang = math.radians(m.get("angle", 0.0))
        ca, sa = math.cos(ang), math.sin(ang)
        u = (X - cx) * ca + (Y - cy) * sa
        v = -(X - cx) * sa + (Y - cy) * ca
        r = np.sqrt((u / rx) ** 2 + (v / ry) ** 2)
        f = min(max(m.get("feather", 0.5), 0.0), 1.0)
        a = 1.0 - smoothstep(r, 1.0 - f, 1.0)
    else:   # brush
        rad = max(m.get("radius", 0.03) * long, 1.0)
        f = min(max(m.get("feather", 0.5), 0.0), 1.0)
        a = np.zeros((h, w), F32)
        step = max(rad * 0.25, 1.0)
        stamps = []
        for pts in m.get("strokes", []):
            for i, p in enumerate(pts):
                q = pts[i - 1] if i else None
                if q is None:
                    stamps.append((p[0] * fw, p[1] * fh))
                else:
                    x0, y0, x1, y1 = q[0] * fw, q[1] * fh, p[0] * fw, p[1] * fh
                    n = max(1, int(math.hypot(x1 - x0, y1 - y0) / step))
                    for k in range(1, n + 1):
                        stamps.append((x0 + (x1 - x0) * k / n, y0 + (y1 - y0) * k / n))
        for sx, sy in stamps:
            if sx + rad < ox or sx - rad > ox + w or sy + rad < oy or sy - rad > oy + h:
                continue
            xa, xb = max(0, int(sx - rad - ox)), min(w, int(sx + rad - ox) + 2)
            ya, yb = max(0, int(sy - rad - oy)), min(h, int(sy + rad - oy) + 2)
            d = np.sqrt((X[:, xa:xb] - sx) ** 2 + (Y[ya:yb] - sy) ** 2) / rad
            np.maximum(a[ya:yb, xa:xb], 1.0 - smoothstep(d, 1.0 - f, 1.0), out=a[ya:yb, xa:xb])
    if m.get("invert"):
        a = 1.0 - a
    return (a * float(m.get("amount", 1.0))).astype(F32)


def apply_masks(x: np.ndarray, s, ctx) -> np.ndarray:
    """x: linear RGB nach WB (h,w,3). Belichtung, Temperatur, Tint, Saettigung je Maske."""
    h, w, _ = x.shape
    for m in s.masks:
        if not m.get("on", True):
            continue
        ev, temp, tint, sat = m.get("ev", 0.0), m.get("temp", 0.0), m.get("tint", 0.0), m.get("sat", 0.0)
        if not (ev or temp or tint or sat):
            continue
        a = mask_alpha(m, h, w, ctx)[..., None]
        gain = np.array([2 ** (0.5 * temp / 100.0), 2 ** (-0.3 * tint / 100.0), 2 ** (-0.5 * temp / 100.0)], F32)
        g = np.exp2(a * (ev + np.log2(gain)[None, None, :]))
        x = x * g
        if sat:
            y = (x @ LUMA)[..., None]
            x = y + (x - y) * (1.0 + a * sat / 100.0)
    return np.maximum(x, 0).astype(F32)
