"""Regression: Farb-Pipeline und Dateiformate muessen exakt bei den Referenzwerten bleiben."""
import json
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import golden_cases as gc  # noqa: E402

TOL = 1     # LSB (fastmath/parallel)


class GoldenRender(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ref = np.load(gc.GOLDEN / "render.npz")
        cls.now = gc.render_cases()

    def test_same_cases(self):
        self.assertEqual(sorted(k.replace("/", "__") for k in self.now), sorted(self.ref.files))

    def test_pixels(self):
        bad = []
        for k, v in self.now.items():
            r = self.ref[k.replace("/", "__")]
            if r.shape != v.shape:
                bad.append(f"{k}: shape {v.shape} != {r.shape}")
                continue
            d = int(np.abs(r.astype(int) - v.astype(int)).max())
            if d > TOL:
                bad.append(f"{k}: max diff {d}")
        self.assertFalse(bad, "\n".join(bad))


class GoldenFormats(unittest.TestCase):
    def test_formats(self):
        ref = json.loads((gc.GOLDEN / "formats.json").read_text())
        now = json.loads(json.dumps(gc.format_cases(), sort_keys=True))
        for key in ref:
            self.assertEqual(now[key], ref[key], key)


if __name__ == "__main__":
    unittest.main()
