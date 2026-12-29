"""hint step and what goes with it: ttfautohint, gasp check, darken, hintconf, xheight."""
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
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


# ── darken: CFF stem darkening costs whole pixels of x-height ──
ADWAITA = "/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf"
C059 = "/usr/share/fonts/gsfonts/C059-Roman.otf"


@pytest.fixture
def darken_fonts():
    pytest.importorskip("freetype")
    if not (Path(ADWAITA).is_file() and Path(C059).is_file()):
        pytest.skip("needs Adwaita Sans and C059")
    return ADWAITA, C059


def height_changes(font, curve, sizes):
    """{char: [ppem]} where the top of x / H moves when the curve also reaches CFF."""
    from fonttune import darken
    out = {"x": [], "H": []}
    with darken.renderer(None) as off, darken.renderer(curve) as on:
        for c in out:
            out[c] = [p for p in sizes
                      if round(on.extent(font, p, c)[0] - off.extent(font, p, c)[0])]
    return out


def test_truetype_curve_leaves_cff_fonts_as_they_are(darken_fonts):
    ttf, cff = darken_fonts
    r = run("darken", "--ppem", "16", ttf, cff)
    assert r.returncode == 0, r.stderr
    line = r.stdout.strip().splitlines()[-1]
    assert "cff:no-stem-darkening=1" in line and "cff:darkening-parameters" not in line
    assert "autofitter:darkening-parameters=" in line
    assert "C059-Roman.otf: CFF, left undarkened" in r.stdout and "--cff" in r.stdout
    r = run("darken", "--ppem", "16", "--quiet", ttf)
    assert "cff:no-stem-darkening=1" in r.stdout


def test_cff_on_request_reports_every_size_that_changes(darken_fonts):
    ttf, cff = darken_fonts
    from fonttune import darken
    r = run("darken", "--ppem", "16", "--cff", ttf, cff)
    assert r.returncode == 0, r.stderr
    line = r.stdout.strip().splitlines()[-1]
    assert "cff:no-stem-darkening=0 cff:darkening-parameters=" in line
    curve = [int(v) for v in line.split("cff:darkening-parameters=")[1].split()[0].split(",")]
    changed = height_changes(cff, curve, range(9, 49))
    assert changed["x"], "C059 is expected to lose x-height"
    report = r.stdout.split("C059-Roman.otf: CFF heights", 1)[1]
    assert f"x-height {darken.ranges(changed['x'], range(9, 49))}" in " ".join(report.split())


def test_cff_fit_darkens_cff_and_says_which_heights_move(darken_fonts):
    _, cff = darken_fonts
    r = run("darken", "--ppem", "16", cff)
    assert r.returncode == 0, r.stderr
    assert "cff:no-stem-darkening=0" in r.stdout.strip().splitlines()[-1]
    assert "C059-Roman.otf: CFF heights" in r.stdout and "bake_darkening" in r.stdout
    r = run("darken", "--ppem", "16", "--quiet", cff)
    assert r.stdout.startswith("truetype:") and len(r.stdout.splitlines()) == 1
    assert "x-height" in r.stderr


def test_ranges_names_runs_of_sizes():
    pytest.importorskip("freetype")
    from fonttune.darken import ranges
    sizes = [9, 10, 11, 12, 13, 13.33, 14, 15]
    assert ranges([9, 10, 11, 13.33, 14], sizes) == "9-11, 13.33-14"
    assert ranges([15], sizes) == "15"


# ── hintconf: Chromium-family programs stay out of the hintmedium rule ──
def not_eq(xml):
    root = ET.fromstring(xml.encode())     # the whole file, comment included
    return [t.findtext("string") for t in root.iter("test") if t.get("compare") == "not_eq"]


@pytest.mark.parametrize("prg", [
    "chrome", "chromium", "brave", "electron", "code", "msedge", "thorium", "vivaldi-bin", "opera",
    "Discord", "obsidian", "spotify", "bitwarden-app", "figma-linux", "insomnia", "desktop-plus",
    "beekeeper-studio-bin", "AnyCode",
])
def test_chromium_family_programs_are_excluded(prg):
    from fonttune import hintconf
    assert prg in not_eq(hintconf.render(["A Family"]))


@needs_ttfautohint
def test_exclude_option_adds_programs(tmp_path):
    font = build_ttf(tmp_path / "Text.ttf", "oOHx")
    subprocess.run([sys.executable, "-I", str(HINT), "balanced", str(font)], check=True)
    r = run("hintconf", "--exclude", "my-app", "--exclude", "a<b&c", str(font))
    assert r.returncode == 0, r.stderr
    assert {"my-app", "a<b&c", "chrome"} <= set(not_eq(r.stdout))
    r = run("hintconf", "--style", "none", "--exclude", "my-app", str(font))
    assert not_eq(r.stdout) == ["my-app"]
    r = run("hintconf", "--exclude", " ", str(font))
    assert r.returncode != 0 and "--exclude" in r.stderr


@needs_ttfautohint
def test_fontconfig_applies_the_rule_only_to_programs_not_listed(tmp_path):
    fc = shutil.which("fc-match")
    if not fc:
        pytest.skip("needs fc-match")
    d = tmp_path / "fonts"
    d.mkdir()
    font = build_ttf(d / "Text.ttf", "oOHx", "Hint Rule Test")
    subprocess.run([sys.executable, "-I", str(HINT), "balanced", str(font)], check=True)
    assert run("hintconf", "--exclude", "my-app", "-o", str(tmp_path / "80.conf"), str(font)).returncode == 0
    conf = tmp_path / "fonts.conf"
    conf.write_text(f'<?xml version="1.0"?><fontconfig><dir>{d}</dir><cachedir>{tmp_path}/cache</cachedir>'
                    f'<include>{tmp_path}/80.conf</include></fontconfig>')

    def style(prg):
        exe = tmp_path / prg
        shutil.copy2(fc, exe)
        return subprocess.run([str(exe), "-f", "%{hintstyle}", "Hint Rule Test"], capture_output=True,
                              text=True, env={"FONTCONFIG_FILE": str(conf), "HOME": str(tmp_path)}).stdout
    assert style("some-gtk-app") == "2"
    for prg in ("msedge", "vivaldi-bin", "Discord", "my-app"):
        assert style(prg) != "2", prg


# ── x-height snapping exceptions: dots at full hinting ──
def merged_dots(font, ppem):
    from fonttune.darken import DOTTED, gaps
    from fonttune.ftrender import Renderer

    class Full(Renderer):
        def glyphs(self, font, ppem, text):
            return super().glyphs(font, ppem, text, "full")
    with Full() as r:
        return set(DOTTED) - gaps(r, str(font), ppem)


@needs_ttfautohint
def test_default_snapping_exceptions_keep_more_dots_apart(tmp_path):
    pytest.importorskip("freetype")
    src = Path("/usr/share/fonts/liberation/LiberationSans-Bold.ttf")
    if not src.is_file():
        pytest.skip("needs Liberation Sans Bold")

    def hinted(name, *args):
        out = tmp_path / name
        shutil.copy(src, out)
        subprocess.run([sys.executable, "-I", str(HINT), "balanced", str(out), *args], check=True)
        return out
    default, old, none = hinted("d.ttf"), hinted("o.ttf", "--xsnap", "10-13"), hinted("n.ttf", "--xsnap", "")
    # 10 and 12 px are excepted (x-height as designed, and no more merged dots than without),
    # 11 and 13 px are not (excepting them merges more)
    assert len(merged_dots(default, 11)) < len(merged_dots(old, 11))
    for ppem, same_as in ((10, old), (11, none), (12, old), (13, none)):
        assert merged_dots(default, ppem) == merged_dots(same_as, ppem), ppem


# ── CFF fonts: FreeType's own CFF hinter, at full too ──
def test_xheight_measures_cff_fonts_at_full(darken_fonts):
    _, cff = darken_fonts
    r = run("xheight", "--mode", "full", "--pt", "11,12", cff)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "no bytecode" not in r.stdout and "clean sizes" in r.stdout


def test_xheight_skips_truetype_without_bytecode_at_full(tmp_path):
    pytest.importorskip("freetype")
    font = build_ttf(tmp_path / "Plain.ttf", "oOHx")
    r = run("xheight", "--mode", "full", "--pt", "11", str(font))
    assert r.returncode == 1 and "no bytecode" in r.stdout


def test_hintconf_does_not_call_cff_fonts_autohinted(darken_fonts, tmp_path):
    _, cff = darken_fonts
    r = run("hintconf", cff, str(build_ttf(tmp_path / "Plain.ttf", "oOHx")))
    assert r.returncode == 0, r.stderr
    lines = {ln.split(": ")[2]: ln for ln in r.stderr.splitlines() if ln.count(": ") >= 3}
    assert "CFF hinter" in lines["C059-Roman.otf"] and "autohinter" not in lines["C059-Roman.otf"]
    assert "no bytecode, left to the autohinter" in lines["Plain.ttf"]


# ── options ttfautohint rejects are refused before any step runs ──
@needs_ttfautohint
@pytest.mark.parametrize("args, said", [
    (["--hint-limit", "30"], "hinting limit"),
    (["--hint-xheight", "3"], "x height increase limit"),
    (["--hint-min", "1"], "at least 2"),
    (["--hint-max", "4"], "min 8 > max 4"),
    (["--hint-xsnap", "3-4"], "-X"),
    (["--hint-xsnap", "12,10"], "-X"),
])
@pytest.mark.parametrize("command", ["run", "configure"])
def test_bad_hint_options_stop_before_anything_is_written(tmp_path, command, args, said):
    font = build_ttf(tmp_path / "Text.ttf", "oOHx")
    out = tmp_path / "out"
    where = ["-o", str(out)] if command == "run" else ["--save-to", str(out)]
    r = run(command, "--hint", "balanced", "--trak", "strip", *args, "--no-ask", "--no-config",
            *where, str(font))
    assert r.returncode != 0 and said in r.stderr, r.stderr
    assert "Traceback" not in r.stderr and "step failed" not in r.stderr
    assert not out.exists()


@needs_ttfautohint
@pytest.mark.parametrize("args", [
    ["--hint-limit", "0"], ["--hint-xheight", "0"], ["--hint-limit", "30", "--hint-max", "30"],
    ["--hint-xsnap=-9,13-17"], ["--hint-xsnap=-9, 13"], ["--hint-xsnap", "none"],
    ["--hint-xsnap=-"],
])
def test_good_hint_options_run(tmp_path, args):
    font = build_ttf(tmp_path / "Text.ttf", "oOHx")
    r = run("run", "--hint", "balanced", *args, "--no-ask", "--no-config", "-o", str(tmp_path / "out"),
            str(font))
    assert r.returncode == 0, r.stderr
    assert "fpgm" in TTFont(tmp_path / "out" / "Text.ttf")


def test_hint_values_do_not_matter_without_the_hint_step(tmp_path):
    font = build_ttf(tmp_path / "Text.ttf", "oOHx")
    for extra in ([], ["--hint", "balanced", "--only", "weights"]):
        r = run("run", "--hint-limit", "30", *extra, "--no-ask", "--no-config", "--dry-run",
                "-o", str(tmp_path / "out"), str(font))
        assert r.returncode == 0, r.stderr
