"""Referenzausgaben erzeugen: `uv run python tests/make_golden.py` (nur bewusst, mit dem Code, der die Wahrheit ist)."""
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import golden_cases as gc  # noqa: E402


def main():
    gc.GOLDEN.mkdir(exist_ok=True)
    cases = gc.render_cases()
    np.savez_compressed(gc.GOLDEN / "render.npz", **{k.replace("/", "__"): v for k, v in cases.items()})
    (gc.GOLDEN / "formats.json").write_text(json.dumps(gc.format_cases(), indent=1, ensure_ascii=False, sort_keys=True))
    print(f"{len(cases)} Renderfaelle gespeichert in {gc.GOLDEN}")


if __name__ == "__main__":
    main()
