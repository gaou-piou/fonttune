"""hint step and what goes with it: ttfautohint, gasp check, darken, hintconf, xheight."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

from test_cli import run

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
HINT = ROOT / "fonttune" / "steps" / "hint.py"
needs_ttfautohint = pytest.mark.skipif(not shutil.which("ttfautohint"), reason="needs ttfautohint")


def build_ttf(path, chars, family="Hint Test"):
    """A TrueType font with one square glyph per character."""
    names = [".notdef"] + [f"g{ord(c):04X}" for c in chars]
    glyphs = {}
    for n in names:
        p = TTGlyphPen(None)
        p.moveTo((100, 0)); p.lineTo((100, 700)); p.lineTo((500, 700)); p.lineTo((500, 0))
        p.closePath()
        glyphs[n] = p.glyph()
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(names)
    fb.setupCharacterMap({ord(c): n for c, n in zip(chars, names[1:])})
    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics({n: (600, 100) for n in names})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": family, "styleName": "Regular"})
    fb.setupOS2(sTypoAscender=800, sTypoDescender=-200, usWinAscent=800, usWinDescent=200)
    fb.setupPost()
    fb.save(path)
    return path


# ── fonts without a standard character (symbols, icons, scripts ttfautohint lacks) ──
@needs_ttfautohint
def test_symbol_font_is_hinted_and_does_not_stop_the_run(tmp_path):
    sym = build_ttf(tmp_path / "Icons.ttf", "\ue000\ue001", "Icons")
    text = build_ttf(tmp_path / "Text.ttf", "oOHx", "Text")
    out = tmp_path / "out"
    r = run("run", "--hint", "balanced", "--no-ask", "--no-config", "-o", str(out), str(sym), str(text))
    assert r.returncode == 0, r.stderr
    assert "--symbol" in r.stderr and "Icons.ttf" in r.stderr and "Traceback" not in r.stderr
    for name in ("Icons.ttf", "Text.ttf"):
        assert "fpgm" in TTFont(out / name), name


def test_other_ttfautohint_failures_still_fail_without_a_traceback(tmp_path):
    fake = tmp_path / "ttfautohint"
    fake.write_text("#!/bin/sh\necho 'boom: something else' >&2\nexit 1\n")
    fake.chmod(0o755)
    font = build_ttf(tmp_path / "Text.ttf", "oOHx")
    before = font.read_bytes()
    r = subprocess.run([sys.executable, "-I", str(HINT), "balanced", str(font)],
                       capture_output=True, text=True, env={"PATH": str(tmp_path)})
    assert r.returncode != 0 and "hint: " in r.stderr and "boom" in r.stderr
    assert "Traceback" not in r.stderr and font.read_bytes() == before
    assert list(tmp_path.glob("*.ttf")) == [font]


# ── check: gasp on fonts fonttune itself hinted (no version string) ──
@needs_ttfautohint
@pytest.mark.parametrize("args, warns", [
    (["balanced"], True), (["natural"], False), (["sharp"], False), (["light"], False),
    (["balanced", "--mode", "qss"], False), (["balanced", "--mode", "nqs"], True),
    (["natural", "--mode", "snq"], True), (["balanced", "--xheight", "0"], True),
])
def test_check_reports_gasp_on_a_font_hinted_by_the_hint_step(tmp_path, args, warns):
    from fonttune.check import check
    font = build_ttf(tmp_path / "Text.ttf", "oOHx")
    subprocess.run([sys.executable, "-I", str(HINT), args[0], str(font), *args[1:]], check=True)
    assert "gasp" not in [c for c, _ in check(str(font))]      # ttfautohint's own gasp
    subprocess.run([sys.executable, "-I", str(ROOT / "fonttune" / "steps" / "set_gasp.py"),
                    "gridfit", str(font)], check=True)
    assert "ttfautohint" not in (TTFont(font)["name"].getDebugName(5) or "")
    assert ("gasp" in [c for c, _ in check(str(font))]) is warns


@needs_ttfautohint
def test_stem_modes_are_read_from_the_bytecode(tmp_path):
    from fonttune.check import stem_modes
    src = build_ttf(tmp_path / "src.ttf", "oOHx")
    for mode in ("nnn", "qqq", "sss", "nqs", "qsn", "snq", "qsq"):
        out = tmp_path / f"{mode}.ttf"
        subprocess.run(["ttfautohint", "-n", "-a", mode, str(src), str(out)], check=True)
        assert stem_modes(TTFont(out)) == mode


def test_check_ignores_bytecode_of_other_hinters_for_gasp(tmp_path):
    from fontTools.ttLib import newTable
    from fontTools.ttLib.tables import ttProgram
    from fonttune.check import check
    f = TTFont(build_ttf(tmp_path / "a.ttf", "oOHx"))
    f["fpgm"] = newTable("fpgm")
    f["fpgm"].program = ttProgram.Program()
    f["fpgm"].program.fromBytecode(bytes.fromhex("b800002c4bb800095058b101018e"))
    f["gasp"] = newTable("gasp")
    f["gasp"].gaspRange = {0xFFFF: 3}
    f.save(tmp_path / "b.ttf")
    assert "gasp" not in [c for c, _ in check(str(tmp_path / "b.ttf"))]
