"""feature_cmap step: encode the alternates the baked features substitute."""
import subprocess
import sys
from pathlib import Path

import pytest
from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

ROOT = Path(__file__).resolve().parent.parent
STEP = ROOT / "fonttune" / "steps" / "feature_cmap.py"
MAKE = ROOT / "fonttune" / "steps" / "make_features.py"

FEA = """
languagesystem DFLT dflt;
feature calt { sub o c' by c.calt; } calt;
feature ccmp { sub f i by f_i; } ccmp;
feature liga { sub f f by f_f; } liga;
feature ss01 { sub a by a.ss01; } ss01;
feature ss02 { sub a by a.ss02; sub f by f.ss02; sub o by o.ss02; } ss02;
feature cv01 { sub alpha from [alpha.cv01 alpha.cv01b]; } cv01;
feature ss03 { sub b' c by b.ss03; } ss03;
feature sups { sub o by o.sups; } sups;
"""
NAMES = ["a", "a.ss01", "a.ss02", "alpha", "alpha.cv01", "alpha.cv01b", "b", "b.ss03", "c", "c.calt",
         "f", "f.ss02", "i", "f_i", "f_f", "o", "o.ss02", "o.sups"]
CMAP = {0x61: "a", 0x3b1: "alpha", 0x62: "b", 0x63: "c", 0x66: "f", 0x69: "i", 0x6f: "o"}


def make(path):
    def box(w=500):
        p = TTGlyphPen(None)
        p.moveTo((0, 0)); p.lineTo((0, 500)); p.lineTo((w, 500)); p.lineTo((w, 0)); p.closePath()
        return p.glyph()
    order = [".notdef"] + NAMES
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap(CMAP)
    fb.setupGlyf({n: box() for n in order})
    fb.setupHorizontalMetrics({n: (600, 0) for n in order})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "T", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    addOpenTypeFeaturesFromString(fb.font, FEA)
    fb.font.save(path)
    return path


def run(*args):
    return subprocess.run([sys.executable, "-I", str(STEP), *map(str, args)],
                          capture_output=True, text=True)


def cmap_of(path):
    return TTFont(path).getBestCmap()


def test_single_and_alternate_follow_lookup_order(tmp_path):
    f = make(tmp_path / "t.ttf")
    r = run("--features", "ss01,ss02,cv01", f)
    assert r.returncode == 0, r.stderr
    m = cmap_of(f)
    assert m[0x61] == "a.ss01"          # ss01 comes before ss02 in the lookup list: ss01 wins
    assert m[0x3b1] == "alpha.cv01"     # the first alternate, as a shaper picks for value 1
    assert m[0x6f] == "o.ss02"


def test_character_read_by_always_on_lookup_is_left_alone(tmp_path):
    f = make(tmp_path / "t.ttf")
    r = run("--features", "ss02", f)
    m = cmap_of(f)
    assert m[0x66] == "f"               # f_i (ccmp) and f_f (liga) read it
    assert "not re-encoded: ccmp, liga" in r.stdout


def test_contextual_and_unbaked_features_are_not_touched(tmp_path):
    f = make(tmp_path / "t.ttf")
    run("--features", "ss03", f)
    assert cmap_of(f)[0x62] == "b"      # contextual: no single answer
    run("--features", "ss01", f)
    assert cmap_of(f)[0x6f] == "o"      # ss02/sups were not baked


def test_character_that_is_only_context_is_encoded_and_the_context_follows(tmp_path):
    """calt reads o only as the backtrack of `o c`: the alternate joins that context."""
    f = make(tmp_path / "t.ttf")
    r = run("--features", "ss02", f)
    assert cmap_of(f)[0x6f] == "o.ss02"
    assert "o not re-encoded" not in r.stdout
    cov = [c for t in TTFont(f)["GSUB"].table.LookupList.Lookup for st in t.SubTable
           for c in getattr(getattr(st, "ExtSubTable", st), "BacktrackCoverage", [])]
    assert any("o" in c.glyphs and "o.ss02" in c.glyphs for c in cov)


def test_missing_tag_changes_nothing(tmp_path):
    f = make(tmp_path / "t.ttf")
    before = f.read_bytes()
    r = run("--features", "ss19", f)
    assert r.returncode == 0 and f.read_bytes() == before
    assert "cmap kept" in r.stdout


def test_dry_run_writes_nothing(tmp_path):
    f = make(tmp_path / "t.ttf")
    before = f.read_bytes()
    r = run("--features", "ss01", "--dry-run", f)
    assert f.read_bytes() == before and "1 character(s)" in r.stdout


def test_skip_rule_leaves_font_out(tmp_path):
    f = make(tmp_path / "t.ttf")
    run("--features", "ss01", "--skip", "ss01=t\\.ttf|meaning differs", f)
    assert cmap_of(f)[0x61] == "a"


def test_output_directory(tmp_path):
    f = make(tmp_path / "t.ttf")
    out = tmp_path / "out"
    run("--features", "ss01", "-o", out, f)
    assert cmap_of(out / "t.ttf")[0x61] == "a.ss01" and cmap_of(f)[0x61] == "a"


def shape(path, text, features=None):
    hb = pytest.importorskip("uharfbuzz")
    font = hb.Font(hb.Face(hb.Blob.from_file_path(str(path))))
    buf = hb.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    hb.shape(font, buf, features or {})
    order = TTFont(path).getGlyphOrder()
    return [order[i.codepoint] for i in buf.glyph_infos]


def test_text_shapes_the_same_after_baking(tmp_path):
    """make_features alone vs make_features + feature_cmap: the same glyphs for every string."""
    a = make(tmp_path / "a.ttf")
    b = make(tmp_path / "b.ttf")
    tags = "ss01,ss02,cv01"
    for f in (a, b):
        subprocess.run([sys.executable, "-I", str(MAKE), "--features", tags, f], check=True,
                       capture_output=True)
    assert run("--features", tags, b).returncode == 0
    for text in ("a", "αaο", "fi", "ff", "fa", "oaf", "bc", "afia", "oc", "ooc", "aoc"):
        assert shape(a, text) == shape(b, text), text
