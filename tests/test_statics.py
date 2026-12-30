"""statics: axis pins."""
import re
import subprocess
import sys
from pathlib import Path

import pytest

BIN = Path(__file__).resolve().parent.parent / "bin" / "fonttune"


def test_statics_opsz_auto_and_clamp(tmp_path, monkeypatch):
    """opsz=auto pins the interface size in points, like Pango does for a VF."""
    vf = Path("/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf")    # opsz 14-32
    if not vf.is_file():
        pytest.skip("needs Adwaita Sans (a variable font with an opsz axis)")
    from fontTools.ttLib import TTFont
    ax = {a.axisTag: a for a in TTFont(vf)["fvar"].axes}
    monkeypatch.setenv("PATH", str(tmp_path))          # no gsettings: font_pt() falls back to 12
    step = BIN.parent.parent / "fonttune" / "steps" / "statics.py"
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune.ftrender import Renderer
    for val, want in (("auto", 12), ("99", ax["opsz"].maxValue)):
        out = tmp_path / val
        r = subprocess.run([sys.executable, "-I", str(step), "-o", str(out), "--family", "T",
                            "--weights", "400", "--axis", f"opsz={val}", str(vf)],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        assert ("opsz auto: 12" in r.stdout) == (val == "auto")
        assert ("outside" in r.stdout) == (val == "99" or ax["opsz"].minValue > 12)
        with Renderer() as rr:
            [static] = out.glob("*.ttf")
            a = rr.ink(str(static), 16, mode="none")
            b = rr.ink(str(vf), 16, mode="none", axes={"opsz": max(want, ax["opsz"].minValue)})
            other = rr.ink(str(vf), 16, mode="none", axes={"opsz": ax["opsz"].minValue
                           if val == "99" else ax["opsz"].maxValue})
            assert abs(a / b - 1) < 0.02 < abs(a / other - 1)   # overlap removal ~0.4%, other ~8%


def test_font_pt_ignores_text_scaling(tmp_path, monkeypatch):
    """GTK scales text through the dpi, so Pango's opsz stays at the unscaled size."""
    gs = tmp_path / "gsettings"
    gs.write_text("#!/bin/sh\ncase \"$3\" in font-name) echo \"'Inter 11'\";; "
                  "text-scaling-factor) echo 1.25;; esac\n")
    gs.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune.system import auto_ppem, font_pt
    assert font_pt() == 11.0
    assert auto_ppem() == round(11 * 96 / 72 * 1.25, 4)


def test_statics_bad_axis_value(tmp_path):
    step = BIN.parent.parent / "fonttune" / "steps" / "statics.py"
    for v in ("big", "nan", "inf"):
        r = subprocess.run([sys.executable, "-I", str(step), "-o", str(tmp_path), "--family", "T",
                            "--axis", f"opsz={v}", "x.ttf"], capture_output=True, text=True)
        assert r.returncode != 0 and "not a number" in r.stderr and "Traceback" not in r.stderr


def test_statics_validates_pins_before_writing(tmp_path):
    """A pin that fails on the second font stops before the first is written."""
    vf = Path("/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf")     # no slnt axis
    if not vf.is_file():
        pytest.skip("needs Adwaita Sans")
    step = BIN.parent.parent / "fonttune" / "steps" / "statics.py"
    out = tmp_path / "out"
    r = subprocess.run([sys.executable, "-I", str(step), "-o", str(out), "--family", "T",
                        "--weights", "400", "--axis", "slnt=-10", str(vf)],
                       capture_output=True, text=True)
    assert r.returncode != 0 and "has no slnt axis" in r.stderr
    assert not out.exists()


def test_statics_opsz_auto_reads_unscaled_size(tmp_path, monkeypatch):
    """With a desktop at 18 pt and text-scaling 1.25, opsz=auto must cut opsz 18
    (inside Adwaita's 14-32), not the scaled 22.5."""
    vf = Path("/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf")
    if not vf.is_file():
        pytest.skip("needs Adwaita Sans")
    gs = tmp_path / "bin" / "gsettings"
    gs.parent.mkdir()
    gs.write_text("#!/bin/sh\ncase \"$3\" in font-name) echo \"'Adwaita Sans 18'\";; "
                  "text-scaling-factor) echo 1.25;; esac\n")
    gs.chmod(0o755)
    monkeypatch.setenv("PATH", str(gs.parent))
    step = BIN.parent.parent / "fonttune" / "steps" / "statics.py"
    out = tmp_path / "out"
    r = subprocess.run([sys.executable, "-I", str(step), "-o", str(out), "--family", "T",
                        "--weights", "400", "--axis", "opsz=auto", str(vf)],
                       capture_output=True, text=True)
    assert r.returncode == 0 and "opsz auto: 18" in r.stdout, r.stdout + r.stderr
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune.ftrender import Renderer
    [static] = out.glob("*.ttf")
    with Renderer() as rr:
        x = rr.extent(str(static), 30, "x", "none")[0]
        at = {o: rr.extent(str(vf), 30, "x", "none", {"opsz": o})[0] for o in (18, 22.5)}
    assert x == at[18] != at[22.5]


def test_statics_slnt_pin_that_clamps_to_upright(tmp_path):
    """A slnt pin outside the axis is clamped; one that ends up at 0 would cut an
    upright labelled italic, so it stops. Adwaita's opsz axis stands in for slnt
    (renamed, range -10..0)."""
    vf = Path("/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf")
    if not vf.is_file():
        pytest.skip("needs Adwaita Sans")
    from fontTools.ttLib import TTFont
    f = TTFont(vf)
    for a in f["fvar"].axes:
        if a.axisTag == "opsz":
            a.axisTag, a.minValue, a.defaultValue, a.maxValue = "slnt", -10, 0, 0
    for inst in f["fvar"].instances:
        inst.coordinates["slnt"] = 0
        del inst.coordinates["opsz"]
    if "STAT" in f:
        del f["STAT"]
    slanted = tmp_path / "slnt.ttf"
    f.save(slanted)
    step = BIN.parent.parent / "fonttune" / "steps" / "statics.py"
    for pin, ok in (("5", False), ("-20", True)):
        out = tmp_path / pin
        r = subprocess.run([sys.executable, "-I", str(step), "-o", str(out), "--family", "T",
                            "--weights", "400", "--axis", f"slnt={pin}", str(slanted)],
                           capture_output=True, text=True)
        assert (r.returncode == 0) == ok, r.stdout + r.stderr
        assert "Traceback" not in r.stderr
        if ok:
            [static] = out.glob("*.ttf")
            t = TTFont(static)
            assert t["post"].italicAngle == -10 and t["OS/2"].fsSelection & 1
        else:
            assert not out.exists()


STEP = BIN.parent.parent / "fonttune" / "steps" / "statics.py"


def variable(path, wght=(100, 400, 900), extra=(), feature_names=False, width=600):
    """A one-glyph-box variable font: '=' is a bar, 'l' a stem; the bar thickens with
    wght and, when an opsz axis is given in extra, with opsz."""
    from fontTools.fontBuilder import FontBuilder
    from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    from fontTools.ttLib.tables.TupleVariation import TupleVariation

    def box(w, h):
        pen = TTGlyphPen(None)
        pen.moveTo((0, 0)), pen.lineTo((0, h)), pen.lineTo((w, h)), pen.lineTo((w, 0))
        pen.closePath()
        return pen.glyph()

    order = [".notdef", "equal", "l"]
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap({0x3D: "equal", 0x6C: "l"})
    fb.setupGlyf({".notdef": box(100, 100), "equal": box(500, 62), "l": box(80, 700)})
    fb.setupHorizontalMetrics({n: (width, 0) for n in order})
    fb.setupHorizontalHeader()
    fb.setupNameTable({"familyName": "Var", "styleName": "Regular"})
    axes = [("wght", *wght, "Weight"), *extra]
    fb.setupFvar(axes, [])
    deltas = {}
    for tag, lo, default, hi, _ in axes:
        for end, peak in ((lo, -1.0), (hi, 1.0)):
            if end == default:
                continue
            # bar units per wght step: 0.1; opsz (and any other axis) adds half again at the top
            d = round((end - default) * 0.1) if tag == "wght" else (30 if peak > 0 else 0)
            deltas.setdefault("equal", []).append(TupleVariation(
                {tag: (min(peak, 0), peak, max(peak, 0))},
                [(0, 0), (0, d), (0, d), (0, 0), None, None, None, None]))
    fb.setupGvar(deltas)
    fb.setupOS2()
    fb.setupPost()
    if feature_names:
        addOpenTypeFeaturesFromString(fb.font, """
            feature ss01 { featureNames { name "Ampersand"; }; sub l by equal; } ss01;
            feature cv01 { cvParameters { FeatUILabelNameID { name "Ell"; }; };
                           sub l by equal; } cv01;""")
    fb.save(str(path))
    return path


def cut(tmp_path, vf, *args, out="out"):
    r = subprocess.run([sys.executable, "-I", str(STEP), "-o", str(tmp_path / out),
                        "--family", "T", *args, str(vf)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    return r, sorted((tmp_path / out).glob("*.ttf"))


def test_statics_keep_the_names_features_point_at(tmp_path):
    from fontTools.ttLib import TTFont
    vf = variable(tmp_path / "v.ttf", feature_names=True)
    _, [static] = cut(tmp_path, vf, "--weights", "400")
    font = TTFont(static)
    params = {fr.FeatureTag: fr.Feature.FeatureParams
              for fr in font["GSUB"].table.FeatureList.FeatureRecord}
    assert font["name"].getDebugName(params["ss01"].UINameID) == "Ampersand"
    assert font["name"].getDebugName(params["cv01"].FeatUILabelNameID) == "Ell"
    # the axis names, which nothing references any more, are gone
    assert "Weight" not in [n.toUnicode() for n in font["name"].names if n.nameID >= 256]
    assert not font["name"].getDebugName(25)


def bar_px(static, ppem=16):
    from fontTools.ttLib import TTFont
    g = TTFont(static)["glyf"]["equal"]
    return (g.yMax - g.yMin) * ppem / 1000


def test_regular_wght_auto_measures_the_pinned_design(tmp_path):
    """opsz at its top makes the bars 30 units thicker: the weight that fits there is not
    the one that fits at the default opsz."""
    vf = variable(tmp_path / "v.ttf", extra=[("opsz", 8, 12, 32, "Optical")])
    r, [static] = cut(tmp_path, vf, "--axis", "opsz=32", "--weights", "400",
                      "--regular-wght", "auto", "--fit-tolerance", "0.05")
    assert abs(bar_px(static) - round(bar_px(static))) <= 0.05, r.stdout


def test_fit_weight_takes_axis_pins(tmp_path):
    vf = variable(tmp_path / "v.ttf", extra=[("opsz", 8, 12, 32, "Optical")])
    step = STEP.parent / "fit_weight.py"

    def fit(*args):
        r = subprocess.run([sys.executable, "-I", str(step), "--quiet", "--tolerance", "0.05",
                            *args, str(vf)], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
        return int(r.stdout)

    assert fit() != fit("--axis", "opsz=32")
    assert fit("--axis", "opsz=99") == fit("--axis", "opsz=32")     # clamped, like statics


def test_fit_weight_on_an_axis_starting_at_400(tmp_path):
    vf = variable(tmp_path / "v.ttf", wght=(400, 400, 900))
    r = subprocess.run([sys.executable, "-I", str(STEP.parent / "fit_weight.py"), str(vf)],
                       capture_output=True, text=True)
    assert "Traceback" not in r.stderr, r.stderr


def test_regular_wght_keeps_light_weights_of_an_axis_above_100(tmp_path):
    from fontTools.ttLib import TTFont
    vf = variable(tmp_path / "v.ttf", wght=(300, 400, 700))
    r, statics = cut(tmp_path, vf, "--weights", "200 300 400 500", "--regular-wght", "360")
    got = {TTFont(p)["OS/2"].usWeightClass: p for p in statics}
    assert sorted(got) == [300, 400, 500], r.stdout
    assert "Light" in r.stdout and "(wght 300)" in r.stdout
    assert "skipped ExtraLight (200)" in r.stdout          # said, not dropped silently


def test_regular_wght_on_an_axis_starting_at_regular(tmp_path):
    vf = variable(tmp_path / "v.ttf", wght=(400, 400, 900))
    r, statics = cut(tmp_path, vf, "--weights", "300 400 700", "--regular-wght", "450")
    assert len(statics) == 2 and "skipped Light (300)" in r.stdout, r.stdout


def test_statics_say_which_weights_they_skip(tmp_path):
    vf = variable(tmp_path / "v.ttf", wght=(300, 400, 700))
    r, statics = cut(tmp_path, vf, "--weights", "100 400 900")
    assert len(statics) == 1
    assert "skipped Thin (100)" in r.stdout and "skipped Black (900)" in r.stdout


def test_statics_ital_pin_makes_an_italic(tmp_path):
    from fontTools.ttLib import TTFont
    vf = variable(tmp_path / "v.ttf", extra=[("ital", 0, 0, 1, "Italic")])
    _, [upright] = cut(tmp_path, vf, "--weights", "400", out="r")
    _, [italic] = cut(tmp_path, vf, "--weights", "400", "--axis", "ital=1", out="i")
    assert upright.name == "T-Regular.ttf" and italic.name == "T-Italic.ttf"
    f = TTFont(italic)
    assert f["OS/2"].fsSelection & 0x41 == 1 and f["head"].macStyle == 2
    assert f["name"].getDebugName(2) == "Italic"


def test_statics_ital_pin_zero_is_upright_on_an_italic_default(tmp_path):
    from fontTools.ttLib import TTFont
    vf = variable(tmp_path / "v.ttf", extra=[("ital", 0, 1, 1, "Italic")])
    f = TTFont(vf)
    f["OS/2"].fsSelection, f["head"].macStyle, f["post"].italicAngle = 1, 2, -10
    f.save(vf)
    _, [upright] = cut(tmp_path, vf, "--weights", "400", "--axis", "ital=0", out="r")
    _, [italic] = cut(tmp_path, vf, "--weights", "400", out="i")
    u = TTFont(upright)
    assert upright.name == "T-Regular.ttf" and italic.name == "T-Italic.ttf"
    assert not u["OS/2"].fsSelection & 1 and u["post"].italicAngle == 0


def test_statics_ital_pin_that_clamps_to_upright(tmp_path):
    vf = variable(tmp_path / "v.ttf", extra=[("ital", 0, 0, 1, "Italic")])
    r = subprocess.run([sys.executable, "-I", str(STEP), "-o", str(tmp_path / "o"), "--family",
                        "T", "--weights", "400", "--axis", "ital=-12", str(vf)],
                       capture_output=True, text=True)
    assert r.returncode != 0 and "clamps to 0" in r.stderr and not (tmp_path / "o").exists()


def test_cff2_source_gives_cff_statics_named_otf(tmp_path):
    from test_cli import run
    from test_outlines import make_font
    from fontTools.ttLib import TTFont
    vf = make_font(tmp_path / "VF.otf", "cff2", variable=True)
    out = tmp_path / "out"
    r = run("statics", "-o", str(out), "--family", "Cant", "--suffix", "Wide", "--weights", "400 700", str(vf))
    assert r.returncode == 0, r.stdout + r.stderr
    assert sorted(p.name for p in out.iterdir()) == ["CantWide-Bold.otf", "CantWide-Regular.otf"]
    with TTFont(out / "CantWide-Bold.otf") as t:
        assert "CFF " in t and "CFF2" not in t and "fvar" not in t
        cff = t["CFF "].cff
        assert cff.fontNames == ["CantWide-Bold"]
        assert cff.topDictIndex[0].FamilyName == "Cant Wide"
        assert cff.topDictIndex[0].FullName == "Cant Wide Bold"
    r = run("run", "--no-config", "--no-ask", "--otf2ttf", "-o", str(tmp_path / "t"),
            str(out / "CantWide-Bold.otf"))
    assert r.returncode == 0, r.stderr
    with TTFont(tmp_path / "t" / "CantWide-Bold.ttf") as t:
        assert "glyf" in t


def hinted_cff2(path):
    """A CFF2 variable font with blue zones: 'o' is two overlapping boxes with stem hints and
    a hint substitution between them, 'x' a box that overlaps nothing."""
    from fontTools.fontBuilder import FontBuilder
    from fontTools.misc.psCharStrings import T2CharString

    stems = [0, 50, 400, 50, "hstemhm", 0, 50, "hintmask"]
    box = [300, 0, 0, 500, -300, 0, "rlineto"]
    programs = {
        ".notdef": [],
        "o": [*stems, b"\xe0", 0, 0, "rmoveto", *box,
              "hintmask", b"\xa0", 200, -500, "rmoveto", *box],
        "x": [*stems, b"\xe0", 0, 0, "rmoveto", *box],
    }
    order = list(programs)
    fb = FontBuilder(1000, isTTF=False)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap({ord(g): g for g in order[1:]})
    fb.setupHorizontalMetrics({g: (600, 0) for g in order})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "Var", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    fb.setupFvar([("wght", 100, 400, 900, "Weight")], [])
    fb.setupCFF2({g: T2CharString(program=p) for g, p in programs.items()},
                 fdArrayList=[{"BlueValues": [-10, 0, 500, 510], "StdVW": 80}],
                 regions=[{"wght": (0, 1, 1)}])
    fb.save(str(path))
    return path


def test_cff2_static_keeps_its_hinting_through_overlap_removal(tmp_path):
    from fontTools.pens.recordingPen import RecordingPen
    from fontTools.ttLib import TTFont
    vf = hinted_cff2(tmp_path / "v.otf")
    cut(tmp_path, vf, "--weights", "400")
    font = TTFont(tmp_path / "out" / "T-Regular.otf")
    top = font["CFF "].cff.topDictIndex[0]
    assert top.Private.BlueValues == [-10, 0, 500, 510] and top.Private.StdVW == 80
    o, x = (top.CharStrings[g] for g in "ox")
    pen = RecordingPen()
    o.draw(pen)
    x.decompile()
    assert [op for op, _ in pen.value].count("moveTo") == 1        # the boxes are merged
    program = o.program
    assert program[:8] == [0, 50, 400, 50, "hstemhm", 0, 50, "hintmask"], program
    masks = [program[i + 1] for i, t in enumerate(program) if t == "hintmask"]
    assert masks[:2] == [b"\xe0", b"\xa0"], program
    assert "hintmask" in x.program and "hstemhm" in x.program
    xs, ys = zip(*(p for _, pts in pen.value for p in pts))
    assert (min(xs), max(xs), min(ys), max(ys)) == (0, 500, 0, 500)


def test_cff2_static_is_hinted_like_the_instance(tmp_path):
    """Cantarell: nearly every glyph overlaps; under hintslight each must stay as tall as the
    same instance with its overlaps and hints untouched."""
    vf = Path("/usr/share/fonts/cantarell/Cantarell-VF.otf")
    if not vf.is_file():
        pytest.skip("needs Cantarell VF (CFF2)")
    from fontTools.ttLib import TTFont
    from fontTools.varLib.instancer import OverlapMode, instantiateVariableFont
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune.ftrender import Renderer
    cut(tmp_path, vf, "--weights", "700")
    kept = tmp_path / "kept.otf"
    instantiateVariableFont(TTFont(vf), {"wght": 700}, overlap=OverlapMode.KEEP_AND_DONT_SET_FLAGS,
                            downgradeCFF2=True).save(kept)
    static = tmp_path / "out" / "T-Bold.otf"
    chars = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    with Renderer() as rr:
        off = [(c, ppem) for ppem in (11, 13, 15, 18) for c in chars
               if any(abs(a - b) > 1 / 8 for a, b in
                      zip(rr.extent(str(static), ppem, c), rr.extent(str(kept), ppem, c)))]
    assert not off, off


@pytest.mark.parametrize("wght", ["99", "102", "698", "700", "800"])
def test_regular_wght_outside_the_distinct_range_is_refused(tmp_path, wght):
    """Nearer to the ends the re-spaced weights round to the same wght (699 gave a
    Medium equal to Regular and a SemiBold equal to Bold)."""
    vf = variable(tmp_path / "v.ttf")
    r = subprocess.run([sys.executable, "-I", str(STEP), "-o", str(tmp_path / "out"),
                        "--family", "T", "--regular-wght", wght, str(vf)],
                       capture_output=True, text=True)
    assert r.returncode != 0 and "must be 103-697" in r.stderr, r.stdout + r.stderr
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("wght", ["103", "697"])
def test_regular_wght_at_the_ends_keeps_every_weight_distinct(tmp_path, wght):
    vf = variable(tmp_path / "v.ttf")
    r, _ = cut(tmp_path, vf, "--weights", "100 200 300 400 500 600 700", "--regular-wght", wght)
    cuts = [float(c) for c in re.findall(r"\(wght ([0-9.]+)\)", r.stdout)]
    assert len(cuts) == 7 and cuts == sorted(set(cuts)), r.stdout
