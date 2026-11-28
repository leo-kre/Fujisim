"""Szene aus der Provia-Kachel ueber unser Provia-Modell invertieren, dann jede andere Sim vorwaerts rechnen und gegen ihre Kachel messen."""
import os, sys, numpy as np
from PIL import Image
from scipy.interpolate import LinearNDInterpolator, NearestNDInterpolator
from scipy.ndimage import gaussian_filter

def rgb2lab(c):
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    M = np.array([[0.4124564, 0.3575761, 0.1804375], [0.2126729, 0.7151522, 0.0721750], [0.0193339, 0.1191920, 0.9503041]])
    xyz = c @ M.T / np.array([0.95047, 1.0, 1.08883])
    f = np.where(xyz > 216 / 24389, np.cbrt(xyz), (24389 / 27 * xyz + 16) / 116)
    return np.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], -1)


def deltaE_ciede2000(a, b):
    L1, a1, b1 = a[..., 0], a[..., 1], a[..., 2]
    L2, a2, b2 = b[..., 0], b[..., 1], b[..., 2]
    C1, C2 = np.hypot(a1, b1), np.hypot(a2, b2)
    Cb = (C1 + C2) / 2
    G = 0.5 * (1 - np.sqrt(Cb ** 7 / (Cb ** 7 + 25 ** 7)))
    a1p, a2p = (1 + G) * a1, (1 + G) * a2
    C1p, C2p = np.hypot(a1p, b1), np.hypot(a2p, b2)
    h1p, h2p = np.degrees(np.arctan2(b1, a1p)) % 360, np.degrees(np.arctan2(b2, a2p)) % 360
    dL, dC = L2 - L1, C2p - C1p
    dh = h2p - h1p
    dh = np.where(dh > 180, dh - 360, np.where(dh < -180, dh + 360, dh))
    dh = np.where(C1p * C2p == 0, 0, dh)
    dH = 2 * np.sqrt(C1p * C2p) * np.sin(np.radians(dh) / 2)
    Lb, Cpb = (L1 + L2) / 2, (C1p + C2p) / 2
    hs = h1p + h2p
    hb = np.where(np.abs(h1p - h2p) > 180, (hs + 360) / 2, hs / 2)
    hb = np.where(C1p * C2p == 0, hs, hb)
    T = 1 - 0.17 * np.cos(np.radians(hb - 30)) + 0.24 * np.cos(np.radians(2 * hb)) + 0.32 * np.cos(np.radians(3 * hb + 6)) - 0.20 * np.cos(np.radians(4 * hb - 63))
    Sl = 1 + 0.015 * (Lb - 50) ** 2 / np.sqrt(20 + (Lb - 50) ** 2)
    Sc, Sh = 1 + 0.045 * Cpb, 1 + 0.015 * Cpb * T
    Rt = -2 * np.sqrt(Cpb ** 7 / (Cpb ** 7 + 25 ** 7)) * np.sin(np.radians(60 * np.exp(-((hb - 275) / 25) ** 2)))
    return np.sqrt((dL / Sl) ** 2 + (dC / Sc) ** 2 + (dH / Sh) ** 2 + Rt * (dC / Sc) * (dH / Sh))
from fujisim.core import pipeline, luts
from fujisim.core.settings import EditSettings
from fujisim.core.pipeline import Ctx

D = os.environ.get("FUJI_SIM_REF", os.environ["TMPDIR"] + "/fx")   # Ordner mit provia.jpg, velvia.jpg, ... (Fujifilm-Learning-Centre-Bilder)
N = 33
u = np.linspace(0, 1, N)
U = np.stack(np.meshgrid(u, u, u, indexing='ij'), -1).reshape(-1, 3)
LIN = (4.0 * U ** 3).astype(np.float32)

def fwd(lin_flat, sim, extra=None):
    s = EditSettings(sim=sim, auto_exposure=False, **(extra or {}))
    a = lin_flat.reshape(1, -1, 3) if lin_flat.ndim == 2 else lin_flat
    ctx = Ctx(1, a.shape[1], a.shape[0], 0, 0, gain=1.0)
    return pipeline.process_region(a, s, ctx, luts.official_lut(sim), None).astype(np.float32)

def load(n, size=216):
    im = Image.open(f'{D}/{n}.jpg').convert('RGB').resize((size, size), Image.LANCZOS)
    return np.asarray(im, np.float32)

def run(base='provia', extra=None, sims=('velvia', 'astia', 'cc', 'pnh', 'pns', 'eterna', 'cneg')):
    SIM = {'provia': 'Provia', 'velvia': 'Velvia', 'astia': 'Astia', 'cc': 'Classic Chrome', 'pnh': 'Pro Neg. Hi',
           'pns': 'Pro Neg. Std', 'eterna': 'Eterna', 'cneg': 'Classic Neg.'}
    out = fwd(LIN, SIM[base], extra).reshape(-1, 3)
    pts = out + np.random.default_rng(0).normal(0, 1e-3, out.shape)           # Delaunay braucht allgemeine Lage
    lin_i = LinearNDInterpolator(pts, U, fill_value=np.nan)
    nn = NearestNDInterpolator(pts, U)
    tile = load(base)
    flat = tile.reshape(-1, 3)
    uu = lin_i(flat)
    bad = np.isnan(uu[:, 0])
    uu[bad] = nn(flat[bad])
    uu = np.clip(uu, 0, 1.2)
    sim = SIM[base]
    for it in range(6):                       # Newton-Verfeinerung pro Pixel (volle 3x3-Jacobi, gedaempft)
        f0 = fwd((4.0 * uu ** 3).astype(np.float32), sim, extra).reshape(-1, 3)
        r = flat - f0
        J = np.empty((len(uu), 3, 3), np.float32)
        for k in range(3):
            d = uu.copy(); d[:, k] += 0.01
            J[:, :, k] = (fwd((4.0 * d ** 3).astype(np.float32), sim, extra).reshape(-1, 3) - f0) / 0.01
        A = np.einsum('nij,nik->njk', J, J) + 1e-2 * np.eye(3)[None] * (np.einsum('nij,nij->n', J, J) / 3 + 1)[:, None, None]
        g = np.einsum('nij,ni->nj', J, r)
        uu = np.clip(uu + np.linalg.solve(A, g[..., None])[..., 0], 0, 1.3)
    scene = (4.0 * uu ** 3).astype(np.float32).reshape(tile.shape)
    rt = fwd(scene.reshape(-1, 3), SIM[base], extra).reshape(tile.shape)
    res = {}
    def de(a, b):
        la, lb = rgb2lab(gaussian_filter(a, (3, 3, 0)) / 255), rgb2lab(gaussian_filter(b, (3, 3, 0)) / 255)
        d = deltaE_ciede2000(la, lb)
        return float(np.median(d)), float((la[..., 0] - lb[..., 0]).mean()), float(np.hypot(la[..., 1], la[..., 2]).mean() - np.hypot(lb[..., 1], lb[..., 2]).mean())
    res[base + ' (Methodenboden)'] = de(rt, tile)
    for n in sims:
        pred = fwd(scene.reshape(-1, 3), SIM[n], extra).reshape(tile.shape)
        res[n] = de(pred, load(n))
    return res

if __name__ == '__main__':
    r = run()
    print(f"{'sim':26s} {'dE00 med':>9s} {'dL(pred-ref)':>13s} {'dChroma':>9s}")
    for k, (d, dl, dc) in r.items():
        print(f'{k:26s} {d:9.2f} {dl:13.2f} {dc:9.2f}')

