"""even_spacing step: a font with no GPOS kern feature gets one."""
import subprocess
import sys
from pathlib import Path

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables import otTables as ot

ROOT = Path(__file__).resolve().parent.parent
STEP = ROOT / "fonttune" / "steps" / "even_spacing.py"


def font(gpos=None):
    """Lowercase a-e as boxes with uneven sidebearings; gpos: None (no table),
    'empty' (a GPOS with no features, as GFS Neohellenic Bold) or 'other'
    (a features list without kern, in a latn script)."""
    sb = {"a": 40, "b": 160, "c": 20, "d": 120, "e": 60}
    glyphs = {".notdef": TTGlyphPen(None).glyph()}
    for n, m in sb.items():
        p = TTGlyphPen(None)
        p.moveTo((m, 0)); p.lineTo((m, 500)); p.lineTo((600 - m, 500)); p.lineTo((600 - m, 0)); p.closePath()
        glyphs[n] = p.glyph()
    order = [".notdef", *sb]
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap({ord(n): n for n in sb})
    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics({n: (600, 0) for n in order})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "T", "styleName": "Regular"})
    fb.setupOS2(sxHeight=500, sCapHeight=700)
    fb.setupPost()
    f = fb.font
    if gpos:
        t = ot.GPOS(); t.Version = 0x00010000
        t.ScriptList = ot.ScriptList(); t.ScriptList.ScriptRecord = []
        t.FeatureList = ot.FeatureList(); t.FeatureList.FeatureRecord = []
        t.LookupList = ot.LookupList(); t.LookupList.Lookup = []
        if gpos == "other":
            ls = ot.LangSys(); ls.LookupOrder = None; ls.ReqFeatureIndex = 0xFFFF
            ls.FeatureIndex = [0]; ls.FeatureCount = 1
            sc = ot.Script(); sc.DefaultLangSys = ls; sc.LangSysRecord = []
            r = ot.ScriptRecord(); r.ScriptTag = "latn"; r.Script = sc
            t.ScriptList.ScriptRecord.append(r)
            fe = ot.Feature(); fe.FeatureParams = None; fe.LookupListIndex = []; fe.LookupCount = 0
            fr = ot.FeatureRecord(); fr.FeatureTag = "mark"; fr.Feature = fe
            t.FeatureList.FeatureRecord.append(fr)
        f["GPOS"] = newTable("GPOS"); f["GPOS"].table = t
    return f


def run(tmp_path, gpos):
    src = tmp_path / "in" / "T.ttf"; src.parent.mkdir()
    font(gpos).save(src)
    out = tmp_path / "out"
    r = subprocess.run([sys.executable, "-I", str(STEP), "--script", "latin", "-o", str(out), str(src)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r, out / "T.ttf"


def kern_pairs(path):
    t = TTFont(path)["GPOS"].table
    recs = t.FeatureList.FeatureRecord
    assert [r.FeatureTag for r in recs] == sorted(r.FeatureTag for r in recs)
    kern = [i for i, r in enumerate(recs) if r.FeatureTag == "kern"]
    assert len(kern) == 1
    for sr in t.ScriptList.ScriptRecord:                      # reachable from every script
        assert kern[0] in sr.Script.DefaultLangSys.FeatureIndex
    return [i for i in recs[kern[0]].Feature.LookupListIndex]


def test_font_without_gpos_gets_a_kern_feature(tmp_path):
    r, out = run(tmp_path, None)
    assert "class-pair corrections" in r.stdout and "skipped" not in r.stdout
    assert kern_pairs(out)


def test_gpos_without_features_gets_a_kern_feature(tmp_path):
    r, out = run(tmp_path, "empty")
    assert "class-pair corrections" in r.stdout
    assert kern_pairs(out)


def test_gpos_with_other_features_keeps_them_and_gains_kern(tmp_path):
    r, out = run(tmp_path, "other")
    assert kern_pairs(out)
    t = TTFont(out)["GPOS"].table
    assert [x.FeatureTag for x in t.FeatureList.FeatureRecord] == ["kern", "mark"]
    ls = t.ScriptList.ScriptRecord[0].Script.DefaultLangSys
    assert sorted(t.FeatureList.FeatureRecord[i].FeatureTag for i in ls.FeatureIndex) == ["kern", "mark"]


def test_kern_values_are_applied_by_harfbuzz(tmp_path):
    hb = __import__("pytest").importorskip("uharfbuzz")
    _, out = run(tmp_path, "empty")
    font_ = hb.Font(hb.Face(hb.Blob.from_file_path(str(out))))

    def adv(feats):
        b = hb.Buffer(); b.add_str("ab"); b.guess_segment_properties()
        hb.shape(font_, b, feats)
        return b.glyph_positions[0].x_advance
    assert adv({"kern": True}) != adv({"kern": False})
