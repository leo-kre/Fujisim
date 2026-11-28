"""Farbraeume, Matrizen, Luma-Gewichte, sRGB-Kurve und Farbtemperatur-Gains.

Pipeline fuer die offiziellen Fuji-LUTs (F-Log2C / F-Gamut C -> Rec.709 + Film-Look):
Kamera-RAW (ProPhoto, linear) -> F-Gamut C (linear) -> F-Log2 -> LUT (der F-Log2-Teil steckt in kernels.k_lut_look).
"""
from __future__ import annotations

import numpy as np

# --- Farbraeume ---
D65 = (0.3127, 0.3290)
D50 = (0.3457, 0.3585)
SRGB_PRIM = [(0.64, 0.33), (0.30, 0.60), (0.15, 0.06)]
PROPHOTO_PRIM = [(0.7347, 0.2653), (0.1596, 0.8404), (0.0366, 0.0001)]
FGAMUTC_PRIM = [(0.7347, 0.2653), (0.0263, 0.9737), (0.1173, -0.0224)]  # Data Sheet


def _xyz(x, y):
    return np.array([x / y, 1.0, (1 - x - y) / y])


def rgb_to_xyz(prim, white) -> np.ndarray:
    m = np.stack([_xyz(*p) for p in prim], axis=1)
    s = np.linalg.solve(m, _xyz(*white))
    return m * s


BRADFORD = np.array([[0.8951, 0.2664, -0.1614], [-0.7502, 1.7135, 0.0367], [0.0389, -0.0685, 1.0296]])


def adaptation(src_white, dst_white) -> np.ndarray:
    ls = BRADFORD @ _xyz(*src_white)
    ld = BRADFORD @ _xyz(*dst_white)
    return np.linalg.inv(BRADFORD) @ np.diag(ld / ls) @ BRADFORD


_PRO_XYZ = adaptation(D50, D65) @ rgb_to_xyz(PROPHOTO_PRIM, D50)
_SRGB_XYZ = rgb_to_xyz(SRGB_PRIM, D65)
_FGC_XYZ = rgb_to_xyz(FGAMUTC_PRIM, D65)

# libraw liefert ProPhoto mit weissgleicher Normierung -> Neutral bleibt neutral
PRO_TO_FGC = (np.linalg.inv(_FGC_XYZ) @ _PRO_XYZ).astype(np.float32)
PRO_TO_SRGB = (np.linalg.inv(_SRGB_XYZ) @ _PRO_XYZ).astype(np.float32)
LUMA_SRGB = _SRGB_XYZ[1].astype(np.float32)
LUMA_FGC = _FGC_XYZ[1].astype(np.float32)
# Luma-Gewichte der Anzeige (sRGB/Rec.709) - die EINE Definition fuer alle Stufen
LUMA = np.array([0.2126, 0.7152, 0.0722], np.float32)


# --- Weissabgleich ueber Farbtemperatur ---
def kelvin_to_xy(t: float):
    t = float(np.clip(t, 1700, 24000))
    if t <= 4000:
        x = -0.2661239e9 / t ** 3 - 0.2343589e6 / t ** 2 + 0.8776956e3 / t + 0.179910
    else:
        x = -3.0258469e9 / t ** 3 + 2.1070379e6 / t ** 2 + 0.2226347e3 / t + 0.240390
    if t <= 2222:
        y = -1.1063814 * x ** 3 - 1.34811020 * x ** 2 + 2.18555832 * x - 0.20219683
    elif t <= 4000:
        y = -0.9549476 * x ** 3 - 1.37418593 * x ** 2 + 2.09137015 * x - 0.16748867
    else:
        y = 3.0817580 * x ** 3 - 5.87338670 * x ** 2 + 3.75112997 * x - 0.37001483
    return x, y


def kelvin_gains(kelvin: float, ref: float = 5500.0) -> np.ndarray:
    """RGB-Gains (Grün=1), die Licht der Farbtemperatur `kelvin` neutral machen,
    ausgehend von tageslichtbalancierten Daten."""
    def white(k):
        return np.linalg.solve(_SRGB_XYZ, _xyz(*kelvin_to_xy(k)))
    g = white(ref) / white(kelvin)
    return (g / g[1]).astype(np.float32)
