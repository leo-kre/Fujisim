"""Ausgabe-Farbraeume (sRGB, Display P3, Adobe RGB): Umrechnung von sRGB-8-bit + eingebettetes ICC-Profil (v2, Matrix/TRC)."""
from __future__ import annotations

import struct
from datetime import datetime

import numpy as np

SPACES = ["sRGB", "Display P3", "Adobe RGB (1998)"]
D65 = (0.3127, 0.3290)
PRIMS = {
    "sRGB": ((0.640, 0.330), (0.300, 0.600), (0.150, 0.060)),
    "Display P3": ((0.680, 0.320), (0.265, 0.690), (0.150, 0.060)),
    "Adobe RGB (1998)": ((0.640, 0.330), (0.210, 0.710), (0.150, 0.060)),
}
BRADFORD = np.array([[0.8951, 0.2664, -0.1614], [-0.7502, 1.7135, 0.0367], [0.0389, -0.0685, 1.0296]])
D50_XYZ = np.array([0.9642, 1.0, 0.8249])


def _xyz(xy):
    x, y = xy
    return np.array([x / y, 1.0, (1 - x - y) / y])


def rgb_to_xyz(space: str) -> np.ndarray:
    """Lineare RGB -> XYZ (D65)."""
    p = np.array([_xyz(c) for c in PRIMS[space]]).T
    return p * np.linalg.solve(p, _xyz(D65))


def _to_d50(m_d65: np.ndarray) -> np.ndarray:
    src, dst = BRADFORD @ _xyz(D65), BRADFORD @ D50_XYZ
    return np.linalg.inv(BRADFORD) @ np.diag(dst / src) @ BRADFORD @ m_d65


def decode_srgb(c: np.ndarray) -> np.ndarray:
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def encode(lin: np.ndarray, space: str) -> np.ndarray:
    lin = np.clip(lin, 0, 1)
    if space == "Adobe RGB (1998)":
        return lin ** (1 / 2.19921875)
    return np.where(lin <= 0.0031308, lin * 12.92, 1.055 * lin ** (1 / 2.4) - 0.055)


def convert_u8(img: np.ndarray, space: str) -> np.ndarray:
    """sRGB-kodiertes uint8 (h,w,3) -> uint8 im Zielraum."""
    if space == "sRGB":
        return img
    M = np.linalg.inv(rgb_to_xyz(space)) @ rgb_to_xyz("sRGB")
    lin = decode_srgb(img.astype(np.float32) / 255.0)
    out = encode(lin @ M.T.astype(np.float32), space)
    return np.clip(out * 255.0 + 0.5, 0, 255).astype(np.uint8)


# ---------------------------------------------------------------- ICC-Profil schreiben
def _s15(v):
    return struct.pack(">i", int(round(v * 65536)))


def _xyz_tag(v):
    return b"XYZ " + b"\0" * 4 + b"".join(_s15(x) for x in v)


def _text_desc(text):
    t = text.encode("ascii") + b"\0"
    return b"desc" + b"\0" * 4 + struct.pack(">I", len(t)) + t + b"\0" * 4 + b"\0" * 4 + struct.pack(">HB", 0, 0) + b"\0" * 67


def _curv_gamma(g):
    return b"curv" + b"\0" * 4 + struct.pack(">I", 1) + struct.pack(">H", int(round(g * 256)))


def _para_srgb():
    return b"para" + b"\0" * 4 + struct.pack(">HH", 3, 0) + b"".join(_s15(v) for v in (2.4, 1 / 1.055, 0.055 / 1.055, 1 / 12.92, 0.04045))


def profile_bytes(space: str) -> bytes:
    m = _to_d50(rgb_to_xyz(space))
    trc = _curv_gamma(2.19921875) if space == "Adobe RGB (1998)" else _para_srgb()
    tags = [(b"desc", _text_desc(space)), (b"cprt", b"text" + b"\0" * 4 + b"Public domain\0"),
            (b"wtpt", _xyz_tag(D50_XYZ)),
            (b"rXYZ", _xyz_tag(m[:, 0])), (b"gXYZ", _xyz_tag(m[:, 1])), (b"bXYZ", _xyz_tag(m[:, 2])),
            (b"rTRC", trc), (b"gTRC", trc), (b"bTRC", trc)]
    off = 128 + 4 + 12 * len(tags)
    table, data = b"", b""
    for sig, d in tags:
        pad = (-len(d)) % 4
        table += sig + struct.pack(">II", off + len(data), len(d))
        data += d + b"\0" * pad
    body = struct.pack(">I", len(tags)) + table + data
    now = datetime.utcnow()
    hdr = struct.pack(">I4sI4s4s4s", 128 + len(body), b"\0\0\0\0", 0x02400000, b"mntr", b"RGB ", b"XYZ ")
    hdr += struct.pack(">6H", now.year, now.month, now.day, now.hour, now.minute, now.second)
    hdr += b"acsp" + b"APPL" + b"\0" * 4 + b"\0" * 4 + b"\0" * 4 + b"\0" * 8 + b"\0" * 4
    hdr += b"".join(_s15(v) for v in D50_XYZ) + b"\0" * 4 + b"\0" * 44
    hdr = hdr.ljust(128, b"\0")
    return hdr + body
