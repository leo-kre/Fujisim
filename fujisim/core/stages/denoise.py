"""Farbrauschreduzierung (Chroma-Denoise), angelehnt an darktables "astrophoto denoise".

Ablauf (auf linearen Daten, vor Weissabgleich/Look):
  1. Varianzstabilisierung (Wurzel): Photonenrauschen wird ~konstant -> eine Schwelle passt in Licht und Schatten.
  2. Y0U0V0-Zerlegung: Y = (R+G+B)/3, U = (R-B)/2, V = (R-2G+B)/4. Nur U/V (Farbe) werden veraendert, Y bleibt exakt.
  3. U/V werden in Skalen (Gauss-Differenzbaender, sigma 1..32 px) zerlegt. Jedes Band wird weich geschwellt;
     die Schwelle kommt aus dem Rauschen des Bandes selbst (robuster MAD-Schaetzer) -> adaptiv, ohne ISO-Wissen.
  4. Kantenschutz: wo das Helligkeitsband derselben Skala eine Kante zeigt, wird die Schwelle abgesenkt,
     damit echte Farbkanten (Sterne, Kanten) nicht ausbluten.
Alle Radien skalieren mit dem Zoom, damit Vorschau und Export gleich aussehen.
"""
from __future__ import annotations

import numpy as np

from .effects import blur

F32 = np.float32
VST_OFFSET = 0.002          # kleiner Offset: Wurzel bleibt im Dunkeln stabil (Ausleserauschen)
BASE_SIGMA = 1.0            # feinste Skala in Originalpixeln; danach Verdopplung
LEVELS = 6                  # sigma 1,2,4,8,16,32
MAX_RADIUS_PX = 100         # Kontext, den process_region um den Ausschnitt braucht
THRESH_K = 3.0              # Schwelle bei Staerke 1 in Vielfachen des Rauschens
MIN_Z = 0.02


def margin(strength: float) -> int:
    return MAX_RADIUS_PX if strength > 0 else 0


def _mad_sigma(b: np.ndarray) -> float:
    sub = b[::3, ::3]
    return float(1.4826 * np.median(np.abs(sub))) + 1e-7


def _soft(b: np.ndarray, t) -> np.ndarray:
    a = np.abs(b) - t
    np.maximum(a, 0, out=a)
    return np.copysign(a, b).astype(F32)


def denoise_chroma(lin: np.ndarray, strength: float, edge: float, z: float,
                   stats: list | None = None, collect: list | None = None, luma: float = 0.0) -> np.ndarray:
    """lin: float32 (h,w,3) linear. strength 0..1, edge (Kantenschutz) 0..1, z: Ausgabepixel je Originalpixel.

    stats: feste Rauschwerte je Band (aus noise_stats) -> Ergebnis haengt nicht vom Ausschnitt ab (Export).
    collect: Liste, in die die gemessenen Rauschwerte je Band angehaengt werden (nur Messung, kein Ergebnis noetig)."""
    if (strength <= 0 and luma <= 0) or z < MIN_Z or min(lin.shape[:2]) < 8:
        return lin
    ze = min(z, 1.0)
    sigmas = [BASE_SIGMA * 2 ** k * ze for k in range(LEVELS)]
    sigmas = [s for s in sigmas if s >= 0.5]
    if not sigmas:
        return lin

    v = np.sqrt(np.maximum(lin, 0) + F32(VST_OFFSET)).astype(F32)
    r, g, b = v[..., 0], v[..., 1], v[..., 2]
    Y = (r + g + b) * F32(1 / 3)
    uv = np.stack([(r - b) * F32(0.5), (r - 2 * g + b) * F32(0.25)], -1)

    # Zerlegung von UV und Y in Baender
    low_c, low_y = uv, Y
    out_c = np.zeros_like(uv)
    out_y = np.zeros_like(Y)
    for k, sg in enumerate(sigmas):
        nxt_c = blur(low_c, sg)
        nxt_y = blur(low_y, sg)
        band_c = low_c - nxt_c
        band_y = low_y - nxt_y
        if stats is not None:
            sy, sc = stats[k]
        else:
            sy, sc = _mad_sigma(band_y), [_mad_sigma(band_c[..., c]) for c in range(2)]
        if collect is not None:
            collect.append((sy, sc))
        # Kanten-Mass 0..1 (geglaettet), wo die Helligkeit auf dieser Skala stark variiert
        ed = blur(np.abs(band_y), max(sg, 0.8)) / (3.0 * sy)
        prot = np.clip(ed, 0, 1) * edge
        for c in range(2):
            if strength > 0:
                thr_c = (1.0 - prot) * F32(THRESH_K * strength * sc[c])
                out_c[..., c] += _soft(band_c[..., c], thr_c)
            else:
                out_c[..., c] += band_c[..., c]
        if luma > 0 and k < 3:           # Helligkeitsrauschen: nur feine Skalen, Kanten teilweise geschuetzt
            out_y += _soft(band_y, (1.0 - 0.6 * prot) * F32(THRESH_K * luma * sy))
        else:
            out_y += band_y
        low_c, low_y = nxt_c, nxt_y
    uv_d = out_c + low_c        # geschwellte Baender + Rest
    Y = out_y + low_y if luma > 0 else Y

    U, V = uv_d[..., 0], uv_d[..., 1]
    base = Y + V * F32(2 / 3)
    nr = base + U
    ng = Y - V * F32(4 / 3)
    nb = base - U
    res = np.stack([nr, ng, nb], -1)
    np.maximum(res, np.sqrt(F32(VST_OFFSET)), out=res)
    res = res * res - F32(VST_OFFSET)
    np.maximum(res, 0, out=res)
    return res.astype(F32)


def noise_stats(tiles: list, strength: float, edge: float, z: float, luma: float = 0.0) -> list | None:
    """Messt das Rauschen je Band ueber mehrere Stichproben-Ausschnitte (Median) -> globale Schwellen fuer alle Kacheln."""
    runs = []
    for t in tiles:
        col: list = []
        denoise_chroma(t, max(strength, 1e-3) if luma > 0 else strength, edge, z, collect=col, luma=luma)
        if col:
            runs.append(col)
    if not runs:
        return None
    out = []
    for k in range(min(len(r) for r in runs)):
        sy = float(np.median([r[k][0] for r in runs]))
        sc = [float(np.median([r[k][1][c] for r in runs])) for c in range(2)]
        out.append((sy, sc))
    return out
