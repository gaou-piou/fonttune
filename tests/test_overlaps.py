"""overlaps step: merge flagged contours of static TrueType fonts, clear the flags."""
import subprocess
import sys
from pathlib import Path

import pytest
from fontTools.ttLib import TTFont, newTable

ROOT = Path(__file__).resolve().parent.parent
STEP = ROOT / "fonttune" / "steps" / "remove_overlaps.py"
sys.path.insert(0, str(ROOT))
pytest.importorskip("pathops")


def step(*args):
    return subprocess.run([sys.executable, "-I", str(STEP), *map(str, args)],
                          capture_output=True, text=True)


def two_rects(flag=True, program=False):
    """A font whose 'A' is two overlapping squares (flagged), 'B' one square, 'C' a
    composite of A, 'D' two disjoint squares."""
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    def rect(pen, x0, y0, x1, y1):
        pen.moveTo((x0, y0)); pen.lineTo((x0, y1)); pen.lineTo((x1, y1)); pen.lineTo((x1, y0)); pen.closePath()

    glyphs = {}
    p = TTGlyphPen(None); glyphs[".notdef"] = p.glyph()
    p = TTGlyphPen(None); rect(p, 0, 0, 600, 600); rect(p, 300, 300, 900, 900); glyphs["A"] = p.glyph()
    p = TTGlyphPen(None); rect(p, 0, 0, 500, 500); glyphs["B"] = p.glyph()
    p = TTGlyphPen({"A": None}); p.addComponent("A", (1, 0, 0, 1, 0, 0)); glyphs["C"] = p.glyph()
    p = TTGlyphPen(None); rect(p, 0, 0, 300, 300); rect(p, 400, 0, 700, 300); glyphs["D"] = p.glyph()
    p = TTGlyphPen(None); rect(p, 0, 0, 600, 600); rect(p, 300, 300, 900, 900); glyphs["E"] = p.glyph()
    p = TTGlyphPen({"E": None}); p.addComponent("E", (1, 0, 0, 1, 0, 0)); glyphs["F"] = p.glyph()
    fb = FontBuilder(1000, isTTF=True)
    order = [".notdef", "A", "B", "C", "D", "E", "F"]
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap({65: "A", 66: "B", 67: "C", 68: "D", 69: "E", 70: "F"})
    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics({n: (1000, 0) for n in order})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "T", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    glyf = fb.font["glyf"]
    if flag:
        for n in ("A", "B", "D"):
            glyf[n].flags[0] |= 0x40
        glyf["F"].components[0].flags |= 0x400       # flagged composite, unflagged base E
    if program:
        from fontTools.ttLib.tables import ttProgram
        fb.font["fpgm"] = newTable("fpgm")
        fb.font["fpgm"].program = ttProgram.Program()
        fb.font["fpgm"].program.fromBytecode(b"")
    return fb.font


def flags_left(path):
    from fonttune.steps.remove_overlaps import flagged_glyphs
    return flagged_glyphs(TTFont(path))


def test_merges_flagged_glyphs_and_clears_every_flag(tmp_path):
    f = tmp_path / "t.ttf"
    two_rects().save(f)
    r = step(f)
    assert r.returncode == 0 and "merged and unflagged" in r.stdout, r.stdout + r.stderr
    t = TTFont(f)
    assert t["glyf"]["A"].numberOfContours == 1            # two squares -> one outline
    assert t["glyf"]["D"].numberOfContours == 2            # disjoint: kept as drawn
    assert t["glyf"]["B"].numberOfContours == 1
    assert t["glyf"]["E"].numberOfContours == 1            # F's base: merged with its composite
    assert t["hmtx"]["A"][0] == 1000 and t["hmtx"]["A"][1] == t["glyf"]["A"].xMin
    assert flags_left(f) == set()                           # B, C and D too, not just A


def test_unflagged_font_is_not_rewritten(tmp_path):
    f = tmp_path / "t.ttf"
    two_rects(flag=False).save(f)
    before = f.read_bytes()
    r = step(f)
    assert "no glyph flagged" in r.stdout and f.read_bytes() == before


def test_hinted_font_skipped_unless_hint_follows(tmp_path):
    f = tmp_path / "t.ttf"
    two_rects(program=True).save(f)
    before = f.read_bytes()
    assert "bytecode" in step(f).stdout and f.read_bytes() == before
    assert "merged" in step("--hint-follows", f).stdout and flags_left(f) == set()


def test_variable_and_cff_fonts_left_alone(tmp_path):
    from fontTools.ttLib import TTFont as T
    vf = Path("/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf")
    if vf.exists():
        c = tmp_path / "vf.ttf"
        c.write_bytes(vf.read_bytes())
        before = c.read_bytes()
        assert "variable font" in step(c).stdout and c.read_bytes() == before
    f = tmp_path / "t.ttf"
    t = two_rects()
    del t["glyf"], t["loca"]
    t.save(f)
    assert "no TrueType outlines" in step(f).stdout
    assert T(f)  # still readable


def test_real_font_flag_only_change_is_gone(tmp_path):
    """Adwaita Sans cut with the flags set: after the step nothing is flagged, the
    check passes and the ink is within 1% of the clean cut."""
    vf = Path("/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf")
    if not vf.exists():
        pytest.skip("needs Adwaita Sans")
    from fontTools.varLib.instancer import OverlapMode, instantiateVariableFont
    from fonttune.check import check
    from fonttune.ftrender import Renderer
    flagged, clean = tmp_path / "flagged.ttf", tmp_path / "clean.ttf"
    instantiateVariableFont(TTFont(vf), {"wght": 400, "opsz": 14},
                            overlap=OverlapMode.KEEP_AND_SET_FLAGS).save(flagged)
    instantiateVariableFont(TTFont(vf), {"wght": 400, "opsz": 14},
                            overlap=OverlapMode.REMOVE).save(clean)
    assert [c for c, _ in check(str(flagged))] == ["overlap"]
    r = step(flagged)
    assert r.returncode == 0 and "merged" in r.stdout, r.stdout + r.stderr
    assert check(str(flagged)) == []
    with Renderer() as rr:
        a, b = rr.ink(str(flagged), 16, mode="none"), rr.ink(str(clean), 16, mode="none")
    assert abs(a / b - 1) < 0.01


def test_pipeline_runs_the_step_and_configure_offers_it(tmp_path):
    f = tmp_path / "in" / "t.ttf"
    f.parent.mkdir()
    two_rects().save(f)
    from tests.test_cli import run
    out = tmp_path / "out"
    r = run("run", "--profile", "clean", "-o", str(out), str(f))
    assert r.returncode == 0, r.stderr
    assert "overlaps" in r.stdout and flags_left(out / "t.ttf") == set()
    assert flags_left(f)                                    # input untouched


def test_unflagged_glyphs_outside_the_flagged_set_are_not_touched(tmp_path):
    """Only flagged glyphs and what they are built from are merged: E is unflagged and
    overlapping, and nothing flagged uses it, so it keeps its two squares."""
    f = tmp_path / "t.ttf"
    t = two_rects()
    glyf = t["glyf"]
    glyf["F"].components[0].flags &= ~0x400              # nothing flagged builds on E now
    t.save(f)
    step(f)
    t = TTFont(f)
    assert t["glyf"]["E"].numberOfContours == 2 and t["glyf"]["A"].numberOfContours == 1


def test_a_failing_glyph_leaves_the_whole_font_unsaved(tmp_path, monkeypatch):
    import fontTools.ttLib.removeOverlaps as ro
    from fonttune.steps import remove_overlaps as step_mod
    f = tmp_path / "t.ttf"
    two_rects().save(f)
    before = f.read_bytes()
    real = ro._simplify

    def boom(path, name, **kw):
        if name == "D" or name == "A":
            raise ro.RemoveOverlapsError(f"boom {name}")
        return real(path, name, **kw)
    monkeypatch.setattr(ro, "_simplify", boom)
    msg, changed = step_mod.process(str(f), False)
    assert not changed and "left as it is" in msg and f.read_bytes() == before


def test_hint_follows_keeps_programs_of_glyphs_it_does_not_change(tmp_path):
    from fontTools.ttLib.tables import ttProgram
    f = tmp_path / "t.ttf"
    t = two_rects(program=True)
    g = t["glyf"]["B"]                                    # flagged, a single square: unchanged
    g.program = ttProgram.Program()
    g.program.fromBytecode(bytes([0xB0, 0x00]))
    t.save(f)
    assert "merged" in step("--hint-follows", f).stdout
    assert len(TTFont(f)["glyf"]["B"].program.getBytecode()) == 2


def test_glyph_programs_without_fpgm_also_count_as_hinted(tmp_path):
    from fontTools.ttLib.tables import ttProgram
    f = tmp_path / "t.ttf"
    t = two_rects()
    g = t["glyf"]["B"]
    g.program = ttProgram.Program()
    g.program.fromBytecode(bytes([0xB0, 0x00]))
    t.save(f)
    before = f.read_bytes()
    assert "bytecode" in step(f).stdout and f.read_bytes() == before


def test_pipeline_passes_hint_follows_only_when_hint_is_planned(tmp_path):
    import shutil
    if not shutil.which("ttfautohint"):
        pytest.skip("needs ttfautohint")
    from tests.test_cli import run
    f = tmp_path / "in" / "t.ttf"
    f.parent.mkdir()
    two_rects(program=True).save(f)
    r = run("run", "--overlaps", "-o", str(tmp_path / "a"), str(f))
    assert r.returncode == 0 and "bytecode" in r.stdout
    assert flags_left(tmp_path / "a" / "t.ttf")           # left alone
    r = run("run", "--overlaps", "--hint", "balanced", "-o", str(tmp_path / "b"), str(f))
    assert r.returncode == 0, r.stderr
    assert "merged" in r.stdout and flags_left(tmp_path / "b" / "t.ttf") == set()


def test_overlaps_is_listed_in_the_summary_and_facts_survive_a_bad_glyf(tmp_path, monkeypatch):
    from fonttune import advice, check, cli
    assert "overlaps" in dict(advice.LABELS)
    f = tmp_path / "t.ttf"
    two_rects().save(f)
    assert cli.facts([f])["overlaps"] == 1

    def boom(font):
        raise RuntimeError("damaged glyf")
    monkeypatch.setattr(check, "overlap_glyphs", boom)
    assert cli.facts([f])["overlaps"] == 0
