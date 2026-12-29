"""pixel_grid: every kerning source and width table follows, and joins stay closed."""
import sys
from pathlib import Path

from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables._k_e_r_n import KernTable_format_0

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "fonttune" / "steps"))
import pixel_grid  # noqa: E402
import strip_trak  # noqa: E402

# at 1000 upm and 10 ppem a pixel is 100 units; every advance is 660 (up to 700)
CMAP = {ord("a"): "a", ord("b"): "b", 0x2500: "line", 0x2588: "block",
        0x628: "beh", 0x915: "ka", 0x94D: "virama", 0x937: "ssa"}
SHAPED = ["beh.init", "kssa"]                  # reached only through GSUB
ORDER = [".notdef", *CMAP.values(), *SHAPED]


def font(tmp_path, kern=None, widths=False, fea="""
        languagesystem DFLT dflt;
        feature init { sub beh by beh.init; } init;
        feature akhn { sub ka virama ssa by kssa; } akhn;
        """):
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(ORDER)
    fb.setupCharacterMap(CMAP)
    fb.setupGlyf({n: TTGlyphPen(None).glyph() for n in ORDER})
    fb.setupHorizontalMetrics({n: (660, 0) for n in ORDER})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "T", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    f = fb.font
    addOpenTypeFeaturesFromString(f, fea)
    if kern:
        sub = KernTable_format_0()
        sub.coverage, sub.kernTable, sub.apple, sub.format, sub.tupleIndex = 1, dict(kern), False, 0, None
        t = f["kern"] = newTable("kern")
        t.version, t.kernTables = 0, [sub]
    if widths:
        h = f["hdmx"] = newTable("hdmx")
        h.version, h.hdmx = 0, {10: {n: 7 for n in ORDER}}
        t = f["LTSH"] = newTable("LTSH")
        t.version, t.yPels = 0, {n: 1 for n in ORDER}
    f.save(tmp_path / "T.ttf")
    return tmp_path / "T.ttf"


def grid(tmp_path, src):
    log = pixel_grid.process(str(src), str(tmp_path / "out.ttf"), 10)
    return log, TTFont(tmp_path / "out.ttf")


def test_legacy_kern_values_land_on_whole_pixels(tmp_path):
    log, f = grid(tmp_path, font(tmp_path, kern={("a", "b"): -160, ("b", "a"): 30}))
    assert f["kern"].kernTables[0].kernTable == {("a", "b"): -200, ("b", "a"): 0}
    assert "2 kern values" in log


def test_stale_device_widths_are_dropped(tmp_path):
    _, f = grid(tmp_path, font(tmp_path, widths=True))
    assert "hdmx" not in f and "LTSH" not in f


def test_joining_glyphs_are_never_widened(tmp_path):
    _, f = grid(tmp_path, font(tmp_path))
    width = {g: f["hmtx"][g][0] for g in ORDER}
    assert width["a"] == width["b"] == 700
    for g in ("line", "block", "beh", "beh.init", "ka", "virama", "ssa", "kssa"):
        assert width[g] == 600, g                      # down: the join only overlaps


def test_baked_tracking_drops_stale_device_widths(tmp_path, monkeypatch):
    f = TTFont(font(tmp_path, widths=True))
    monkeypatch.setattr(strip_trak, "tracking_at", lambda font, size: 12)
    strip_trak.bake(f, 13)
    assert "hdmx" not in f and "LTSH" not in f
