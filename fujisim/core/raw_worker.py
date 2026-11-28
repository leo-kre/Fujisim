"""Unterprozess: RAW entwickeln und in den Platten-Cache schreiben (`python -m fujisim.core.raw_worker <datei> h|f`)."""
import sys

from . import raw_io

if __name__ == "__main__":
    raw_io._decode(sys.argv[1], sys.argv[2] == "h")
