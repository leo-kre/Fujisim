"""Golden-Faelle: feste Eingaben x Einstellungs-Matrix -> uint8-Ausgaben.

`make_golden.py` schreibt die Referenz (tests/golden/*), `test_golden.py` vergleicht (±1 LSB).
Nur `_api()` kennt die Modulpfade des Pakets; der Rest bleibt beim Umbau unveraendert.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = Path(__file__).resolve().parent / "golden"
sys.path.insert(0, str(ROOT))
os.environ["FUJISIM_LUT_DIR"] = str(ROOT / "luts")     # reproduzierbar, unabhaengig von ~/.fujisim.json


def _api() -> SimpleNamespace:
    from fujisim.core import luts
    from fujisim.core.looks import FILMS
    from fujisim.core.session import ImageSession
    from fujisim.files.export import export_file
    from fujisim.core.settings import EditSettings, app_defaults
    from fujisim.files import presets, recipe
    return SimpleNamespace(EditSettings=EditSettings, app_defaults=app_defaults, ImageSession=ImageSession,
                           export_file=export_file, FILMS=FILMS, LUT_FILES=luts.LUT_FILES, DERIVED=luts.DERIVED,
                           apply_preset=presets.apply_preset, apply_recipe=recipe.apply_recipe,
                           recipe_text=recipe.to_text)


# ---------------------------------------------------------------- Eingaben
def chart() -> np.ndarray:
    """Synthetisches lineares Bild (uint16, 120x180): Graukeil, Farbton-Sweep, Hauttoene, gesaettigte Felder."""
    h, w = 120, 180
    img = np.zeros((h, w, 3), np.float64)
    ramp = np.linspace(0, 1, w) ** 2.2
    img[:30] = ramp[None, :, None]
    hue = np.linspace(0, 1, w)
    import colorsys
    for x in range(w):
        r, g, b = colorsys.hsv_to_rgb(hue[x], 0.85, 0.7)
        img[30:60, x] = (r, g, b)
        r, g, b = colorsys.hsv_to_rgb(hue[x], 0.35, 0.25)
        img[60:75, x] = (r, g, b)
    skin = [(0.55, 0.36, 0.28), (0.78, 0.55, 0.45), (0.33, 0.21, 0.16), (0.9, 0.72, 0.6)]
    for i, c in enumerate(skin):
        img[75:95, i * 45:(i + 1) * 45] = c
    sat = [(1, 0, 0), (0, 1, 0), (0, 0, 1), (0, 1, 1)]
    for i, c in enumerate(sat):
        img[95:120, i * 45:(i + 1) * 45] = np.array(c) * 0.8 + 0.02
    img[100:110, 150:170] = 1.0
    return (np.clip(img, 0, 1) * 65535).astype(np.uint16)


def real() -> np.ndarray:
    a = np.load(ROOT / "calibration" / "cache" / "xt2_01_lin.npy", mmap_mode="r")
    return np.ascontiguousarray(a[::6, ::6])


def session(api, img16):
    s = api.ImageSession("golden.dng")
    s.H, s.W = img16.shape[:2]
    s.levels = {0: img16}
    return s


# ---------------------------------------------------------------- Faelle
SETTINGS_MATRIX = {
    "dr200": dict(dynamic_range="DR200"), "dr400": dict(dynamic_range="DR400"),
    "tone": dict(highlight_tone=2.0, shadow_tone=-2.0), "tone2": dict(highlight_tone=-2.0, shadow_tone=4.0),
    "color": dict(color=4.0), "color-": dict(color=-4.0),
    "clarity+": dict(clarity=5.0), "clarity-": dict(clarity=-3.0),
    "sharp+": dict(sharpness=4.0), "sharp-": dict(sharpness=-4.0),
    "nr+": dict(noise_reduction=4.0),
    "grain-weak-small": dict(grain_effect="Weak", grain_size="Small"),
    "grain-strong-large": dict(grain_effect="Strong", grain_size="Large"),
    "chrome": dict(color_chrome="Strong", color_chrome_blue="Weak"),
    "chrome-weak": dict(color_chrome="Weak", color_chrome_blue="Strong"),
    "wb-daylight": dict(wb_mode="Daylight"), "wb-shade": dict(wb_mode="Shade"),
    "wb-fl2": dict(wb_mode="Fluorescent 2"), "wb-incand": dict(wb_mode="Incandescent"),
    "wb-kelvin": dict(wb_mode="Kelvin", wb_kelvin=3800.0), "wb-custom": dict(wb_mode="Custom", wb_gain_r=1.4, wb_gain_b=0.8),
    "wb-shift": dict(wb_mode="Daylight", wb_shift_r=5, wb_shift_b=-6),
    "exposure": dict(auto_exposure=False, exposure=1.0), "exposure-": dict(exposure=-1.5),
    "intensity-half": dict(intensity=0.5), "intensity-zero": dict(intensity=0.0),
    "contrast": dict(contrast=60.0), "contrast-": dict(contrast=-60.0),
    "halation-bloom": dict(halation=0.6, bloom=0.6), "vignette": dict(vignette=0.7),
    "highlights-shadows": dict(highlights=-60.0, shadows=60.0),
    "whites-blacks": dict(whites=40.0, blacks=-40.0),
    "sat-vib": dict(saturation=30.0, vibrance=50.0), "sat-": dict(saturation=-60.0),
    "hsl": dict(hsl={"Rot": [20, -30, 10], "Blau": [-30, 40, -20], "Grün": [10, 20, 0]}),
    "curves": dict(curve=[[0, 0], [0.3, 0.2], [0.7, 0.85], [1, 1]], curve_r=[[0, 0], [0.5, 0.6], [1, 1]],
                   curve_b=[[0, 0.05], [1, 0.9]]),
    "grading": dict(cg_sh_h=220.0, cg_sh_s=40.0, cg_hi_h=40.0, cg_hi_s=35.0, cg_mid_h=300.0, cg_mid_s=15.0,
                    cg_gl_l=10.0, cg_blend=60.0, cg_balance=20.0),
    "cnr": dict(cnr=0.7, cnr_edge=0.4), "lnr": dict(lnr=0.6), "hotpix": dict(hotpix=True),
    "lens": dict(lens_vig=40.0, lens_dist=30.0, lens_ca=50.0),
    "masks": dict(masks=[
        {"kind": "linear", "x0": 0.5, "y0": 0.1, "x1": 0.5, "y1": 0.9, "ev": -1.0},
        {"kind": "radial", "cx": 0.3, "cy": 0.5, "rx": 0.2, "ry": 0.2, "feather": 0.5, "ev": 0.8, "temp": 30, "sat": -20},
        {"kind": "ellipse", "cx": 0.7, "cy": 0.5, "rx": 0.2, "ry": 0.1, "feather": 0.4, "ev": -0.7, "angle": 30, "invert": True},
        {"kind": "brush", "strokes": [[[.2, .2], [.6, .5]]], "radius": .05, "feather": .5, "ev": 1.0}]),
    "spots": dict(spots=[{"x": .5, "y": .5, "r": .08, "sx": .2, "sy": .3, "mode": "heal"},
                         {"x": .8, "y": .3, "r": .06, "sx": .3, "sy": .7, "mode": "clone"}]),
    "geo-rot": dict(angle=7.5, crop_x=0.1, crop_y=0.1, crop_w=0.7, crop_h=0.7),
    "geo-flip": dict(rot90=1, flip_h=True),
    "mono-acros": dict(sim="Acros", mono_filter="yellow", mono_wc=8.0, mono_mg=-6.0),
    "mono-red": dict(sim="Acros", mono_filter="red"),
    "oldlens-blur": dict(oldlens_blur=0.7), "oldlens-swirl": dict(oldlens_swirl=0.7),
    "oldlens-all": dict(oldlens_blur=0.8, oldlens_swirl=0.6, oldlens_vig=0.7),
    "custom-lut": dict(lut_path=str(ROOT / "luts" / "PROVIA.cube"), lut_strength=0.6),
    "combo": dict(sim="Classic Chrome", grain_effect="Strong", grain_size="Large", color_chrome="Strong",
                  color_chrome_blue="Strong", clarity=-1.0, noise_reduction=-4.0, color=1.0, shadow_tone=-2.0,
                  dynamic_range="DR400", halation=0.02, bloom=0.06, contrast=100.0),
}


def sims(api) -> list[str]:
    seen = []
    for k in [*api.FILMS, *api.LUT_FILES, *api.DERIVED]:
        if k not in seen:
            seen.append(k)
    return seen


def render_cases(api=None) -> dict[str, np.ndarray]:
    api = api or _api()
    out: dict[str, np.ndarray] = {}
    inputs = {"chart": chart(), "real": real()}
    for iname, img in inputs.items():
        sess = session(api, img)
        for sim in sims(api):
            s = api.EditSettings(sim=sim, auto_exposure=False)
            out[f"sim/{iname}/{sim}"] = sess.render(s, 1.0, 0, 0, sess.W, sess.H)
    sess = session(api, inputs["real"])
    for name, kw in SETTINGS_MATRIX.items():
        base = dict(sim="Provia", auto_exposure=False)
        if "mono" in name:
            base.pop("sim")
        s = api.EditSettings(**{**base, **kw})
        ow, oh = sess.out_size(s)
        out[f"set/real/{name}"] = sess.render(s, 1.0, 0, 0, ow, oh)
    # dieselbe Matrix mit LUT-freiem Look (parametrischer Pfad) fuer die wichtigsten Regler
    for name in ("tone", "color", "chrome", "hsl", "grading", "contrast", "sat-vib"):
        s = api.EditSettings(**{**dict(sim="Neutral", auto_exposure=False), **SETTINGS_MATRIX[name]})
        out[f"param/real/{name}"] = sess.render(s, 1.0, 0, 0, sess.W, sess.H)
    # Zoom < 1, Kacheln, Kachelgrenzen mit Margin-Effekten
    s = api.EditSettings(sim="Classic Chrome", grain_effect="Strong", clarity=3.0, halation=0.3, cnr=0.4, auto_exposure=False)
    big = np.ascontiguousarray(np.load(ROOT / "calibration" / "cache" / "xt2_02_lin.npy", mmap_mode="r")[::3, ::3])
    sb = session(api, big)
    sb._build(0)
    out["zoom/half"] = sb.render(s, 0.5, 0, 0, int(sb.W * 0.5), int(sb.H * 0.5))
    iw, ih = sb.W, sb.H
    out["tile/top"] = sb.render(s, 1.0, 0, 0, iw, ih // 2)
    out["tile/bottom"] = sb.render(s, 1.0, 0, ih // 2, iw, ih - ih // 2)
    # Export (kachelweise, Resize, Farbraeume) ueber echte Datei
    from PIL import Image
    arr8 = (np.asarray(chart(), np.float32) / 257).astype(np.uint8)
    with tempfile.TemporaryDirectory() as d:
        src = str(Path(d) / "g.png")
        Image.fromarray(arr8).save(src)
        for tag, kw in {"plain": {}, "long100-p3": dict(resize=("long", 100), colorspace="Display P3"),
                        "tile": dict(tile=48)}.items():
            dst = str(Path(d) / f"{tag}.png")
            api.export_file(src, api.EditSettings(sim="Classic Chrome", grain_effect="Weak", auto_exposure=False), dst, **kw)
            out[f"export/{tag}"] = np.array(Image.open(dst).convert("RGB"))
    return out


def format_cases(api=None) -> dict:
    api = api or _api()
    res: dict = {"presets": {}, "recipes": {}}
    for f in sorted((ROOT / "presets").glob("*.json")):
        res["presets"][f.name] = asdict(api.apply_preset(api.EditSettings(), json.loads(f.read_text())))
    from fujisim.files.default_presets import DEFAULTS
    for name, text, _src, _note in DEFAULTS:
        s, applied, unknown = api.apply_recipe(api.EditSettings(), text)
        res["recipes"][name] = {"settings": asdict(s), "applied": list(applied), "unknown": list(unknown)}
    sc = {"version": 1, "settings": asdict(api.app_defaults()), "meta": {"rating": 3, "flag": "pick"}}
    res["sidecar"] = json.loads(json.dumps(sc))
    res["app_defaults"] = asdict(api.app_defaults())
    res["neutral"] = asdict(api.EditSettings())
    return res
