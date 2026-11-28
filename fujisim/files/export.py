"""Export: voller Render kachelweise in eine Datei (JPEG/PNG/TIFF) mit Farbraum-Profil."""
from __future__ import annotations

import numpy as np
from PIL import Image

from ..core import icc, raw_io
from ..core.session import ImageSession
from ..core.settings import EditSettings


def resize_zoom(ow: int, oh: int, resize) -> float:
    """Zoom fuer den Export. resize: None | ("long"|"short"|"width"|"height"|"percent", v) | ("fit", w, h)."""
    if not resize:
        return 1.0
    kind = resize[0]
    if kind == "long":
        return resize[1] / max(ow, oh)
    if kind == "short":
        return resize[1] / min(ow, oh)
    if kind == "width":
        return resize[1] / ow
    if kind == "height":
        return resize[1] / oh
    if kind == "percent":
        return resize[1] / 100.0
    if kind == "fit":
        return min(resize[1] / ow, resize[2] / oh)
    return 1.0


def export_file(path: str, s: EditSettings, out_path: str, quality: int = 95, max_edge: int = 0,
                tile: int = 1024, resize=None, no_upscale: bool = True, colorspace: str = "sRGB") -> None:
    """Voller Export, kachelweise. Haelt nur dieses eine Bild. Zuschnitt/Drehung stecken in `s`."""
    sess = ImageSession(path)
    rgb, sess.ratio = raw_io._decode(path, half=False)
    sess.W, sess.H = rgb.shape[1], rgb.shape[0]
    cg, _ = raw_io.camera_gain(path)
    sess.gain = cg if cg else raw_io.auto_gain(rgb[::4, ::4])
    sess.levels = {0: rgb}
    ow, oh = sess.out_size(s)
    if max_edge and not resize:
        resize = ("long", max_edge)
    z = resize_zoom(ow, oh, resize)
    if no_upscale and z > 1.0:
        z = 1.0
    if z < 1.0:
        sess._build(0)
    iw, ih = max(1, int(round(ow * z))), max(1, int(round(oh * z)))
    out = np.empty((ih, iw, 3), np.uint8)
    for y in range(0, ih, tile):
        th = min(tile, ih - y)
        out[y:y + th] = icc.convert_u8(sess.render(s, z, 0, y, iw, th), colorspace)
    del sess, rgb
    img = Image.fromarray(out)
    low = out_path.lower()
    if low.endswith((".jpg", ".jpeg")):
        exif = raw_io.read_exif(path)
        kw = {"quality": quality, "subsampling": 0, "optimize": True, "icc_profile": icc.profile_bytes(colorspace)}
        if exif:
            kw["exif"] = exif
        img.save(out_path, "JPEG", **kw)
    elif low.endswith((".tif", ".tiff")):
        img.save(out_path, compression="tiff_lzw", icc_profile=icc.profile_bytes(colorspace))
    else:
        img.save(out_path, icc_profile=icc.profile_bytes(colorspace))
