"""What a font file holds, read from its tables: the file suffix says nothing
about it (CFF fonts named .ttf ship with Noto, and .otf may hold glyf)."""
import os

from fontTools.ttLib import TTCollection, TTFont

# what the otf2ttf step can turn into TrueType (a variable CFF2 cannot: the
# conversion would have to rebuild its variations as a gvar)
CONVERTIBLE = ("cff", "cff2")


def is_collection(path):
    try:
        with open(path, "rb") as fh:
            return fh.read(4) == b"ttcf"
    except OSError:
        return False


def kind(path):
    """'truetype', 'cff', 'cff2' (static), 'cff2-variable', 'collection', 'none'
    (no outlines) or 'unreadable'."""
    if is_collection(path):
        return "collection"
    try:
        with TTFont(path, lazy=True) as t:
            if "glyf" in t:
                return "truetype"
            if "CFF " in t:
                return "cff"
            if "CFF2" in t:
                return "cff2-variable" if "fvar" in t else "cff2"
            return "none"
    except Exception:  # noqa: BLE001 - fontTools raises many types on broken files
        return "unreadable"


def faces(path):
    """-> [(label, number)] for a font file or each face of a collection."""
    name = os.path.basename(path)
    if not is_collection(path):
        return [(name, 0)]
    with TTCollection(path, lazy=True) as c:
        return [(f"{name}#{i}", i) for i in range(len(c.fonts))]
