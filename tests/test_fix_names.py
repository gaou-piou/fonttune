"""fix_names: repair only mangled typographic names; keep real typographic families."""
import subprocess
import sys
from pathlib import Path

import pytest
from fontTools.feaLib.builder import addOpenTypeFeaturesFromString

from fontTools.ttLib import TTFont

ROOT = Path(__file__).resolve().parent.parent
STEP = ROOT / "fonttune" / "steps" / "fix_names.py"
sys.path.insert(0, str(ROOT))


def font(records):
    """records: {nameID: text}; written for Windows and Mac, as FontForge does."""
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef"])
    fb.setupCharacterMap({})
    fb.setupGlyf({".notdef": TTGlyphPen(None).glyph()})
    fb.setupHorizontalMetrics({".notdef": (500, 0)})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({})
    fb.setupOS2()
    fb.setupPost()
    for nid, text in records.items():
        fb.font["name"].setName(text, nid, 3, 1, 0x409)
        fb.font["name"].setName(text, nid, 1, 0, 0)
    return fb.font


def names(path):
    n = TTFont(path)["name"]
    return {i: n.getDebugName(i) for i in (1, 2, 16, 17)}


def run(path):
    return subprocess.run([sys.executable, "-I", str(STEP), str(path)], capture_output=True, text=True)


def test_real_typographic_family_is_kept(tmp_path):
    """Raveo 2.0 after font-patcher: 16/17 are right and differ from 1/2."""
    want = {1: "Raveo Nerd Font Propo Medium", 2: "Italic",
            16: "Raveo Nerd Font Propo", 17: "Medium Italic"}
    f = tmp_path / "t.ttf"
    font(want).save(f)
    before = f.read_bytes()
    r = run(f)
    assert r.returncode == 0 and "nothing to do" in r.stdout and f.read_bytes() == before
    assert names(f) == want


def test_mangled_records_are_still_repaired(tmp_path):
    """Apple case: 16 = 1 and 17 = 2 by design, FontForge wrote its own text over them."""
    f = tmp_path / "t.ttf"
    t = font({1: "SFPro Nerd Font Propo Text", 2: "Regular",
              16: "SFPro Nerd Font Propo Text", 17: "Regular"})
    n = t["name"]
    for r in n.names:
        if r.nameID in (16, 17) and r.platformID == 3:
            r.string = b"sage.fill\n"                       # reads as CJK in UTF-16
        elif r.nameID in (16, 17) and r.platformID == 1:
            r.string = "s\0s\0a\0g\0e\0".encode("latin-1")   # NULs
    t.save(f)
    r = run(f)
    assert "repaired 4 mangled" in r.stdout, r.stdout + r.stderr
    assert names(f) == {1: "SFPro Nerd Font Propo Text", 2: "Regular",
                        16: "SFPro Nerd Font Propo Text", 17: "Regular"}


def test_mangled_family_of_a_font_with_a_real_family_is_repaired_to_its_root(tmp_path):
    """Garbage in 16 on a font whose 1/2 are RIBBI: 16/17 become 1/2 (nothing better is known)."""
    f = tmp_path / "t.ttf"
    t = font({1: "Foo Medium", 2: "Regular", 16: "Foo", 17: "Medium"})
    for r in t["name"].names:
        if r.nameID == 16 and r.platformID == 3:
            r.string = b"sage.fill\n"
    t.save(f)
    run(f)
    assert names(f)[16] == "Foo Medium" and names(f)[17] == "Regular"


def test_garbage_is_caught_even_when_the_text_is_a_prefix(tmp_path):
    """"Foo Medium" + a NUL starts with the root text: only the garbage check sees it."""
    f = tmp_path / "t.ttf"
    t = font({1: "Foo Medium", 2: "Regular", 16: "Foo Medium", 17: "Regular"})
    for r in t["name"].names:
        if r.nameID == 16 and r.platformID == 1:
            r.string = b"Foo Medium\0"
    t.save(f)
    run(f)
    n = TTFont(f)["name"]
    assert n.getName(16, 1, 0, 0).toUnicode() == "Foo Medium"


def test_a_broken_style_record_is_repaired_next_to_an_intact_family(tmp_path):
    f = tmp_path / "t.ttf"
    t = font({1: "Foo Medium", 2: "Regular", 16: "Foo", 17: "Medium"})
    for r in t["name"].names:
        if r.nameID == 17 and r.platformID == 3:
            r.string = b"sage.fill\n"
    t.save(f)
    run(f)
    assert names(f)[16] == "Foo" and names(f)[17] == "Regular"      # 17 is fixed, 16 stays


def test_only_records_that_differ_are_counted(tmp_path):
    f = tmp_path / "t.ttf"
    t = font({1: "Foo Medium", 2: "Regular", 16: "Foo Medium", 17: "Regular"})
    for r in t["name"].names:
        if r.nameID == 16 and r.platformID == 3:
            r.string = b"sage.fill\n"
    t.save(f)
    assert "repaired 1 mangled" in run(f).stdout           # 17 already equals 2


def test_wws_names_follow_the_same_rule(tmp_path):
    f = tmp_path / "t.ttf"
    want = {1: "Foo Medium", 2: "Regular", 16: "Foo", 17: "Medium", 21: "Foo", 22: "Medium"}
    font(want).save(f)
    before = f.read_bytes()
    assert "nothing to do" in run(f).stdout and f.read_bytes() == before


def test_other_platform_spelling_next_to_sound_windows_records_is_left_alone(tmp_path):
    f = tmp_path / "t.ttf"
    t = font({1: "Foo NF Black", 2: "Regular", 16: "Foo NF", 17: "Black"})
    for r in t["name"].names:
        if r.nameID == 16 and r.platformID == 1:
            r.string = b"Foo Nerd Font"            # clean text, only spelled differently
    t.save(f)
    before = f.read_bytes()
    assert "nothing to do" in run(f).stdout and f.read_bytes() == before


def test_family_root_is_compared_ignoring_case(tmp_path):
    f = tmp_path / "t.ttf"
    font({1: "Foo Medium", 2: "Regular", 16: "FOO", 17: "Medium"}).save(f)
    before = f.read_bytes()
    assert "nothing to do" in run(f).stdout and f.read_bytes() == before


def cff_and_instances(path, cff):
    """'Old Serif' as a CFF font, or as a variable font with a named instance."""
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.t2CharStringPen import T2CharStringPen
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    fb = FontBuilder(1000, isTTF=not cff)
    fb.setupGlyphOrder([".notdef", "a"])
    fb.setupCharacterMap({0x61: "a"})
    if cff:
        fb.setupCFF("OldSerif-Bold", {"FamilyName": "Old Serif", "FullName": "Old Serif Bold"},
                    {n: T2CharStringPen(500, None).getCharString() for n in (".notdef", "a")}, {})
    else:
        fb.setupGlyf({n: TTGlyphPen(None).glyph() for n in (".notdef", "a")})
    fb.setupHorizontalMetrics({n: (500, 0) for n in (".notdef", "a")})
    fb.setupHorizontalHeader()
    fb.setupNameTable({"familyName": "Old Serif", "styleName": "Bold",
                       "psName": "OldSerif-Bold"})
    if not cff:
        fb.setupFvar([("wght", 100, 400, 900, "Weight")],
                     [{"location": {"wght": 700}, "stylename": "Bold",
                       "postscriptfontname": "OldSerif-BoldInstance"}])
        fb.setupGvar({})
    fb.setupOS2()
    fb.setupPost()
    addOpenTypeFeaturesFromString(fb.font, "feature ss01 { sub a by a; } ss01;")
    fb.save(str(path))
    return path


STEPS = Path(__file__).resolve().parent.parent / "fonttune" / "steps"


@pytest.mark.parametrize("step, args", [
    ("make_features", ["--features", "ss01", "--family", "Old Serif Alt"]),
    ("fix_names", ["--suffix", " Alt"]),
])
@pytest.mark.parametrize("cff", [True, False], ids=["cff", "variable"])
def test_a_rename_reaches_the_cff_table_and_instance_names(tmp_path, step, args, cff):
    path = cff_and_instances(tmp_path / ("t.otf" if cff else "t.ttf"), cff)
    r = subprocess.run([sys.executable, "-I", str(STEPS / f"{step}.py"), *args, str(path)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    font = TTFont(path)
    assert font["name"].getDebugName(6) == "OldSerifAlt-Bold"
    if cff:
        table = font["CFF "].cff
        assert list(table.fontNames) == ["OldSerifAlt-Bold"]
        assert table[0].FamilyName == "Old Serif Alt"
        assert table[0].FullName == "Old Serif Alt Bold"
    else:
        instance = font["fvar"].instances[0]
        assert font["name"].getDebugName(instance.postscriptNameID) == "OldSerifAlt-BoldInstance"
