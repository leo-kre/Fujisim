"""Dateinamen-Vorlagen fuer den Export: {name} {sim} {n} {date}."""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path

DEFAULT = "{name}_{sim}"


def render(template: str, path, s, n: int) -> str:
    tpl = (template or DEFAULT).strip() or DEFAULT
    out = (tpl.replace("{name}", Path(path).stem)
              .replace("{sim}", s.sim.replace(" ", "").replace(".", ""))
              .replace("{n}", f"{n:03d}")
              .replace("{date}", date.today().isoformat()))
    out = re.sub(r'[\\/:*?"<>|\0]', "_", out).strip(". ")
    return out or Path(path).stem


def unique(dst: Path) -> Path:
    """Vorhandene Dateien nie ueberschreiben: -1, -2, ..."""
    if not dst.exists():
        return dst
    k = 1
    while (dst.with_name(f"{dst.stem}-{k}{dst.suffix}")).exists():
        k += 1
    return dst.with_name(f"{dst.stem}-{k}{dst.suffix}")
