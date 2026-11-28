"""Kerntests (ohne GUI): python -m unittest discover -s tests -v"""
import io
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path

import numpy as np
from scipy.ndimage import gaussian_filter

from fujisim.core import icc, pipeline, raw_io
from fujisim.core.stages import denoise, local as adjust
from fujisim.files import naming
from fujisim.core.session import ImageSession
from fujisim.files.export import export_file
from fujisim.core.pipeline import Ctx
from fujisim.core.settings import EditSettings


def session(img16, W=None, H=None):
    s = ImageSession("t.dng")
    s.H, s.W = img16.shape[:2]
    s.levels = {0: img16}
    return s


class SettingsTests(unittest.TestCase):
    def test_json_roundtrip_with_local_data(self):
        s = EditSettings(hsl={"Rot": [10, 0, 5]}, masks=[{"kind": "linear", "x0": 0, "y0": 0, "x1": 1, "y1": 1}],
                         spots=[{"x": .1, "y": .1, "r": .02, "sx": .5, "sy": .5}], cnr=.4, lnr=.2)
        self.assertEqual(asdict(EditSettings.from_json(s.to_json())), asdict(s))

    def test_copy_is_deep(self):
        s = EditSettings(masks=[{"kind": "radial", "ev": 1}])
        c = s.copy()
        c.masks[0]["ev"] = 2
        self.assertEqual(s.masks[0]["ev"], 1)


class DenoiseTests(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(0)
        n = rng.normal(0, 1, (512, 512, 3)).astype(np.float32) * 0.02
        n += gaussian_filter(rng.normal(0, 1, (512, 512, 3)), (3, 3, 0)).astype(np.float32) * 0.03
        self.noisy = np.maximum(0.1 + n, 0).astype(np.float32)

    @staticmethod
    def uv(a):
        s = np.sqrt(a)
        return np.stack([(s[..., 0] - s[..., 2]) / 2, (s[..., 0] - 2 * s[..., 1] + s[..., 2]) / 4])

    def test_chroma_noise_drops_luma_kept(self):
        out = denoise.denoise_chroma(self.noisy, 0.8, 0.5, 1.0)
        self.assertLess(self.uv(out).std(), 0.3 * self.uv(self.noisy).std())
        y0, y1 = np.sqrt(self.noisy).mean(-1).std(), np.sqrt(out).mean(-1).std()
        self.assertAlmostEqual(y0, y1, delta=0.02 * y0)

    def test_luma_denoise_reduces_luma_noise(self):
        out = denoise.denoise_chroma(self.noisy, 0.0, 0.5, 1.0, luma=0.8)
        self.assertLess(np.sqrt(out).mean(-1).std(), 0.8 * np.sqrt(self.noisy).mean(-1).std())

    def test_tiled_export_matches_single_pass(self):
        rng = np.random.default_rng(1)
        H, W = 1100, 1300
        base = np.full((H, W, 3), 0.12) + np.linspace(0, 0.1, W)[None, :, None]
        n = rng.normal(0, 1, (H, W, 3)) * 0.02 + gaussian_filter(rng.normal(0, 1, (H, W, 3)), (2, 2, 0)) * 0.03
        img = (np.clip(base + n, 0, 1) * 65535).astype(np.uint16)
        es = EditSettings(sim="Neutral", cnr=0.8, auto_exposure=False)
        ref = session(img).render(es, 1.0, 0, 0, W, H).astype(int)
        b = session(img)
        b.nr_stats = b.measure_noise(es, 1.0, W, H)
        out = np.empty((H, W, 3), np.uint8)
        for y in range(0, H, 512):
            th = min(512, H - y)
            out[y:y + th] = b.render(es, 1.0, 0, y, W, th)
        self.assertLessEqual(np.abs(out.astype(int) - ref).max(), 2)


class AdjustTests(unittest.TestCase):
    def test_hsl_identity_and_desaturate(self):
        e = np.random.default_rng(0).random((64, 64, 3)).astype(np.float32)
        self.assertLess(np.abs(adjust.hsl_mix(e, EditSettings(hsl={"Rot": [0, 0, 1e-9]})) - e).max(), 1e-4)
        g = adjust.hsl_mix(np.array([[[0.2, 0.8, 0.2]]], np.float32), EditSettings(hsl={"Grün": [0, -100, 0]}))
        self.assertLess(g.max() - g.min(), 1e-3)

    def test_mask_alpha_is_tile_independent(self):
        m = {"kind": "brush", "strokes": [[[.2, .2], [.6, .5]]], "radius": .05, "feather": .5}
        full = adjust.mask_alpha(m, 300, 400, Ctx(1, 400, 300, 0, 0))
        part = adjust.mask_alpha(m, 120, 160, Ctx(1, 400, 300, 100, 50))
        self.assertEqual(np.abs(full[50:170, 100:260] - part).max(), 0.0)

    def test_lens_identity_at_zero(self):
        lin = np.random.default_rng(0).random((50, 60, 3)).astype(np.float32)
        out = adjust.lens_correct(lin, EditSettings(lens_dist=0.0, lens_ca=1e-9), Ctx(1, 60, 50, 0, 0))
        self.assertLess(np.abs(out - lin).max(), 1e-3)

    def test_spots_tile_independent(self):
        rng = np.random.default_rng(2)
        img = (rng.random((600, 800, 3)) * 0.4 * 65535).astype(np.uint16)
        es = EditSettings(sim="Neutral", auto_exposure=False,
                          spots=[{"x": .5, "y": .5, "r": .05, "sx": .2, "sy": .2, "mode": "heal"}])
        full = session(img).render(es, 1.0, 0, 0, 800, 600).astype(int)
        s2 = session(img)
        parts = np.concatenate([s2.render(es, 1.0, 0, 0, 800, 300), s2.render(es, 1.0, 0, 300, 800, 300)])
        self.assertLessEqual(np.abs(parts.astype(int) - full).max(), 1)


class ColorTests(unittest.TestCase):
    def test_wb_gains_make_neutral(self):
        p = np.array([0.30, 0.20, 0.12])
        for fuji in (False, True):
            g = pipeline.gains_for_neutral(p, fuji)
            M = (pipeline.color.PRO_TO_FGC if fuji else pipeline.color.PRO_TO_SRGB).astype(float)
            out = M @ (g * p)
            self.assertAlmostEqual(out[0] / out[1], 1.0, places=5)
            self.assertAlmostEqual(out[2] / out[1], 1.0, places=5)

    def test_icc_matches_lcms(self):
        from PIL import Image, ImageCms
        img = (np.random.default_rng(0).random((32, 32, 3)) * 255).astype(np.uint8)
        srgb = ImageCms.createProfile("sRGB")
        for sp in icc.SPACES[1:]:
            tgt = ImageCms.ImageCmsProfile(io.BytesIO(icc.profile_bytes(sp)))
            ref = np.array(ImageCms.profileToProfile(Image.fromarray(img), srgb, tgt, renderingIntent=1, outputMode="RGB"))
            self.assertLessEqual(np.abs(ref.astype(int) - icc.convert_u8(img, sp)).max(), 2)


class ClarityTests(unittest.TestCase):
    def test_clarity_matches_measured_local_contrast(self):
        rng = np.random.default_rng(3)
        n = 800
        f = np.fft.fftfreq(n)[:, None] ** 2 + np.fft.fftfreq(n)[None, :] ** 2
        f[0, 0] = 1
        img = np.real(np.fft.ifft2(np.fft.fft2(rng.normal(size=(n, n))) / f ** 0.6))
        img = (img - img.min()) / (img.max() - img.min())
        lin = np.repeat((0.03 + 0.5 * img ** 2.2)[..., None], 3, -1).astype(np.float32)
        ctx = Ctx(1, n, n, 0, 0, gain=1.0)
        w = np.array([.2126, .7152, .0722], np.float32)

        def energy(c):
            o = pipeline.process_region(lin, EditSettings(sim="Neutral", clarity=c, auto_exposure=False), ctx)
            y = o.astype(np.float32) @ w
            return (y - gaussian_filter(y, 10))[60:-60, 60:-60].std()
        e0 = energy(0)
        for c, target in ((5, 1.17), (2, 1.05), (-2, 0.95), (-5, 0.83)):
            self.assertAlmostEqual(energy(c) / e0, target, delta=0.025)


class ParityTests(unittest.TestCase):
    """Die eine Garantie, die zaehlt: bei Zoom 1 (100%) sehen Vorschau und Export exakt gleich aus."""

    @staticmethod
    def _session_from_png(path: str) -> ImageSession:
        sess = ImageSession(path)
        rgb, sess.ratio = raw_io._decode(path, half=False)
        sess.W, sess.H = rgb.shape[1], rgb.shape[0]
        sess.levels = {0: rgb}
        return sess

    def test_preview_matches_export_at_full_zoom(self):
        from PIL import Image
        rng = np.random.default_rng(4)
        arr = (rng.random((96, 128, 3)) * 255).astype(np.uint8)
        es = EditSettings(sim="Classic Chrome", grain_effect="Strong", grain_size="Large",
                          clarity=2.0, noise_reduction=2.0, cnr=0.3, lnr=0.2, auto_exposure=False)
        with tempfile.TemporaryDirectory() as d:
            src, out = str(Path(d) / "t.png"), str(Path(d) / "out.png")
            Image.fromarray(arr).save(src)
            sess = self._session_from_png(src)
            preview = sess.render(es, 1.0, 0, 0, sess.W, sess.H)
            export_file(src, es, out, resize=None, colorspace="sRGB")
            exported = np.array(Image.open(out).convert("RGB"))
        self.assertLessEqual(np.abs(preview.astype(int) - exported.astype(int)).max(), 1)

    def test_export_file_bytes_match_render_array_via_icc(self):
        from PIL import Image, ImageCms
        rng = np.random.default_rng(5)
        arr = (rng.random((64, 80, 3)) * 255).astype(np.uint8)
        es = EditSettings(sim="Provia", auto_exposure=False)
        with tempfile.TemporaryDirectory() as d:
            src, out = str(Path(d) / "t2.png"), str(Path(d) / "out2.jpg")
            Image.fromarray(arr).save(src)
            sess = self._session_from_png(src)
            preview = sess.render(es, 1.0, 0, 0, sess.W, sess.H)
            export_file(src, es, out, resize=None, colorspace="sRGB", quality=100)
            exported_img = Image.open(out)
            profile_bytes = exported_img.info.get("icc_profile")
            self.assertIsNotNone(profile_bytes)
            srgb = ImageCms.createProfile("sRGB")
            embedded = ImageCms.ImageCmsProfile(io.BytesIO(profile_bytes))
            corrected = np.array(ImageCms.profileToProfile(exported_img.convert("RGB"), embedded, srgb, outputMode="RGB"))
        self.assertLessEqual(np.abs(preview.astype(int) - corrected.astype(int)).max(), 3)


class OldLensTests(unittest.TestCase):
    def test_tiles_match_whole_image(self):
        rng = np.random.default_rng(11)
        H, W = 400, 600
        img = (np.clip(0.1 + rng.random((H, W, 3)) * 0.5, 0, 1) * 65535).astype(np.uint16)
        es = EditSettings(sim="Neutral", auto_exposure=False, oldlens_blur=0.8, oldlens_swirl=0.7, oldlens_vig=0.5)
        whole = session(img).render(es, 1.0, 0, 0, W, H).astype(int)
        s2 = session(img)
        parts = np.concatenate([s2.render(es, 1.0, 0, 0, W, 200), s2.render(es, 1.0, 0, 200, W, 200)]).astype(int)
        self.assertLessEqual(np.abs(parts - whole).max(), 2)

    def test_centre_untouched_edges_change(self):
        img = np.zeros((300, 300, 3), np.uint16)
        img[::2] = 40000                               # feine Streifen: Unschaerfe macht sie sichtbar glatter
        es = EditSettings(sim="Neutral", auto_exposure=False)
        on = EditSettings(sim="Neutral", auto_exposure=False, oldlens_blur=1.0)
        a = session(img).render(es, 1.0, 0, 0, 300, 300).astype(int)
        b = session(img).render(on, 1.0, 0, 0, 300, 300).astype(int)
        self.assertEqual(np.abs(a[140:160, 140:160] - b[140:160, 140:160]).max(), 0)
        self.assertGreater(np.abs(a[:20, :20] - b[:20, :20]).mean(), 5)


class ZoomMarginTests(unittest.TestCase):
    def test_capped_margin_changes_deep_zoom_render_by_at_most_one_level(self):
        from fujisim.core import session as sm
        rng = np.random.default_rng(7)
        base = np.linspace(0.02, 0.6, 450)[None, :, None] * np.ones((300, 1, 3))
        img = (np.clip(base + rng.normal(0, 0.03, (300, 450, 3)), 0, 1) * 65535).astype(np.uint16)
        es = EditSettings(sim="Neutral", auto_exposure=False, clarity=4.0, halation=0.3, bloom=0.3, highlights=-40.0, shadows=30.0)
        sess = session(img)
        sess._build(0)
        args = (es, 4.0, 700, 450, 400, 300)
        old = sm.CAP_DEEP_ZOOM_MARGIN
        try:
            sm.CAP_DEEP_ZOOM_MARGIN = False
            ref = sess.render(*args).astype(int)
            sm.CAP_DEEP_ZOOM_MARGIN = True
            out = sess.render(*args).astype(int)
        finally:
            sm.CAP_DEEP_ZOOM_MARGIN = old
        self.assertLessEqual(np.abs(out - ref).max(), 1)


class NamingTests(unittest.TestCase):
    def test_template(self):
        s = EditSettings(sim="Classic Chrome")
        self.assertEqual(naming.render("{name}_{sim}_{n}", "/x/DSC001.ARW", s, 7), "DSC001_ClassicChrome_007")
        self.assertNotIn("/", naming.render("a/b:{name}", "/x/p.ARW", s, 1))


if __name__ == "__main__":
    unittest.main()
