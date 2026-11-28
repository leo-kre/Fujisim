"""Dokument-/Persistenz-/LUT-Tests (ohne GUI)."""
import json
import os
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path

import numpy as np

from fujisim.core import luts
from fujisim.core.settings import GEOMETRY_KEYS, EditSettings, app_defaults
from fujisim.files import recipe
from fujisim.files.store import Store, sidecar_path
from fujisim.ui import document as docops
from fujisim.ui.document import Document
from fujisim.ui.library import visible

ROOT = Path(__file__).resolve().parent.parent


class FakeQs:
    def __init__(self):
        self.d = {}

    def value(self, k, default=None):
        return self.d.get(k, default)

    def setValue(self, k, v):
        self.d[k] = v

    def sync(self):
        pass


def doc_with(*paths):
    d = Document()
    for p in paths:
        d.add(p, app_defaults())
    d.current = paths[0]
    return d


class UndoTests(unittest.TestCase):
    def test_undo_redo_and_merge(self):
        d = doc_with("a")
        d.checkpoint("contrast")
        d.cur.contrast = 10
        d.checkpoint("contrast")          # innerhalb 0.8 s: gleicher Schritt
        d.cur.contrast = 20
        self.assertEqual(len(d.undo_stacks["a"]), 1)
        self.assertEqual(d.undo(), 0)
        self.assertEqual(d.cur.contrast, 0.0)
        self.assertTrue(d.redo())
        self.assertEqual(d.cur.contrast, 20.0)
        self.assertIsNone(Document().undo())

    def test_depth_capped(self):
        d = doc_with("a")
        for i in range(150):
            d.checkpoint()
        self.assertEqual(len(d.undo_stacks["a"]), docops.UNDO_DEPTH)


class TransferTests(unittest.TestCase):
    def test_keeps_geometry_local_and_optionally_wb(self):
        src = EditSettings(sim="Velvia", exposure=1.0, wb_mode="Daylight", rot90=0)
        dst = EditSettings(rot90=1, exposure=-1.0, wb_mode="Shade", masks=[{"kind": "radial"}])
        new = docops.transfer(src, dst, keep_per_image=False)
        self.assertEqual((new.sim, new.exposure, new.wb_mode), ("Velvia", 1.0, "Daylight"))
        self.assertEqual((new.rot90, new.masks), (1, [{"kind": "radial"}]))
        keep = docops.transfer(src, dst, keep_per_image=True)
        self.assertEqual((keep.exposure, keep.wb_mode), (-1.0, "Shade"))

    def test_send_and_paste(self):
        d = doc_with("a", "b")
        d.cur.sim = "Velvia"
        self.assertEqual(d.send(["a", "b"], False), 1)
        self.assertEqual(d.settings["b"].sim, "Velvia")
        d.copy_current()
        d.cur.sim = "Astia"
        self.assertTrue(d.paste(False))
        self.assertEqual(d.cur.sim, "Velvia")


class BeforeTests(unittest.TestCase):
    def test_before_drops_edits_keeps_exposure_wb_geometry(self):
        s = EditSettings(sim="Classic Chrome", grain_effect="Strong", contrast=50, exposure=0.7, auto_exposure=False,
                         wb_mode="Custom", wb_gain_r=1.3, wb_gain_b=0.8, wb_shift_r=4, angle=3.0, rot90=1,
                         masks=[{"kind": "radial"}], hsl={"Rot": [1, 2, 3]})
        b = docops.before_settings(s)
        self.assertEqual((b.sim, b.grain_effect, b.contrast, b.masks, b.hsl, b.wb_shift_r), ("Neutral", "Off", 0.0, [], {}, 0.0))
        self.assertEqual((b.exposure, b.auto_exposure, b.wb_mode, b.wb_gain_r, b.wb_gain_b), (0.7, False, "Custom", 1.3, 0.8))
        for k in GEOMETRY_KEYS:
            self.assertEqual(getattr(b, k), getattr(s, k))


class WithoutEffectsTests(unittest.TestCase):
    def test_only_effects_removed(self):
        s = EditSettings(sim="Velvia", contrast=30, clarity=2, grain_effect="Strong", halation=0.02, bloom=0.06, vignette=0.4,
                         oldlens_blur=0.5, oldlens_swirl=0.3, oldlens_vig=0.2, exposure=0.5, wb_shift_r=3)
        n = docops.without_effects(s)
        for k in docops.EFFECT_FIELDS:
            self.assertEqual(getattr(n, k), 0.0, k)
        self.assertEqual(n.grain_effect, "Off")
        self.assertEqual((n.sim, n.contrast, n.clarity, n.exposure, n.wb_shift_r), ("Velvia", 30, 2, 0.5, 3))
        self.assertEqual(s.grain_effect, "Strong")             # Original unveraendert


class GeometryOpsTests(unittest.TestCase):
    def test_rotate_four_times_is_identity(self):
        s = EditSettings(crop_x=0.1, crop_y=0.2, crop_w=0.5, crop_h=0.4)
        for _ in range(4):
            docops.rotate90(s, 1)
        self.assertEqual((s.rot90, round(s.crop_x, 9), round(s.crop_y, 9), round(s.crop_w, 9), round(s.crop_h, 9)), (0, 0.1, 0.2, 0.5, 0.4))

    def test_flip_twice_is_identity(self):
        s = EditSettings(crop_x=0.1, crop_y=0.2, crop_w=0.5, crop_h=0.4, angle=5.0)
        docops.flip(s, "h")
        docops.flip(s, "h")
        self.assertEqual((s.flip_h, round(s.crop_x, 9), s.angle), (False, 0.1, 5.0))

    def test_reset_keeps_geometry_and_clears_local(self):
        old = EditSettings(rot90=1, masks=[1], sim="Velvia")
        new = docops.reset_settings(old)
        self.assertEqual((new.rot90, new.masks, new.sim), (1, [], "Provia"))


class DuplicateMaskTests(unittest.TestCase):
    def test_copy_is_independent_shifted_and_in_bounds(self):
        brush = {"kind": "brush", "strokes": [[[0.2, 0.2], [0.99, 0.5]]], "radius": 0.05, "feather": 0.5, "ev": 1.0}
        c = docops.duplicate_mask(brush)
        self.assertEqual([round(v, 9) for v in c["strokes"][0][0]], [0.23, 0.23])
        self.assertEqual(c["strokes"][0][1][0], 1.0)                 # bleibt im Bild
        self.assertEqual((c["radius"], c["ev"]), (0.05, 1.0))
        c["strokes"][0][0][0] = 0.9
        self.assertEqual(brush["strokes"][0][0], [0.2, 0.2])         # Original unveraendert
        lin = docops.duplicate_mask({"kind": "linear", "x0": 0.5, "y0": 0.1, "x1": 0.5, "y1": 0.9, "ev": -1.0, "invert": True})
        self.assertEqual((round(lin["x0"], 9), round(lin["y1"], 9), lin["invert"], lin["ev"]), (0.53, 0.93, True, -1.0))
        rad = docops.duplicate_mask({"kind": "radial", "cx": 0.3, "cy": 0.5, "rx": 0.2, "ry": 0.2, "temp": 30})
        self.assertEqual((round(rad["cx"], 9), round(rad["cy"], 9), rad["rx"], rad["temp"]), (0.33, 0.53, 0.2, 30))


class FilterTests(unittest.TestCase):
    def test_filters(self):
        self.assertTrue(visible(0, 0, "", False))
        self.assertFalse(visible(0, 0, "", True))
        self.assertTrue(visible(3, 4, "", False) and not visible(3, 2, "", False))
        self.assertTrue(visible(6, 0, "pick", False) and visible(7, 0, "reject", False))
        self.assertFalse(visible(8, 0, "reject", False))
        self.assertTrue(visible(9, 0, "", True) and not visible(9, 0, "", False))


class StoreTests(unittest.TestCase):
    def test_sidecar_roundtrip_and_default_removal(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "x.jpg")
            Path(p).write_bytes(b"x")
            qs = FakeQs()
            st = Store(qs)
            s = app_defaults()
            s.contrast = 33.0
            st.save({p: s}, {p: {"rating": 3, "flag": "pick"}}, [p])
            sc = json.loads(Path(sidecar_path(p)).read_text())
            self.assertEqual(sc["version"], 1)
            self.assertEqual(sc["meta"], {"rating": 3, "flag": "pick"})
            s2, m2 = Store(qs).load(p)
            self.assertEqual(asdict(s2), asdict(s))
            self.assertEqual(m2, {"rating": 3, "flag": "pick"})
            # zurueck auf Standard ohne Meta -> Sidecar und Eintraege verschwinden
            st.save({p: app_defaults()}, {p: {}}, [p])
            self.assertFalse(os.path.exists(sidecar_path(p)))
            self.assertNotIn(p, json.loads(qs.d["edits"]))

    def test_session(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "a.jpg")
            Path(p).write_bytes(b"x")
            st = Store(FakeQs())
            st.save_session([p, "/nope/missing.jpg"], p)
            self.assertEqual(st.session(), ([p], p))


class LutTests(unittest.TestCase):
    def setUp(self):
        os.environ["FUJISIM_LUT_DIR"] = str(ROOT / "luts")
        luts._listing.clear()

    def test_available_does_not_parse(self):
        luts._mem.clear()
        self.assertTrue(luts.available("Classic Chrome"))
        self.assertIn("Provia", luts.available_sims())
        self.assertFalse(luts.available("Neutral"))
        self.assertEqual(luts._mem, {})            # nichts geparst

    def test_cache_equals_text_parse(self):
        path = str(ROOT / "luts" / "ASTIA.cube")
        ref = luts.parse_cube(path)
        luts.load_cube(path)                       # schreibt Cache
        cached = luts.load_cube(path)              # liest Cache
        np.testing.assert_array_equal(cached.table, ref.table)
        np.testing.assert_array_equal(cached.dmin, ref.dmin)
        self.assertEqual(cached.size, 65)


class CloudFetcherTests(unittest.TestCase):
    def test_downloads_in_background_and_prioritises(self):
        import time
        from unittest import mock

        from PySide6.QtCore import Qt

        from fujisim.core import raw_io
        from fujisim.ui.workers import CloudFetcher
        local = {"a": False, "b": False, "c": False}          # False = nur in iCloud
        order = []
        done = []
        f = CloudFetcher()
        f.WINDOW = 1
        f._trigger = lambda p: (order.append(p), local.__setitem__(p, True))
        f.ready.connect(done.append, Qt.DirectConnection)
        with mock.patch.object(raw_io, "is_dataless", lambda p: not local[p]), \
                mock.patch("os.path.exists", lambda p: True):
            f.start()
            f.request(["a", "b", "c"])
            f.bump("c")
            deadline = time.time() + 10
            while len(done) < 3 and time.time() < deadline:
                time.sleep(0.05)
            f.stop()
        self.assertEqual(sorted(done), ["a", "b", "c"])
        self.assertEqual(set(order), {"a", "b", "c"})


class PresetDirTests(unittest.TestCase):
    def test_default_dir_is_project_presets(self):
        os.environ.pop("FUJISIM_PRESET_DIR", None)
        from fujisim.files import presets
        self.assertEqual(presets.preset_dir(), ROOT / "presets")
        self.assertIn("Classic Cuban Neg", presets.list_presets())
        cuban = presets.load("Classic Cuban Neg")["settings"]
        self.assertNotEqual(cuban["curve"], [[0.0, 0.0], [1.0, 1.0]])      # nutzt eine Tonkurve


class RecipeTests(unittest.TestCase):
    def test_fluorescent_digit_only_from_name(self):
        s, _, _ = recipe.apply_recipe(EditSettings(), "White Balance: Fluorescent 1, +3 Red & -2 Blue")
        self.assertEqual(s.wb_mode, "Fluorescent 1")
        self.assertEqual((s.wb_shift_r, s.wb_shift_b), (3.0, -2.0))
        s, _, _ = recipe.apply_recipe(EditSettings(), "White Balance: Fluorescent 3")
        self.assertEqual(s.wb_mode, "Fluorescent 3")
        s, _, _ = recipe.apply_recipe(EditSettings(), "White Balance: Fluorescent 2, +1 Red")
        self.assertEqual(s.wb_mode, "Fluorescent 2")


if __name__ == "__main__":
    unittest.main()
