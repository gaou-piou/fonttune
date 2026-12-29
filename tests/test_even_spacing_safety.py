"""even_spacing: the designer's kerning stays, nothing starts to overlap, and the
corrections reach every script asked for."""
import subprocess
import sys
from pathlib import Path

import pytest
from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables._k_e_r_n import KernTable_format_0, KernTable_format_unkown
from fontTools.ttLib.tables.TupleVariation import TupleVariation

hb = pytest.importorskip("uharfbuzz")
ROOT = Path(__file__).resolve().parent.parent
STEP = ROOT / "fonttune" / "steps" / "even_spacing.py"
sys.path.insert(0, str(STEP.parent))
import even_spacing  # noqa: E402

OPTS = ["--depth", "0.22", "--strength", "1", "--max", "200", "--min", "1"]


def rect(x0, y0, x1, y1):
    return [(x0, y0), (x0, y1), (x1, y1), (x1, y0)]


def box(sb, top=500):
    return [rect(sb, 0, 600 - sb, top)]


LOWER = {c: box(m) for c, m in zip("abcde", (40, 160, 20, 120, 60))}


def make(glyphs, cmap=None, kern=None, fea=None):
    """glyphs: {name: [contour]}, all 600 wide; cmap defaults to the 1-char names."""
    pens = {".notdef": TTGlyphPen(None).glyph()}
    for n, contours in glyphs.items():
        p = TTGlyphPen(None)
        for c in contours:
            p.moveTo(c[0])
            for pt in c[1:]:
                p.lineTo(pt)
            p.closePath()
        pens[n] = p.glyph()
    order = [".notdef", *glyphs]
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap(cmap or {ord(n): n for n in glyphs if len(n) == 1})
    fb.setupGlyf(pens)
    fb.setupHorizontalMetrics({n: (600, getattr(fb.font["glyf"][n], "xMin", 0)) for n in order})
    fb.setupHorizontalHeader(ascent=900, descent=-200)
    fb.setupNameTable({"familyName": "T", "styleName": "Regular"})
    fb.setupOS2(sxHeight=500, sCapHeight=700)
    fb.setupPost()
    if kern is not None:
        sub = KernTable_format_0()
        sub.coverage, sub.kernTable, sub.apple, sub.format, sub.tupleIndex = 1, dict(kern), False, 0, None
        t = fb.font["kern"] = newTable("kern")
        t.version, t.kernTables = 0, [sub]
    if fea:
        addOpenTypeFeaturesFromString(fb.font, fea)
    return fb


def run(tmp_path, fb, *opts):
    src = tmp_path / "in" / "T.ttf"
    src.parent.mkdir(exist_ok=True)
    fb.font.save(src)
    out = tmp_path / "out"
    r = subprocess.run([sys.executable, "-I", str(STEP), *OPTS, *opts, "-o", str(out), str(src)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r, src, out / "T.ttf"


def shaped(path, text, location=None, **features):
    """Total width of `text` as HarfBuzz shapes it."""
    font = hb.Font(hb.Face(hb.Blob.from_file_path(str(path))))
    if location:
        font.set_variations(location)
    b = hb.Buffer()
    b.add_str(text)
    b.guess_segment_properties()
    hb.shape(font, b, features)
    return sum(p.x_advance for p in b.glyph_positions)


def kern_of(path, text, location=None):
    return shaped(path, text, location) - shaped(path, text, location, kern=False)


def distance(path, text, location=None):
    """Smallest horizontal outline distance of a shaped pair (negative: overlap)."""
    f = TTFont(path)
    cmap = f.getBestCmap()
    gs = f.getGlyphSet(location=location)
    a, b = (cmap[ord(c)] for c in text)
    adv = shaped(path, text, location) - gs[b].width

    def spans(name):
        pen = even_spacing.Flat(gs)
        gs[name].draw(pen)
        out = {}
        for y in range(1, 900, 2):
            xs = [x0 + (y - y0) * (x1 - x0) / (y1 - y0) for (x0, y0), (x1, y1) in pen.segs
                  if (y0 <= y < y1) or (y1 <= y < y0)]
            if xs:
                out[y] = (min(xs), max(xs))
        return out
    l, r = spans(a), spans(b)
    return min((adv + r[y][0] - l[y][1] for y in l.keys() & r.keys()), default=float("inf"))


# --- the legacy 'kern' table -------------------------------------------------

def test_legacy_kern_stays_in_harfbuzz_and_counts_as_kerned(tmp_path):
    fb = make(LOWER, kern={("a", "b"): -80, ("c", "d"): 35})
    r, src, out = run(tmp_path, fb)
    assert "class-pair corrections" in r.stdout
    assert shaped(out, "ab") == shaped(src, "ab") == 1120
    assert shaped(out, "cd") == shaped(src, "cd") == 1235
    assert shaped(out, "bd") != shaped(src, "bd")


@pytest.mark.parametrize("table", ["kerx", "format"])
def test_legacy_kerning_that_cannot_be_converted_skips_the_font(tmp_path, table):
    fb = make(LOWER, kern={("a", "b"): -80})
    if table == "kerx":
        from fontTools.ttLib.tables.DefaultTable import DefaultTable
        fb.font["kerx"] = DefaultTable("kerx")
        fb.font["kerx"].data = b"\0\2\0\0\0\0\0\0"
    else:
        sub = KernTable_format_unkown(2)
        sub.data = b"\0\0\0\x08\2\1\0\0"
        fb.font["kern"].kernTables = [sub]
    r, _, out = run(tmp_path, fb)
    assert "skipped" in r.stdout and "corrections" not in r.stdout
    assert not out.exists()


# --- no new overlaps ---------------------------------------------------------

CAPS = {"H": box(200, 700), "I": box(220, 700), "O": box(180, 700),
        "T": [rect(10, 710, 590, 800), rect(260, 0, 340, 700)]}


def test_a_crossbar_above_the_zone_is_not_pushed_into_its_neighbour(tmp_path):
    r, src, out = run(tmp_path, make(CAPS))
    assert kern_of(out, "TH") < 0 or kern_of(out, "HH") < 0      # still kerns
    for a in CAPS:
        for b in CAPS:
            assert distance(out, a + b) >= min(distance(src, a + b), 10), a + b


def test_an_accented_member_is_limited_by_its_own_outline(tmp_path):
    # d is a loose letter, so the pair dd is tightened by far more than the wide
    # bar of its accented member has room for
    glyphs = {**LOWER, "dcaron": LOWER["d"] + [rect(10, 560, 580, 640)]}
    cmap = {**{ord(c): c for c in "abcde"}, 0x10F: "dcaron"}
    _, src, out = run(tmp_path, make(glyphs, cmap))
    assert distance(out, "ďď") >= min(distance(src, "ďď"), 10)
    assert kern_of(out, "dd") < -20               # tightening still happens


# --- the designer's kerning of accented letters ------------------------------

def test_kerning_of_an_accented_member_is_left_alone(tmp_path):
    glyphs = {**LOWER, "aacute": LOWER["a"] + [rect(200, 560, 400, 640)]}
    cmap = {**{ord(c): c for c in "abcde"}, 0xE1: "aacute"}
    fb = make(glyphs, cmap, fea="feature kern { pos b aacute 30; } kern;")
    _, _, out = run(tmp_path, fb)
    assert kern_of(out, "bá") == 30
    assert kern_of(out, "ba") != 0


def test_existing_kerning_is_read_first_match_within_a_lookup():
    fb = make(LOWER, fea="""@L = [a c]; @R = [b d];
        feature kern { pos a b 0; pos @L @R -50; } kern;""")
    kern = even_spacing.pairpos_reader(fb.font["GPOS"].table, [0])
    assert kern("a", "b")[0] == 0
    assert kern("c", "d")[0] == -50


# --- every script asked for ---------------------------------------------------

def greek_latin():
    glyphs = dict(LOWER)
    for n, m in zip(("alpha", "beta", "gamma", "delta", "epsilon"), (40, 160, 20, 120, 60)):
        glyphs[n] = box(m)
    cmap = {**{ord(c): c for c in "abcde"},
            **{0x3B1 + i: n for i, n in enumerate(("alpha", "beta", "gamma", "delta", "epsilon"))}}
    return glyphs, cmap


OWN_GREEK = "feature cpsp { script grek; pos alpha <0 0 0 0>; } cpsp;"


@pytest.mark.parametrize("fea", [
    "languagesystem DFLT dflt; languagesystem latn dflt; languagesystem grek dflt;\n"
    "feature kern { script latn; pos a b -10; } kern;\n" + OWN_GREEK,
    "languagesystem latn dflt; languagesystem grek dflt;\n"
    "feature kern { script latn; pos a b -10; } kern;\n" + OWN_GREEK,
    "languagesystem latn dflt; languagesystem grek dflt;\n"
    "feature kern { script latn; pos a b -10; } kern;\n"
    "feature cpsp { script grek; language ELL; pos alpha <0 0 0 0>; } cpsp;\n" + OWN_GREEK,
])
def test_corrections_reach_every_script(tmp_path, fea):
    glyphs, cmap = greek_latin()
    _, _, out = run(tmp_path, make(glyphs, cmap, fea=fea))
    assert kern_of(out, "bd") != 0
    assert kern_of(out, "βδ") != 0
    assert kern_of(out, "ab") == -10


# --- members beyond Latin Extended-B -----------------------------------------

def test_latin_extended_additional_follows_its_base_letter():
    cmap = {cp: str(cp) for cp in (ord("o"), 0x1ECD, 0x1D00, 0x1E9C)}
    groups = even_spacing.base_letters(cmap, "latin")["lower"]
    assert groups == {ord("o"): [ord("o"), 0x1ECD]}


# --- variable fonts ----------------------------------------------------------

VAR = {"H": box(200, 700), "I": box(40, 700), "O": box(60, 700)}


def variable():
    fb = make(VAR)
    fb.setupFvar([("wght", 400, 400, 900, "Weight")], [])
    # the bold master: both sides of H move 170 units out
    d = [(-170 if x < 300 else 170, 0) for c in VAR["H"] for x, _ in c]
    fb.setupGvar({"H": [TupleVariation({"wght": (0, 1, 1)}, d + [(0, 0)] * 4)]})
    return fb


def test_no_master_of_a_variable_font_starts_to_overlap(tmp_path):
    r, src, out = run(tmp_path, variable())
    assert "corrections" in r.stdout
    assert kern_of(out, "HH", {"wght": 400}) < 0
    for loc in ({"wght": 400}, {"wght": 650}, {"wght": 900}):
        for a in VAR:
            for b in VAR:
                assert distance(out, a + b, loc) >= min(distance(src, a + b, loc), 10), (a + b, loc)


def test_masters_of_a_cff2_variable_font(tmp_path):
    from fontTools.pens.t2CharStringPen import T2CharStringPen
    fb = FontBuilder(1000, isTTF=False)
    fb.setupGlyphOrder([".notdef"])
    fb.setupCharacterMap({})
    fb.setupNameTable({"familyName": "T", "styleName": "Regular"})
    fb.setupFvar([("wght", 400, 400, 900, "Weight")], [])
    pen = T2CharStringPen(None, None, CFF2=True)
    fb.setupCFF2({".notdef": pen.getCharString()}, regions=[{"wght": (0, 1, 1)}])
    fb.setupHorizontalMetrics({".notdef": (600, 0)})
    fb.setupHorizontalHeader()
    fb.setupOS2()
    fb.setupPost()
    fb.font.save(tmp_path / "v.otf")
    assert even_spacing.masters(TTFont(tmp_path / "v.otf"), ".notdef") == [
        {"wght": 0.0}, {"wght": 1}]


def test_a_script_without_a_default_language_system_keeps_the_legacy_kern(tmp_path):
    fea = ("languagesystem DFLT dflt; languagesystem latn dflt; languagesystem latn TRK;\n"
           "feature kern { pos c c -5; } kern;")
    fb = make(LOWER, kern={("a", "b"): -80}, fea=fea)
    scripts = {r.ScriptTag: r.Script for r in fb.font["GPOS"].table.ScriptList.ScriptRecord}
    scripts["latn"].DefaultLangSys = None          # latn text outside TRK reads 'kern'
    r, src, out = run(tmp_path, fb)
    assert shaped(out, "ab") == shaped(src, "ab") == 1120


# --- many axes ---------------------------------------------------------------

AXES = [f"AX{i:02d}" for i in range(13)]


def many_axes():
    """13 axes, as in Roboto Flex. Every glyph has a master per axis that changes
    nothing; H also grows sideways at one master between two axes, and Hacute is
    a composite that only varies through its component."""
    fb = make(VAR)
    order = fb.font.getGlyphOrder()
    pen = TTGlyphPen(dict.fromkeys(order))
    pen.addComponent("H", (1, 0, 0, 1, 0, 0))
    fb.setupGlyphOrder([*order, "Hacute"])
    fb.font["glyf"]["Hacute"] = pen.glyph()
    fb.font["hmtx"]["Hacute"] = fb.font["hmtx"]["H"]
    fb.setupCharacterMap({**{ord(c): c for c in VAR}, 0x124: "Hacute"})
    fb.setupFvar([(t, 0, 0, 1, t) for t in AXES], [])
    still = [TupleVariation({t: (0, 1, 1)}, [(0, 0)] * 8) for t in AXES]
    d = [(-170 if x < 300 else 170, 0) for c in VAR["H"] for x, _ in c]
    both = TupleVariation({"AX03": (0, 1, 1), "AX07": (0, 1, 1)}, d + [(0, 0)] * 4)
    fb.setupGvar({n: still + ([both] if n == "H" else []) for n in VAR})
    return fb


def test_many_axes_are_measured_at_a_bounded_number_of_locations(tmp_path, monkeypatch):
    many_axes().font.save(tmp_path / "m.ttf")
    f = TTFont(tmp_path / "m.ttf")
    asked, real = [], f.getGlyphSet
    monkeypatch.setattr(f, "getGlyphSet", lambda *a, **k: asked.append(k) or real(*a, **k))
    outlines = even_spacing.Outlines(f)
    for a in ("H", "I", "O", "Hacute"):
        for b in ("H", "I", "O", "Hacute"):
            outlines.limit(a, b, -200)
    assert len(asked) <= 20                     # 13 axis masters, the shared one, default


def test_many_axes_keep_every_master_clear(tmp_path):
    r, src, out = run(tmp_path, many_axes())
    assert "corrections" in r.stdout
    for loc in ({}, {"AX03": 1, "AX07": 1}):
        for a in "HIOĤ":
            for b in "HIOĤ":
                assert distance(out, a + b, loc) >= min(distance(src, a + b, loc), 10), (a + b, loc)


def test_an_advance_that_varies_only_in_hvar_is_measured(tmp_path):
    from fontTools.ttLib.tables import otTables as ot
    from fontTools.varLib import builder
    fb = make(VAR)
    fb.setupFvar([("wght", 400, 400, 900, "Weight")], [])
    fb.setupGvar({})
    store = builder.buildVarStore(
        builder.buildVarRegionList([{"wght": (0, 1, 1)}], ["wght"]),
        [builder.buildVarData([0], [[0], [-100], [0], [0]], optimize=False)])
    fb.font["HVAR"] = newTable("HVAR")
    fb.font["HVAR"].table = t = ot.HVAR()
    t.Version, t.VarStore = 0x00010000, store
    t.AdvWidthMap = t.LsbMap = t.RsbMap = None
    fb.font.save(tmp_path / "h.ttf")
    f = TTFont(tmp_path / "h.ttf")
    assert {"wght": 1} in even_spacing.masters(f, "H")


# --- right-to-left pairs in the legacy 'kern' table ----------------------------

HEBREW = {"alef": box(40), "bet": box(160)}
HCMAP = {**{ord(c): c for c in "abcde"}, 0x5D0: "alef", 0x5D1: "bet"}
RTL_KERN = {("a", "b"): -80, ("alef", "bet"): -70, ("bet", "alef"): -70}


@pytest.mark.parametrize("fea", [
    None,                                                   # no GPOS at all
    "languagesystem DFLT dflt; languagesystem latn dflt; languagesystem hebr dflt;\n"
    "feature kern { script latn; pos c c -5; } kern;",
    "languagesystem DFLT dflt; languagesystem latn dflt;\n"  # no hebr record
    "feature kern { script latn; pos c c -5; } kern;",
    "languagesystem latn dflt; languagesystem hebr dflt;\n"
    "feature cpsp { script hebr; pos alef <0 0 0 0>; } cpsp;",
])
def test_right_to_left_kern_pairs_stay_in_effect(tmp_path, fea):
    fb = make({**LOWER, **HEBREW}, HCMAP, kern=RTL_KERN, fea=fea)
    r, src, out = run(tmp_path, fb)
    assert "class-pair corrections" in r.stdout
    assert kern_of(out, "bd") != 0
    for text in ("אב", "בא"):
        assert shaped(out, text) == shaped(src, text), text
    if shaped(src, "ab") != shaped(src, "ab", kern=False):      # latn reads 'kern'
        assert shaped(out, "ab") == shaped(src, "ab") == 1120   # copied into GPOS
    assert shaped(src, "אב") != shaped(src, "אב", kern=False)       # the pair counts
