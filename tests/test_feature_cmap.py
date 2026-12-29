"""feature_cmap step: encode the alternates the baked features substitute."""
import itertools
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.recordingPen import RecordingPen
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from fontTools.ttLib.tables import otTables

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


def make(path, fea=FEA, names=NAMES, cmap=CMAP):
    def box(w=500):
        p = TTGlyphPen(None)
        p.moveTo((0, 0)); p.lineTo((0, 500)); p.lineTo((w, 500)); p.lineTo((w, 0)); p.closePath()
        return p.glyph()
    order = [".notdef"] + names
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap(cmap)
    fb.setupGlyf({n: box() for n in order})
    fb.setupHorizontalMetrics({n: (600, 0) for n in order})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "T", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    addOpenTypeFeaturesFromString(fb.font, fea)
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


def test_ligatures_follow_the_reencoded_character(tmp_path):
    """f_i (ccmp) and f_f (liga) read f: they learn f.ss02, so f is encoded and both still form."""
    f = make(tmp_path / "t.ttf")
    subprocess.run([sys.executable, "-I", str(MAKE), "--features", "ss02", f], check=True,
                   capture_output=True)
    r = run("--features", "ss02", f)
    assert r.returncode == 0, r.stderr
    assert cmap_of(f)[0x66] == "f.ss02"
    assert shape(f, "fi") == ["f_i"] and shape(f, "ff") == ["f_f"]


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


# Every kind of lookup that can read the letter `a` before the baked ss01 gets to it,
# plus one after it (sups), which never sees `a` and must not start to.
FEA_READERS = """
languagesystem DFLT dflt;
languagesystem latn dflt;
feature smcp { sub a by a.sc; } smcp;
feature salt { sub a from [a.sc a.sups]; } salt;
feature ss05 { sub a by a i; } ss05;
feature ss06 { rsub a' c by a.sc; } ss06;
feature ccmp { sub o a' by a.sups; sub a' d by a.sc; } ccmp;
feature liga { sub l o g a by logo; sub a a by a_a; sub a b by a_b; } liga;
feature calt { sub a c' by c.calt; } calt;
feature ss01 { sub a by a.ss01; } ss01;
feature sups { sub a by a.sups; } sups;
"""
READER_NAMES = ["a", "a.ss01", "a.sc", "a.sups", "a_a", "a_b", "logo", "b", "c", "c.calt", "d",
                "g", "i", "l", "o"]
READER_CMAP = {ord(c): c for c in "abcdgilo"}
FEATURE_SETS = [{}, {"smcp": True}, {"salt": True}, {"salt": 2}, {"ss05": True}, {"ss06": True},
                {"sups": True}, {"ss01": True}, {"liga": False}, {"smcp": True, "sups": True}]


def shaper(path):
    hb = pytest.importorskip("uharfbuzz")
    font = hb.Font(hb.Face(hb.Blob.from_file_path(str(path))))
    order = TTFont(path).getGlyphOrder()

    def run_(text, features):
        buf = hb.Buffer()
        buf.add_str(text)
        buf.guess_segment_properties()
        hb.shape(font, buf, features)
        return [order[i.codepoint] for i in buf.glyph_infos]
    return run_


def differences(before, after, alphabet, longest):
    a, b = shaper(before), shaper(after)
    texts = ("".join(t) for n in range(1, longest + 1) for t in itertools.product(alphabet, repeat=n))
    return [(t, f, a(t, f), b(t, f)) for t in texts for f in FEATURE_SETS if a(t, f) != b(t, f)]


def baked_pair(tmp_path, tags, *args, **font):
    """-> (reference with make_features only, the same font after feature_cmap, its run)."""
    a, b = make(tmp_path / "a.ttf", **font), make(tmp_path / "b.ttf", **font)
    for f in (a, b):
        subprocess.run([sys.executable, "-I", str(MAKE), "--features", tags, *args, f], check=True,
                       capture_output=True)
    r = run("--features", tags, *args, b)
    assert r.returncode == 0, r.stderr
    return a, b, r


def test_every_lookup_that_reads_the_letter_learns_the_alternate(tmp_path):
    a, b, r = baked_pair(tmp_path, "ss01", fea=FEA_READERS, names=READER_NAMES, cmap=READER_CMAP)
    assert cmap_of(b)[0x61] == "a.ss01", r.stdout
    assert differences(a, b, "abcdgilo", 4)[:5] == []


def test_letter_stays_when_a_lookup_treats_the_alternate_differently(tmp_path):
    """liga ligates a.ss01+b but not a+b: encoding a.ss01 would create a ligature."""
    fea = """
    languagesystem DFLT dflt;
    feature liga { sub a.ss01 b by a_b; } liga;
    feature ss01 { sub a by a.ss01; } ss01;
    """
    a, b, r = baked_pair(tmp_path, "ss01", fea=fea, names=READER_NAMES, cmap=READER_CMAP)
    assert cmap_of(b)[0x61] == "a"
    assert "a not re-encoded: liga" in r.stdout
    assert differences(a, b, "ab", 2) == []


def class_context(path):
    """calt as a class-based chaining context (format 2): `a` before `d` becomes a.sc."""
    f = make(path, fea="""
        languagesystem DFLT dflt;
        lookup SC { sub a by a.sc; sub a.ss01 by a.sups; } SC;
        feature calt { sub a' lookup SC d; } calt;
        feature ss01 { sub a by a.ss01; } ss01;
    """, names=READER_NAMES, cmap=READER_CMAP)
    font = TTFont(f)
    gsub = font["GSUB"].table
    chain = next(lk for lk in gsub.LookupList.Lookup if lk.LookupType == 6)
    old = chain.SubTable[0]
    # as a real font has it: the nested lookup knows only `a`
    for lk in gsub.LookupList.Lookup:
        if lk.LookupType == 1 and lk.SubTable[0].mapping.get("a") == "a.sc":
            del lk.SubTable[0].mapping["a.ss01"]
    st = otTables.ChainContextSubst()
    st.Format = 2
    st.Coverage = otTables.Coverage()
    st.Coverage.glyphs = ["a"]
    st.BacktrackClassDef, st.InputClassDef, st.LookAheadClassDef = (otTables.ClassDef() for _ in range(3))
    st.BacktrackClassDef.classDefs = {}
    st.InputClassDef.classDefs = {"a": 1}
    st.LookAheadClassDef.classDefs = {"d": 1}
    rule = otTables.ChainSubClassRule()
    rule.Backtrack, rule.Input, rule.LookAhead = [], [], [1]
    rule.BacktrackGlyphCount, rule.InputGlyphCount, rule.LookAheadGlyphCount = 0, 1, 1
    rule.SubstLookupRecord, rule.SubstCount = old.SubstLookupRecord, len(old.SubstLookupRecord)
    rules = otTables.ChainSubClassSet()
    rules.ChainSubClassRule, rules.ChainSubClassRuleCount = [rule], 1
    st.ChainSubClassSet, st.ChainSubClassSetCount = [None, rules], 2
    chain.SubTable = [st]
    font.save(f)
    return f


def test_class_based_context_learns_the_alternate(tmp_path):
    a, b = class_context(tmp_path / "a.ttf"), class_context(tmp_path / "b.ttf")
    for f in (a, b):
        subprocess.run([sys.executable, "-I", str(MAKE), "--features", "ss01", f], check=True,
                       capture_output=True)
    assert shaper(a)("ad", {}) == ["a.sc", "d"]
    r = run("--features", "ss01", b)
    assert cmap_of(b)[0x61] == "a.ss01", r.stdout + r.stderr
    assert differences(a, b, "ad", 3)[:5] == []


# As real fonts are built (Akt ligatures, SF Pro digits): the designer already wrote rules
# for the alternate, next to the ones for the letter.
FEA_PARALLEL = """
languagesystem DFLT dflt;
languagesystem latn dflt;
feature liga { sub a b by a_b; sub a.ss01 b by a_b.ss01; } liga;
feature calt {
    sub [a] c' by c.calt;
    sub [a.ss01] c' by c.calt;
} calt;
feature ss01 { sub a by a.ss01; sub a_b by a_b.ss01; } ss01;
"""


def test_the_fonts_own_rules_for_the_alternate_do_not_block_it(tmp_path):
    names = READER_NAMES + ["a_b.ss01"]
    a, b, r = baked_pair(tmp_path, "ss01", fea=FEA_PARALLEL, names=names, cmap=READER_CMAP)
    assert cmap_of(b)[0x61] == "a.ss01", r.stdout
    assert differences(a, b, "abc", 3)[:5] == []


def test_alternate_stays_when_its_own_rule_ends_somewhere_else(tmp_path):
    """a+b ligates to a_b, a.ss01+b to another glyph that nothing turns a_b into."""
    fea = """
    languagesystem DFLT dflt;
    feature liga { sub a b by a_b; sub a.ss01 b by a_a; } liga;
    feature ss01 { sub a by a.ss01; } ss01;
    """
    a, b, r = baked_pair(tmp_path, "ss01", fea=fea, names=READER_NAMES, cmap=READER_CMAP)
    assert cmap_of(b)[0x61] == "a", r.stdout
    assert differences(a, b, "ab", 2) == []


def test_fonts_with_hundreds_of_lookups(tmp_path):
    """Google Sans has 800: lookups that touch neither glyph must not pile up on the stack."""
    others = "".join(f"feature ss{n:02} {{ lookup L{n} {{ sub b by c; }} L{n}; }} ss{n:02};\n"
                     for n in range(2, 20))
    many = "".join(f"lookup M{n} {{ sub b by c; }} M{n};\n" for n in range(600))
    calls = "".join(f"feature locl {{ lookup M{n}; }} locl;\n" for n in range(600))
    fea = f"""
    languagesystem DFLT dflt;
    {others}{many}{calls}
    feature ss01 {{ sub a by a.ss01; }} ss01;
    """
    f = make(tmp_path / "t.ttf", fea=fea, names=READER_NAMES, cmap=READER_CMAP)
    r = run("--features", "ss01", f)
    assert r.returncode == 0, r.stderr[-500:]
    assert cmap_of(f)[0x61] == "a.ss01"


def test_aalt_never_keeps_a_letter_unencoded(tmp_path):
    """aalt is the glyph picker, applied to no text: it may not block the letter."""
    fea = """
    languagesystem DFLT dflt;
    feature aalt { sub a from [a.sc a.sups]; sub a.ss01 from [c d]; } aalt;
    feature ss01 { sub a by a.ss01; } ss01;
    """
    _, b, r = baked_pair(tmp_path, "ss01", fea=fea, names=READER_NAMES, cmap=READER_CMAP)
    assert cmap_of(b)[0x61] == "a.ss01", r.stdout


def test_a_substitution_every_shaper_runs_first_is_part_of_the_letter(tmp_path):
    """rvrn (first stage, always on) already gives a.ss01: a later rule for `a` never saw
    an `a`, so it must not start matching the alternate (Geologica Italic's ordinals)."""
    fea = """
    languagesystem DFLT dflt;
    feature smcp { sub o a' by a.sc; } smcp;
    feature rvrn { sub a by a.ss01; } rvrn;
    feature ss01 { sub a by a.ss01; } ss01;
    """
    a, b, r = baked_pair(tmp_path, "ss01", fea=fea, names=READER_NAMES, cmap=READER_CMAP)
    assert cmap_of(b)[0x61] == "a.ss01", r.stdout
    assert differences(a, b, "ao", 3)[:5] == []


def test_an_optional_feature_keeps_its_own_rule_for_the_alternate(tmp_path):
    """Syne: tnum has its own tabular form of the lining digit the baked feature picks."""
    fea = """
    languagesystem DFLT dflt;
    feature tnum { sub a by a.sc; sub a.ss01 by a.sups; } tnum;
    feature ss01 { sub a by a.ss01; } ss01;
    """
    a, b, r = baked_pair(tmp_path, "ss01", fea=fea, names=READER_NAMES, cmap=READER_CMAP)
    assert cmap_of(b)[0x61] == "a.ss01", r.stdout
    assert shaper(b)("a", {"tnum": True}) == ["a.sups"]
    assert shaper(b)("a", {}) == shaper(a)("a", {}) == ["a.ss01"]


def test_a_private_use_code_does_not_count_as_encoded(tmp_path):
    """Inter gives its alternates Private Use codes; the autohinter knows no script for them."""
    _, b, r = baked_pair(tmp_path, "ss01", fea="feature ss01 { sub a by a.ss01; } ss01;",
                         names=READER_NAMES, cmap={**READER_CMAP, 0xE000: "a.ss01"})
    m = cmap_of(b)
    assert m[0x61] == "a.ss01" and m[0xE000] == "a.ss01", r.stdout


def test_a_glyph_with_its_own_code_gets_no_new_rules(tmp_path):
    """Teaching liga about a.ss01 would also ligate the Private Use character that shows it."""
    fea = """
    languagesystem DFLT dflt;
    feature liga { sub a b by a_b; } liga;
    feature ss01 { sub a by a.ss01; } ss01;
    """
    a, b, r = baked_pair(tmp_path, "ss01", fea=fea, names=READER_NAMES,
                         cmap={**READER_CMAP, 0xE000: "a.ss01"})
    assert cmap_of(b)[0x61] == "a", r.stdout
    assert differences(a, b, "a\ue000b", 2) == []


# CFF fonts: hints live in each glyph, so encoding an alternate does not align it.
# A ring from the baseline overshoot to the x-height overshoot, like Manrope's o.
STEMS_OK = [-30, 165, 810, 165, "hstem"]       # stems -30..135 and 945..1110
STEMS_OFF = [-30, 165, 975, 139, "hstem"]      # Manrope 5.000 a.ss01: the top stem starts at the top
BLUES = [-30, 0, 1080, 1110]


def ring(pen, k=0.5523):
    def oval(x0, y0, x1, y1, ccw):
        cx, cy, rx, ry = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2, (y1 - y0) / 2
        s = 1 if ccw else -1
        pen.moveTo((cx, cy - ry))
        pen.curveTo((cx + s * k * rx, cy - ry), (cx + s * rx, cy - k * ry), (cx + s * rx, cy))
        pen.curveTo((cx + s * rx, cy + k * ry), (cx + s * k * rx, cy + ry), (cx, cy + ry))
        pen.curveTo((cx - s * k * rx, cy + ry), (cx - s * rx, cy + k * ry), (cx - s * rx, cy))
        pen.curveTo((cx - s * rx, cy - k * ry), (cx - s * k * rx, cy - ry), (cx, cy - ry))
        pen.closePath()
    oval(60, -30, 940, 1110, True)
    oval(220, 135, 780, 945, False)


def slab(pen):
    """Flat from the baseline to the x-height."""
    pen.moveTo((100, 0)); pen.lineTo((900, 0)); pen.lineTo((900, 1080)); pen.lineTo((100, 1080))
    pen.closePath()


def tall(pen):
    """An ascender: flat from the baseline to 1440."""
    pen.moveTo((100, 0)); pen.lineTo((900, 0)); pen.lineTo((900, 1440)); pen.lineTo((100, 1440))
    pen.closePath()


def make_cff(path, draw=ring, hints=STEMS_OFF, ascenders=""):
    """ascenders: letters that, like those of many fonts, have no stem edge at their top."""
    def glyph(draw, hints):
        pen = T2CharStringPen(1000, None)
        draw(pen)
        cs = pen.getCharString()
        cs.program[1:1] = hints                  # after the width
        return cs
    order = [".notdef", "a", "a.ss01", "o", *ascenders]
    fb = FontBuilder(2000, isTTF=False)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap({0x61: "a", 0x6f: "o", **{ord(c): c for c in ascenders}})
    fb.setupCFF("T", {}, {".notdef": glyph(slab, []), "a": glyph(slab, []),
                          "a.ss01": glyph(draw, hints), "o": glyph(ring, STEMS_OK),
                          **{c: glyph(tall, [0, 165, "hstem"]) for c in ascenders}},
                {"BlueValues": BLUES + ([1440, 1470] if ascenders else []), "BlueScale": 0.03796,
                 "BlueShift": 7, "BlueFuzz": 0})
    fb.setupHorizontalMetrics({n: (1000, 0) for n in order})
    fb.setupHorizontalHeader(ascent=1600, descent=-400)
    fb.setupNameTable({"familyName": "T", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    addOpenTypeFeaturesFromString(fb.font, "feature ss01 { sub a by a.ss01; } ss01;")
    fb.font.save(path)
    return path


def charstring(path, glyph="a.ss01"):
    font = TTFont(path)
    cs = font["CFF "].cff[0].CharStrings[glyph]
    pen = RecordingPen()
    cs.draw(pen)
    return cs.program, pen.value, cs.width


def height(path, char, ppem):
    """Top of the rendered letter above the baseline, in pixels."""
    import freetype
    face = freetype.Face(str(path))
    face.set_char_size(ppem * 64, 0, 72, 72)
    face.load_char(char, freetype.FT_LOAD_RENDER | freetype.FT_LOAD_TARGET_LIGHT)
    bitmap = face.glyph.bitmap
    return face.glyph.bitmap_top - 1 + max(bitmap.buffer[:bitmap.width]) / 255


needs_fontforge = pytest.mark.skipif(not shutil.which("fontforge"), reason="needs fontforge")


@needs_fontforge
def test_cff_alternate_is_as_tall_as_its_neighbours(tmp_path):
    pytest.importorskip("freetype")
    f = make_cff(tmp_path / "t.otf")
    _, outline, width = charstring(f)
    r = run("--features", "ss01", f)
    assert r.returncode == 0, r.stderr
    assert cmap_of(f)[0x61] == "a.ss01" and "re-hinted: a.ss01" in r.stdout, r.stdout
    assert charstring(f)[1:] == (outline, width)                     # only the hints change
    off = {p: (height(f, "a", p), height(f, "o", p)) for p in range(11, 25)
           if abs(height(f, "a", p) - height(f, "o", p)) > 0.1}
    assert not off, off


@needs_fontforge
@pytest.mark.parametrize("draw, hints", [(ring, STEMS_OK), (slab, [0, -21, 1101, -20, "hstem"])],
                         ids=["stems", "ghost-edges"])
def test_cff_alternate_with_good_hints_keeps_them(tmp_path, draw, hints):
    f = make_cff(tmp_path / "t.otf", draw, hints)
    before = charstring(f)
    r = run("--features", "ss01", f)
    assert r.returncode == 0 and "re-hinted" not in r.stdout, r.stdout + r.stderr
    assert charstring(f) == before and cmap_of(f)[0x61] == "a.ss01"


@pytest.mark.parametrize("fontforge", [None, "#!/bin/sh\nexit 3\n"], ids=["missing", "failing"])
def test_cff_without_a_working_fontforge_says_so_and_still_encodes(tmp_path, fontforge):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if fontforge:
        (bin_dir / "fontforge").write_text(fontforge)
        (bin_dir / "fontforge").chmod(0o755)
    f = make_cff(tmp_path / "t.otf")
    before = charstring(f)
    r = subprocess.run([sys.executable, "-I", str(STEP), "--features", "ss01", str(f)],
                       capture_output=True, text=True, env={**os.environ, "PATH": str(bin_dir)})
    assert r.returncode == 0, r.stderr
    assert "a.ss01 keep" in r.stdout and "fontforge" in r.stdout, r.stdout
    assert charstring(f) == before and cmap_of(f)[0x61] == "a.ss01"


@needs_fontforge
def test_cff_zone_the_fonts_own_letters_do_not_use_is_not_a_miss(tmp_path):
    """Source Serif Pro italic: b h l have no edge at their top, so an alternate without one is
    hinted like them; re-hinting it alone made it up to 1.65 px taller."""
    f = make_cff(tmp_path / "t.otf", tall, [0, 165, "hstem"], ascenders="bdh")
    before = charstring(f)
    r = run("--features", "ss01", f)
    assert r.returncode == 0 and "re-hinted" not in r.stdout, r.stdout + r.stderr
    assert charstring(f) == before and cmap_of(f)[0x61] == "a.ss01"


def foot(pen):
    """The ring and a foot from -30 to 100: two real stems start at the baseline."""
    ring(pen)
    pen.moveTo((950, -30)); pen.lineTo((1200, -30)); pen.lineTo((1200, 100)); pen.lineTo((950, 100))
    pen.closePath()


def stem_tops(draw, tmp_path):
    """Top edges of a.ss01 after re-hinting an a.ss01 whose designer hinted -30..100 at the bottom."""
    sys.path.insert(0, str(STEP.parent))
    import cff_hints
    f = make_cff(tmp_path / "t.otf", draw, [-30, 130, 1010, 139, "hstem"])
    r = run("--features", "ss01", f)
    assert r.returncode == 0 and "re-hinted: a.ss01" in r.stdout, r.stdout + r.stderr
    return cff_hints.edges(charstring(f)[0])[1]


@needs_fontforge
def test_cff_designers_stem_that_reaches_a_zone_is_kept(tmp_path):
    tops = stem_tops(foot, tmp_path)
    assert 100 in tops and 135 not in tops, tops       # fontforge alone would add -30..135


@needs_fontforge
def test_cff_designers_stem_that_is_not_drawn_is_dropped(tmp_path):
    """Manrope 5.000 a.ss01 says its bottom bowl ends at 135; it ends at 107, like d and b."""
    tops = stem_tops(ring, tmp_path)          # the ring has nothing at 100
    assert 135 in tops and 100 not in tops, tops


def stemmed(pen):
    """The ring and a stem standing flat on 0, like the right side of Manrope's a."""
    ring(pen)
    pen.moveTo((950, 0)); pen.lineTo((1200, 0)); pen.lineTo((1200, 1080)); pen.lineTo((950, 1080))
    pen.closePath()


@needs_fontforge
def test_cff_designers_ghost_edge_does_not_push_out_the_bowls_stem(tmp_path):
    sys.path.insert(0, str(STEP.parent))
    import cff_hints
    # -30..100 is not drawn; the ghost edge at 0 is, and it overlaps the bowl's -30..135
    f = make_cff(tmp_path / "t.otf", stemmed, [-30, 130, -79, -21, 1110, 139, "hstem"])
    r = run("--features", "ss01", f)
    assert r.returncode == 0 and "re-hinted: a.ss01" in r.stdout, r.stdout + r.stderr
    bottom, top = cff_hints.edges(charstring(f)[0])
    assert -30 in bottom and 135 in top, (bottom, top)


def bar(pen):
    """The ring and a bar with a straight side written as a curve (Source Serif .bgr forms)."""
    ring(pen)
    pen.moveTo((300, 450)); pen.lineTo((700, 450))
    pen.curveTo((700, 500), (700, 550), (700, 600))
    pen.lineTo((300, 600))
    pen.closePath()


@needs_fontforge
def test_cff_straight_curve_is_not_an_outline_change(tmp_path):
    f = make_cff(tmp_path / "t.otf", bar)
    outline = charstring(f)[1]
    r = run("--features", "ss01", f)
    assert r.returncode == 0 and "re-hinted: a.ss01" in r.stdout, r.stdout + r.stderr
    assert [pts[-1:] for _, pts in charstring(f)[1]] == [pts[-1:] for _, pts in outline]


def test_cff_cid_keyed_fonts_are_left_alone_and_say_why(tmp_path):
    sys.path.insert(0, str(STEP.parent))
    import cff_hints
    f = make_cff(tmp_path / "t.otf")
    font = TTFont(f)
    assert "a.ss01" in font["CFF "].cff[0].CharStrings      # loaded before ROS renames them
    font["CFF "].cff[0].ROS = ("Adobe", "Identity", 0)
    assert cff_hints.fix(f, font, ["a.ss01"]) == ([], {"a.ss01": "CID-keyed fonts are not re-hinted"})


def test_cff_seac_alternate_does_not_stop_the_step(tmp_path):
    f = make_cff(tmp_path / "t.otf")
    font = TTFont(f, recalcBBoxes=False)
    cs = font["CFF "].cff[0].CharStrings["a.ss01"]
    cs.decompile()
    cs.program[:] = [1000, 0, 0, 34, 194, "endchar"]
    font.save(f)
    r = run("--features", "ss01", f)
    assert r.returncode == 0, r.stderr
    assert cmap_of(f)[0x61] == "a.ss01"


# Complex-script shapers run ccmp, locl and their shaping features BEFORE calt, whatever
# the lookup order says: those lookups see the letter before the baked feature does.
def same_text(a, b, alphabet, longest=3):
    x, y = shaper(a), shaper(b)
    texts = ("".join(t) for n in range(1, longest + 1) for t in itertools.product(alphabet, repeat=n))
    return [(t, x(t, {}), y(t, {})) for t in texts if x(t, {}) != y(t, {})]


STAGED = {
    "arabic-positional": ("arab", 0x628, 0x62A, """
        feature ss01 { sub beh by beh.ss; } ss01;
        feature init { sub beh by beh.a; } init;
        feature medi { sub beh by beh.b; } medi;
        feature fina { sub beh by beh.c; } fina;"""),
    "arabic-ccmp": ("arab", 0x628, 0x62A, """
        feature ss01 { sub beh by beh.ss; } ss01;
        feature ccmp { sub beh other by lig; } ccmp;"""),
    "arabic-under-DFLT": ("DFLT", 0x628, 0x62A, """
        feature ss01 { sub beh by beh.ss; } ss01;
        feature init { sub beh by beh.a; } init;"""),
    "indic-akhn": ("dev2", 0x915, 0x94D, """
        feature ss01 { sub beh by beh.ss; } ss01;
        feature akhn { sub beh other by lig; } akhn;"""),
    "use-rkrf": ("dogr", 0x11819, 0x11839, """
        feature ss01 { sub beh by beh.ss; } ss01;
        feature rkrf { sub beh other by lig; } rkrf;"""),
    "use-locl-context": ("dogr", 0x11819, 0x11839, """
        feature ss01 { sub beh by beh.ss; } ss01;
        lookup A { sub beh by beh.a; } A;
        feature locl { sub beh' lookup A other; } locl;"""),
    "early-output-read-by-a-later-early-lookup": ("dev2", 0x915, 0x94D, """
        feature ss01 { sub beh by beh.ss; } ss01;
        lookup N { sub beh.a by beh.b; } N;
        lookup C { sub beh by beh.a; } C;
        feature ccmp { lookup C; } ccmp;
        feature akhn { lookup N; } akhn;"""),
}
STAGED_NAMES = ["beh", "beh.ss", "beh.a", "beh.b", "beh.c", "other", "lig"]


@pytest.mark.parametrize("case", STAGED, ids=list(STAGED))
def test_lookups_of_an_earlier_shaper_stage_learn_the_alternate(tmp_path, case):
    script, first, second, fea = STAGED[case]
    systems = "languagesystem DFLT dflt;" + ("" if script == "DFLT" else f"languagesystem {script} dflt;")
    a, b, r = baked_pair(tmp_path, "ss01", fea=systems + fea, names=STAGED_NAMES,
                         cmap={first: "beh", second: "other", 0x20: "other"})
    assert cmap_of(b)[first] == "beh.ss", r.stdout
    assert same_text(a, b, chr(first) + chr(second) + " ") == []


def test_default_shaper_keeps_lookup_order(tmp_path):
    """In Latin text ccmp has no stage of its own: a ccmp after ss01 only ever sees a.ss01."""
    fea = """
    languagesystem DFLT dflt;
    languagesystem latn dflt;
    languagesystem arab dflt;
    feature ss01 { sub a by a.ss01; } ss01;
    feature ccmp { sub a by a.sc; } ccmp;
    """
    a, b, r = baked_pair(tmp_path, "ss01", fea=fea, names=READER_NAMES, cmap=READER_CMAP)
    assert cmap_of(b)[0x61] == "a.ss01", r.stdout
    assert same_text(a, b, "ab") == []


def test_lookup_two_shapers_order_differently_keeps_the_character(tmp_path):
    """A digit can be in Latin or Arabic text: ccmp runs after ss01 in one and before it in the
    other, so no cmap serves both."""
    fea = """
    languagesystem DFLT dflt;
    languagesystem latn dflt;
    languagesystem arab dflt;
    feature ss01 { sub one by one.ss; } ss01;
    feature ccmp { sub one by one.a; } ccmp;
    """
    a, b, r = baked_pair(tmp_path, "ss01", fea=fea, names=["one", "one.ss", "one.a", "a", "beh"],
                         cmap={0x31: "one", 0x61: "a", 0x628: "beh"})
    assert cmap_of(b)[0x31] == "one", r.stdout
    assert "1 not re-encoded: ccmp" in r.stdout
    assert same_text(a, b, "a1\u0628") == []


# Marks: a lookup can skip every mark outside a mark filtering set (or attachment class).
# The alternate of a mark has to be in the same ones, or the lookup no longer sees it.
MARK_NAMES = ["a", "i", "dotless", "dot", "dot.ss", "below"]
MARK_CMAP = {0x61: "a", 0x69: "i", 0x307: "dot", 0x323: "below"}


def mark_font(path, flag, attach=None):
    """ccmp drops the dot of i under a mark above, ignoring other marks (the dot below)."""
    f = make(path, fea=f"""
        languagesystem DFLT dflt;
        @ABOVE = [dot];
        markClass [dot] <anchor 0 0> @UNUSED;
        lookup DOTLESS {{ sub i by dotless; }} DOTLESS;
        feature ccmp {{ lookupflag {flag} @ABOVE; sub i' lookup DOTLESS @ABOVE; }} ccmp;
        feature ss01 {{ sub dot by dot.ss; }} ss01;
        table GDEF {{ GlyphClassDef [a i dotless], , [dot dot.ss below], ; }} GDEF;
    """, names=MARK_NAMES, cmap=MARK_CMAP)
    if attach:
        font = TTFont(f)
        gdef = font["GDEF"].table
        gdef.MarkAttachClassDef = otTables.MarkAttachClassDef()
        gdef.MarkAttachClassDef.classDefs = dict(attach)
        font.save(f)
    return f


@pytest.mark.parametrize("flag, attach", [
    ("UseMarkFilteringSet", None),
    ("MarkAttachmentType", None),
], ids=["filtering-set", "attachment-class"])
def test_a_reencoded_mark_stays_in_its_mark_classes(tmp_path, flag, attach):
    a, b = mark_font(tmp_path / "a.ttf", flag), mark_font(tmp_path / "b.ttf", flag)
    for f in (a, b):
        subprocess.run([sys.executable, "-I", str(MAKE), "--features", "ss01", f], check=True,
                       capture_output=True)
    r = run("--features", "ss01", b)
    assert cmap_of(b)[0x307] == "dot.ss", r.stdout + r.stderr
    assert same_text(a, b, "ai\u0307\u0323", 4) == []


def test_a_mark_whose_alternate_is_of_another_attachment_class_stays(tmp_path):
    f = mark_font(tmp_path / "t.ttf", "MarkAttachmentType")
    font = TTFont(f)
    font["GDEF"].table.MarkAttachClassDef.classDefs["dot.ss"] = 7
    font.save(f)
    before = TTFont(f)["GSUB"].compile(TTFont(f))
    r = run("--features", "ss01", f)
    assert cmap_of(f)[0x307] == "dot", r.stdout
    assert "not re-encoded: GDEF (mark attachment class)" in r.stdout
    assert TTFont(f)["GSUB"].compile(TTFont(f)) == before


def nested_shared(tmp_path, ccmp_input):
    """One nested lookup, called by frac before the baked ss01 and by ccmp after it
    (IBM Plex Condensed: g.alt02 for the superiors after a fraction slash and for g
    before an accent)."""
    fea = f"""
    languagesystem DFLT dflt;
    lookup ALT {{ sub a by a.sups; sub o by a_a; }} ALT;
    feature frac {{ sub d o' lookup ALT; }} frac;
    feature ss01 {{ sub a by a.ss01; }} ss01;
    feature ccmp {{ sub {ccmp_input}' lookup ALT b; }} ccmp;
    """
    return baked_pair(tmp_path, "ss01", fea=fea, names=READER_NAMES, cmap=READER_CMAP)


def test_a_caller_that_never_matches_the_alternate_does_not_block_it(tmp_path):
    a, b, r = nested_shared(tmp_path, "a")
    assert cmap_of(b)[0x61] == "a.ss01", r.stdout
    assert differences(a, b, "abdo", 4)[:5] == []


def test_a_caller_that_matches_the_alternate_still_keeps_the_letter(tmp_path):
    """ccmp applies the nested lookup to a.ss01 too: a rule for it would change the text."""
    a, b, r = nested_shared(tmp_path, "[a a.ss01]")
    assert cmap_of(b)[0x61] == "a", r.stdout
    assert differences(a, b, "abdo", 4)[:5] == []


def arab_without(tmp_path, arab, *args):
    """arab: the only feature the font's arab script registers. `g` stands for a
    character every script shares (an asterisk, an arrow)."""
    fea = f"""
    languagesystem DFLT dflt;
    languagesystem latn dflt;
    feature calt {{ sub b c' by c.calt; }} calt;
    feature ss01 {{ sub a by a.ss01; sub asterisk by a.sc; }} ss01;
    {arab}
    """
    fonts = {"fea": fea, "names": READER_NAMES + ["asterisk"],
             "cmap": {**READER_CMAP, 0x2a: "asterisk"}}
    return baked_pair(tmp_path, "ss01", *args, **fonts)


ARABIC = "\u0627"       # not in the font: only says which script the run is


def test_a_shared_character_stays_when_a_script_does_not_get_the_bake(tmp_path):
    """Google Sans: arab registers neither calt nor the ss tags, so its asterisks
    and arrows must not change."""
    a, b, r = arab_without(tmp_path, "feature liga { script arab; sub b c by a_b; } liga;")
    assert cmap_of(b)[0x2a] == "asterisk", r.stdout
    assert cmap_of(b)[0x61] == "a.ss01"     # a Latin letter is not in Arabic runs
    assert "* not re-encoded: arab" in r.stdout
    assert shaper(b)(ARABIC + "*", {}) == shaper(a)(ARABIC + "*", {})


def test_a_shared_character_is_encoded_when_every_script_gets_the_bake(tmp_path):
    """arab registers ss01 itself, so make_features bakes it there too."""
    a, b, r = arab_without(tmp_path, "feature ss01 { script arab; sub asterisk by a.sc; } ss01;")
    assert cmap_of(b)[0x2a] == "a.sc", r.stdout
    assert shaper(b)(ARABIC + "*", {}) == shaper(a)(ARABIC + "*", {})


def test_the_carrier_decides_which_scripts_get_the_bake(tmp_path):
    """--target liga: arab has a liga, so it takes the bake and the asterisk with it."""
    a, b, r = arab_without(tmp_path, "feature liga { script DFLT; sub b d by a_b; "
                           "script latn; sub b d by a_b; script arab; sub b c by a_b; } liga;",
                           "--target", "liga")
    assert cmap_of(b)[0x2a] == "a.sc", r.stdout + r.stderr
    assert shaper(b)(ARABIC + "*", {}) == shaper(a)(ARABIC + "*", {})
