"""bake_darkening step: FreeType's stem darkening drawn into CFF outlines."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.recordingPen import RecordingPen
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

ROOT = Path(__file__).resolve().parent.parent
STEP = ROOT / "fonttune" / "steps" / "bake_darkening.py"
BIN = ROOT / "bin" / "fonttune"
sys.path.insert(0, str(ROOT))
pytest.importorskip("freetype")
from fonttune import darken  # noqa: E402

STOCK = [500, 400, 1000, 275, 1667, 275, 2333, 0]     # FreeType's darkening curve
TEXT = "lonxH"
BLUES = [-30, 0, 1080, 1110, 1440, 1470]


def rect(pen, x0, y0, x1, y1):
    pen.moveTo((x0, y0)); pen.lineTo((x1, y0)); pen.lineTo((x1, y1)); pen.lineTo((x0, y1))
    pen.closePath()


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
    oval(100, -30, 980, 1110, True)
    oval(260, 130, 820, 950, False)


def n(pen):
    pen.moveTo((120, 0)); pen.lineTo((280, 0)); pen.lineTo((280, 920)); pen.lineTo((760, 920))
    pen.lineTo((760, 0)); pen.lineTo((920, 0)); pen.lineTo((920, 1080)); pen.lineTo((120, 1080))
    pen.closePath()


def u(pen):
    """Two stems and a bar at the bottom, flat on the x-height: stands for x."""
    pen.moveTo((120, 0)); pen.lineTo((920, 0)); pen.lineTo((920, 1080)); pen.lineTo((760, 1080))
    pen.lineTo((760, 160)); pen.lineTo((280, 160)); pen.lineTo((280, 1080)); pen.lineTo((120, 1080))
    pen.closePath()


def h(pen):
    """Two stems up to the capital height and a bar between them."""
    rect(pen, 120, 0, 280, 1440)
    rect(pen, 760, 0, 920, 1440)
    rect(pen, 280, 640, 760, 800)


GLYPHS = {                      # char: (draw, hint operators before the path)
    "l": (lambda p: rect(p, 100, 0, 260, 1440), [100, 160, "vstem"]),
    "o": (ring, [-30, 160, 820, 160, "hstem", 100, 160, 560, 160, "vstem"]),
    "n": (n, [920, 160, "hstem", 120, 160, 480, 160, "vstem"]),
    "x": (u, [0, 160, 920, -20, "hstem", 120, 160, 480, 160, "vstem"]),
    "H": (h, [640, 160, 640, -20, "hstem", 120, 160, 480, 160, "vstem"]),
}


def make(path, xh=1080, **private):
    """xh: the x-height; private: extra entries of the Private dict."""
    def glyph(draw, hints):
        pen = T2CharStringPen(1100, None)
        draw(pen)
        cs = pen.getCharString()
        cs.program[1:1] = hints                  # after the width
        return cs
    order = [".notdef", *GLYPHS]
    fb = FontBuilder(2000, isTTF=False)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap({ord(c): c for c in GLYPHS})
    def scaled(draw):
        """The x-height glyphs o and x, stretched to xh."""
        return lambda pen: draw(TransformPen(pen, (1, 0, 0, xh / 1080, 0, 0)))
    glyphs = dict(GLYPHS)
    if xh != 1080:
        glyphs.update(o=(scaled(ring), []), x=(scaled(u), [xh, -20, "hstem"]))
    fb.setupCFF("T", {}, {".notdef": glyph(lambda p: None, []),
                          **{c: glyph(*g) for c, g in glyphs.items()}},
                {"BlueValues": [-30, 0, xh, round(1110 * xh / 1080), 1440, 1470],
                 "BlueScale": 0.03796, "BlueShift": 7, "BlueFuzz": 0, **private})
    fb.setupHorizontalMetrics({g: (1100, 100) for g in order})
    fb.setupHorizontalHeader(ascent=1600, descent=-400)
    fb.setupNameTable({"familyName": "T", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    fb.font.save(path)
    return path


def run(*args):
    return subprocess.run([sys.executable, "-I", str(STEP), *map(str, args)],
                          capture_output=True, text=True)


def baked(tmp_path):
    """-> (original, baked copy, output of the step)."""
    original = make(tmp_path / "original.otf")
    copy = Path(shutil.copy(original, tmp_path / "baked.otf"))
    r = run("--ppem", "14.67", copy)
    assert r.returncode == 0, r.stderr
    return str(original), str(copy), r.stdout


def outline(path, glyph):
    """(xMin, yMin, xMax, yMax), advance width and the charstring program."""
    font = TTFont(path)
    cs = font["CFF "].cff[0].CharStrings[glyph]
    pen = BoundsPen(None)
    cs.draw(pen)
    return pen.bounds, cs.width, cs.program


def stems(program, op):
    """Edges of the hstem or vstem hints of a charstring that starts with its width."""
    args, edges, pos = [], [], 0
    for token in program:
        if not isinstance(token, str):
            args.append(token)
            continue
        if token == op:
            for start, size in zip(args[len(args) % 2::2], args[len(args) % 2 + 1::2]):
                edges.append((pos + start, pos + start + size))
                pos += start + size
            return edges
        if token not in ("hstem", "vstem"):
            break
        args = []
    return edges


def test_baked_font_looks_like_the_darkened_original_with_or_without_darkening(tmp_path):
    original, copy, _ = baked(tmp_path)
    with darken.renderer(None) as plain, darken.renderer(STOCK) as dark:
        target = dark.ink(original, 14.67, TEXT)
        assert plain.ink(original, 14.67, TEXT) < 0.9 * target          # what Chromium draws today
        for name, renderer in (("Chromium, no darkening", plain), ("GTK and Firefox", dark)):
            assert renderer.ink(copy, 14.67, TEXT) == pytest.approx(target, rel=0.04), name


def test_only_vertical_stems_get_wider(tmp_path):
    original, copy, _ = baked(tmp_path)
    grown = set()
    for glyph in GLYPHS:
        (x0, y0, x1, y1), width, program = outline(original, glyph)
        (a0, b0, a1, b1), new_width, new_program = outline(copy, glyph)
        assert (b0, b1, new_width) == (y0, y1, width), glyph          # heights and advance stay
        assert abs((a0 + a1) - (x0 + x1)) <= 2, glyph                 # the glyph stays centred
        grown.add(round((a1 - a0) - (x1 - x0)))
        assert stems(new_program, "hstem") == stems(program, "hstem"), glyph
        for (left, right), (new_left, new_right) in zip(stems(program, "vstem"),
                                                        stems(new_program, "vstem")):
            assert new_left < left and new_right > right, glyph
    assert min(grown) > 10 and max(grown) - min(grown) <= 2, grown    # the same for every glyph


def test_x_height_is_the_same_at_the_size_chromium_rounds_to(tmp_path):
    """11 pt is 14.67 px; Chromium draws 15 px, and without darkening FreeType boosts
    an x-height of 8.1 px to 9."""
    original, copy, _ = baked(tmp_path)

    def top(renderer, font, ppem, char):
        return round(renderer.extent(font, ppem, char)[0])
    with darken.renderer(None) as plain, darken.renderer(STOCK) as dark:
        assert (top(dark, original, 14.67, "x"), top(plain, original, 15, "x")) == (8, 9)
        assert (top(dark, copy, 14.67, "x"), top(plain, copy, 15, "x")) == (8, 8)
        assert top(plain, copy, 15, "o") == 8                        # overshoot still suppressed


def differing_sizes(font):
    """Sizes from 11 to 32 px where x or H take other rows without darkening than with it."""
    with darken.renderer(None) as plain, darken.renderer(STOCK) as dark:
        return [s for s in range(11, 33)
                if any(round(plain.extent(font, s, c)[0]) != round(dark.extent(font, s, c)[0]) for c in "xH")]


def test_all_sizes_keeps_the_heights_at_every_size(tmp_path):
    original, copy, _ = baked(tmp_path)
    assert differing_sizes(copy)                            # the default only fixes the baked size
    exact = str(shutil.copy(original, tmp_path / "exact.otf"))
    r = run("--ppem", "14.67", "--all-sizes", exact)
    assert r.returncode == 0 and "same heights at every size" in r.stdout, r.stdout + r.stderr
    assert differing_sizes(exact) == []
    scale = TTFont(exact)["CFF "].cff[0].Private.BlueScale
    assert 24 / 2000 <= scale < TTFont(copy)["CFF "].cff[0].Private.BlueScale    # overshoot kept to 24 px


def test_second_run_changes_nothing(tmp_path):
    _, copy, first = baked(tmp_path)
    programs = [outline(copy, g)[2] for g in GLYPHS]
    r = run("--ppem", "14.67", copy)
    assert r.returncode == 0 and "already" in r.stdout and "wider" in first, r.stdout + first
    assert [outline(copy, g)[2] for g in GLYPHS] == programs


def test_seac_glyph_is_kept_and_does_not_stop_the_step(tmp_path):
    path = make(tmp_path / "t.otf")
    font = TTFont(path, recalcBBoxes=False)
    cs = font["CFF "].cff[0].CharStrings["x"]
    cs.decompile()
    cs.program[:] = [1100, 0, 0, 34, 194, "endchar"]
    font.save(path)
    r = run("--ppem", "14.67", path)
    assert r.returncode == 0 and "wider" in r.stdout, r.stdout + r.stderr


def icons(pen):
    """Two shapes drawn in opposite directions, and a ring (Nerd Fonts icons)."""
    rect(pen, 100, 0, 300, 400)                                   # counterclockwise
    pen.moveTo((500, 0)); pen.lineTo((500, 400)); pen.lineTo((700, 400)); pen.lineTo((700, 0))
    pen.closePath()                                               # clockwise, on its own
    rect(pen, 100, 600, 900, 1400)
    pen.moveTo((300, 800)); pen.lineTo((300, 1200)); pen.lineTo((700, 1200)); pen.lineTo((700, 800))
    pen.closePath()                                               # its counter


def contours(path, glyph):
    """Width of each contour."""
    font = TTFont(path)
    pen = RecordingPen()
    font.getGlyphSet()[glyph].draw(pen)
    out, xs = [], []
    for op, points in pen.value:
        xs += [x for x, _ in points]
        if op == "closePath":
            out.append(max(xs) - min(xs))
            xs = []
    return out


def test_a_shape_drawn_the_other_way_round_gets_bolder_too(tmp_path, monkeypatch):
    monkeypatch.setitem(GLYPHS, "I", (icons, []))
    original, copy, _ = baked(tmp_path)
    first, other, box, counter = (b - a for a, b in zip(contours(original, "I"), contours(copy, "I")))
    assert first > 10 and other == first and box == first, (first, other, box, counter)
    assert counter == -first                                      # a counter gets narrower


def test_variable_cff2_fonts_are_named_as_such(tmp_path):
    path = make(tmp_path / "t.otf")
    font = TTFont(path)
    from fontTools.cffLib.CFFToCFF2 import convertCFFToCFF2
    convertCFFToCFF2(font)
    font.save(path)
    r = run("--ppem", "14.67", path)
    assert r.returncode == 0 and "CFF2" in r.stdout and "left as it is" in r.stdout, r.stdout + r.stderr


def fonttune_cli(*args):
    return subprocess.run([sys.executable, str(BIN), *map(str, args)], capture_output=True, text=True,
                          env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent",
                               "XDG_CONFIG_HOME": "/nonexistent"})


def test_darken_refuses_to_fit_a_curve_on_a_baked_font(tmp_path):
    """Its weight is in the outlines: the curve would come out several times too strong."""
    _, copy, output = baked(tmp_path)
    assert "vertical-stem darkening off" in output, output
    r = fonttune_cli("darken", "--ppem", "14.67", copy)
    assert r.returncode == 2 and "baked in" in r.stderr, r.stdout + r.stderr


def test_a_font_collection_is_copied_with_a_note(tmp_path):
    from fontTools.ttLib import TTCollection
    collection = TTCollection()
    collection.fonts = [TTFont(make(tmp_path / "a.otf"))]
    path = tmp_path / "c.ttc"
    collection.save(path)
    r = fonttune_cli("run", "--no-config", "--bake-darkening", "14.67", "-o", tmp_path / "out", path)
    assert r.returncode == 0 and "no step edits collections" in r.stdout + r.stderr, r.stdout + r.stderr
    assert (tmp_path / "out" / "c.ttc").read_bytes() == path.read_bytes()


def test_the_summary_of_choices_names_the_step():
    from fonttune import advice
    from fonttune.cli import DEFAULTS
    state = {"firefox": {}, "chromium_flag_files": [], "gtk": {}, "rendering": "automatic"}
    text = advice.render({**DEFAULTS, "bake_darkening": "auto"}, hs="slight", state=state)
    assert "darkening drawn in" in text, text


def test_advice_keeps_the_hinting_snippet_off_for_a_baked_font():
    """Apps that obey hintmedium and those that do not would draw differently."""
    from fonttune import advice
    from fonttune.cli import DEFAULTS
    state = {"firefox": {}, "chromium_flag_files": [], "gtk": {}, "rendering": "automatic"}
    cfg = {**DEFAULTS, "hint": "natural", "bake_darkening": "auto"}
    for hs in ("slight", "medium"):
        text = advice.render(cfg, hs=hs, state=state)
        assert "leave the package's 80-<package>.conf off" in " ".join(text.split()), text
        assert "ln -s /usr/share/fontconfig/conf.avail/80" not in text and "font-hinting" not in text, text


def test_cli_runs_the_step_and_checks_its_value(tmp_path):
    font = make(tmp_path / "t.otf")
    base = [sys.executable, str(BIN), "run", "--no-config", "-o", str(tmp_path / "out")]
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path)}

    def fonttune(*args, **extra):
        return subprocess.run([*base, *args, str(font)], capture_output=True, text=True,
                              env={**env, **extra})
    r = fonttune("--bake-darkening", "14.67")
    assert r.returncode == 0 and "bake_darkening" in r.stdout and "wider" in r.stdout, r.stderr
    assert outline(tmp_path / "out" / "t.otf", "l")[0] != outline(font, "l")[0]
    assert "bake_darkening" in fonttune("--dry-run", FONTTUNE_BAKE_DARKENING="auto").stdout
    r = fonttune("--bake-darkening", "14.67", "--bake-all-sizes")
    assert r.returncode == 0 and "same heights" in r.stdout, r.stdout + r.stderr
    r = fonttune(FONTTUNE_BAKE_DARKENING="14.67", FONTTUNE_BAKE_ALL_SIZES="true")
    assert r.returncode == 0 and "same heights" in r.stdout, r.stdout + r.stderr
    r = fonttune("--bake-darkening", "-3", "--dry-run")
    assert r.returncode != 0 and "bake_darkening" in r.stderr


def test_configure_asks_about_darkening(monkeypatch, capsys):
    from fonttune import prompts
    from fonttune.cli import DEFAULTS
    asked = {}

    offered = {}

    def choice(key, title, options, default):
        asked[key] = title
        offered[key] = options
        return "auto" if key == "bake_darkening" else default
    monkeypatch.setattr(prompts, "choice", choice)
    monkeypatch.setattr(prompts, "yesno", lambda key, title, default: asked.update({key: title}) or default)
    monkeypatch.setattr(prompts, "hintstyle", lambda: "slight")
    facts = {"trak": False, "gridable": False, "hintable": False, "variable": False, "cff": True,
             "freetype": True, "fontbakery": False}
    cfg = prompts.ask_config(DEFAULTS, facts)
    assert cfg["bake_darkening"] == "auto" and "Chromium" in asked["bake_darkening"]
    assert "where stem darkening is on" in offered["bake_darkening"][0][1]
    assert cfg["bake_all_sizes"] is False and "every size" in asked["bake_all_sizes"]
    assert [v for v, _ in offered["bake_darkening"]][:3] == ["", "auto", "none"]
    asked.clear()
    cfg = prompts.ask_config(DEFAULTS, {**facts, "cff": False})          # TrueType: asked too
    assert cfg["bake_darkening"] == "auto" and "bake_all_sizes" not in asked, asked
    asked.clear()
    cfg = prompts.ask_config({**DEFAULTS, "bake_darkening": "auto"}, {**facts, "freetype": False})
    assert "bake_darkening" not in asked and cfg["bake_darkening"] == ""
    assert "needs python-freetype-py" in capsys.readouterr().out


def dotted(pen):
    """A counter with a stroke across its edge, as in CJK glyphs and Cyrillic De."""
    rect(pen, 0, 0, 1000, 1000)
    pen.moveTo((200, 200)); pen.lineTo((200, 800)); pen.lineTo((800, 800)); pen.lineTo((800, 200))
    pen.closePath()                                               # the counter
    rect(pen, 150, 400, 450, 600)                                 # turns like the outline


def test_a_stroke_across_a_counter_gets_bolder(tmp_path, monkeypatch):
    monkeypatch.setitem(GLYPHS, "D", (dotted, []))
    original, copy, _ = baked(tmp_path)
    outer, counter, stroke = (b - a for a, b in zip(contours(original, "D"), contours(copy, "D")))
    assert outer > 10 and stroke == outer and counter == -outer, (outer, counter, stroke)


@pytest.mark.parametrize("xh", [1000, 1040, 1080, 1120, 1160])
def test_heights_match_where_they_did_and_round_letters_stay_level(tmp_path, xh):
    original = make(tmp_path / "original.otf", xh=xh)
    copy = str(shutil.copy(original, tmp_path / "baked.otf"))
    r = run("--ppem", "14.67", copy)
    assert r.returncode == 0, r.stderr
    with darken.renderer(None) as plain, darken.renderer(STOCK) as dark:
        def rows(renderer, font, size, char):
            return round(renderer.extent(str(font), size, char)[0])
        for c in "xH":
            if rows(plain, original, 15, c) == rows(dark, original, 14.67, c):
                assert rows(plain, copy, 15, c) == rows(dark, copy, 14.67, c), c
        uneven = [(size, name) for size in range(11, 24) for name, rn in (("plain", plain), ("dark", dark))
                  if rows(rn, copy, size, "o") - rows(rn, copy, size, "x")
                  > rows(rn, original, size, "o") - rows(rn, original, size, "x")]
        assert not uneven, uneven


@pytest.mark.parametrize("stdhw, kept", [(50, True), (120, False)])
def test_the_contrast_freetype_reads_from_stem_widths_stays(tmp_path, stdhw, kept):
    """StdVW > 2 StdHW gives horizontal stems more darkening."""
    path = make(tmp_path / "t.otf", StdHW=stdhw, StdVW=160)
    r = run("--ppem", "14.67", path)
    assert r.returncode == 0, r.stderr
    private = TTFont(path)["CFF "].cff[0].Private
    assert (private.StdVW, private.StdHW) == (2000, stdhw if kept else 2000)


def test_a_curve_that_never_stops_darkening_leaves_the_font_alone(tmp_path):
    path = make(tmp_path / "t.otf")
    before = path.read_bytes()
    r = subprocess.run([sys.executable, "-I", str(STEP), "--ppem", "14.67", str(path)], capture_output=True,
                       text=True, env={"PATH": "/usr/bin:/bin", "FREETYPE_PROPERTIES":
                                       "cff:darkening-parameters=500,500,1000,400,1667,350,2333,300"})
    assert r.returncode == 0 and "left as it is" in r.stdout and "y4" in r.stdout, r.stdout + r.stderr
    assert path.read_bytes() == before


# --- TrueType: the autofitter darkens them; a large unitsPerEm keeps it from doing so ---------

def make_ttf(path, upm=2000, wide=False, bytecode=False, scan_prep=False):
    def glyph(draw):
        pen = TTGlyphPen(None)
        draw(Cu2QuPen(pen, 1.0, reverse_direction=True))
        return pen.glyph()

    def accented():
        pen = TTGlyphPen({"l": None, "dot": None})
        pen.addComponent("l", (1, 0, 0, 1, 0, 0))
        pen.addComponent("dot", (1, 0, 0, 1, 0, 0))
        return pen.glyph()
    glyphs = {".notdef": TTGlyphPen(None).glyph(), "dot": glyph(lambda p: rect(p, 100, 1520, 260, 1660)),
              **{c: glyph(draw) for c, (draw, _) in GLYPHS.items()}, "lacute": accented()}
    if wide:
        glyphs["dash"] = glyph(lambda p: rect(p, 0, 500, 5000, 660))     # 8 x 5000 > 32767
    order = list(glyphs)
    fb = FontBuilder(upm, isTTF=True)
    fb.setupGlyphOrder(order)
    cmap = {**{ord(c): c for c in GLYPHS}, 0x13a: "lacute"}
    if wide:
        cmap[0x2014] = "dash"
    fb.setupCharacterMap(cmap)
    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics({g: (1100, getattr(fb.font["glyf"][g], "xMin", 0)) for g in order})
    fb.setupHorizontalHeader(ascent=1700, descent=-400)
    fb.setupNameTable({"familyName": "T", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    from fontTools.ttLib import newTable
    from fontTools.ttLib.tables.ttProgram import Program
    for tag, code, wanted in (("fpgm", [0xB0, 0x00, 0x2C, 0x2D], bytecode),           # one function
                              ("prep", [0xB8, 0x01, 0xFF, 0x85], scan_prep)):         # dropout control
        if wanted:
            table = fb.font[tag] = newTable(tag)
            table.program = Program()
            table.program.fromBytecode(bytes(code))
    fb.font.save(path)
    return path


def box(path, glyph):
    """(xMin, yMin, xMax, yMax) and the advance, in units of 1/2000 em."""
    font = TTFont(path)
    k = 2000 / font["head"].unitsPerEm
    pen = BoundsPen(font.getGlyphSet())
    font.getGlyphSet()[glyph].draw(pen)
    return tuple(v * k for v in pen.bounds), font["hmtx"][glyph][0] * k


def baked_ttf(tmp_path, *args, **kwargs):
    original = make_ttf(tmp_path / "original.ttf", **kwargs)
    copy = Path(shutil.copy(original, tmp_path / "baked.ttf"))
    r = run("--ppem", "14.67", *args, copy)
    assert r.returncode == 0, r.stderr
    return str(original), str(copy), r.stdout


def test_baked_truetype_looks_like_the_darkened_original_with_or_without_darkening(tmp_path):
    original, copy, output = baked_ttf(tmp_path)
    assert TTFont(copy)["head"].unitsPerEm == 16000 and "wider" in output, output
    with darken.renderer(None) as plain, darken.renderer(STOCK) as dark:
        target = dark.ink(original, 14.67, TEXT)
        assert plain.ink(original, 14.67, TEXT) < 0.95 * target
        for name, renderer in (("Chromium, no darkening", plain), ("GTK and Firefox", dark)):
            assert renderer.ink(copy, 14.67, TEXT) == pytest.approx(target, rel=0.04), name


def test_baked_truetype_keeps_heights_and_advances_composites_included(tmp_path):
    original, copy, _ = baked_ttf(tmp_path)
    grown = {}
    for glyph in (*GLYPHS, "lacute"):
        (x0, y0, x1, y1), width = box(original, glyph)
        (a0, b0, a1, b1), new_width = box(copy, glyph)
        assert (b0, b1, new_width) == (y0, y1, width), glyph
        assert abs((a0 + a1) - (x0 + x1)) <= 2, glyph
        grown[glyph] = (a1 - a0) - (x1 - x0)
    assert min(grown.values()) > 5 and max(grown.values()) - min(grown.values()) <= 2, grown


def test_truetype_none_only_switches_darkening_off(tmp_path):
    original, copy, output = baked_ttf(tmp_path, "--no-weight")
    assert TTFont(copy)["head"].unitsPerEm == 16000 and "wider" not in output, output
    assert all(box(copy, g) == box(original, g) for g in (*GLYPHS, "lacute"))
    with darken.renderer(None) as plain, darken.renderer(STOCK) as dark:
        assert dark.ink(copy, 14.67, TEXT) == pytest.approx(plain.ink(copy, 14.67, TEXT), rel=0.02)


def test_cff_none_only_switches_darkening_off(tmp_path):
    original = make(tmp_path / "original.otf")
    copy = str(shutil.copy(original, tmp_path / "none.otf"))
    r = run("--ppem", "14.67", "--no-weight", copy)
    assert r.returncode == 0 and "wider" not in r.stdout, r.stdout + r.stderr
    assert all(outline(copy, g)[:2] == outline(original, g)[:2] for g in GLYPHS)
    assert TTFont(copy)["CFF "].cff[0].Private.StdVW == 2000


def test_second_run_on_a_baked_truetype_changes_nothing(tmp_path):
    _, copy, _ = baked_ttf(tmp_path)
    before = Path(copy).read_bytes()
    r = run("--ppem", "14.67", copy)
    assert r.returncode == 0 and "already" in r.stdout, r.stdout
    assert Path(copy).read_bytes() == before


def test_bytecode_is_only_dropped_when_the_font_is_hinted_again(tmp_path):
    path = make_ttf(tmp_path / "t.ttf", bytecode=True)
    before = path.read_bytes()
    r = run("--ppem", "14.67", path)
    assert r.returncode == 0 and "hint step" in r.stdout and path.read_bytes() == before, r.stdout
    r = run("--ppem", "14.67", "--hint-follows", path)
    font = TTFont(path)
    assert r.returncode == 0 and font["head"].unitsPerEm == 16000 and "fpgm" not in font, r.stdout


def test_a_glyph_too_wide_for_16000_units_scales_the_font_as_far_as_it_fits(tmp_path):
    original, copy, output = baked_ttf(tmp_path, wide=True)
    upm = TTFont(copy)["head"].unitsPerEm
    assert 8000 < upm < 16000 and "too large" in output, output


def test_a_positioning_value_too_large_for_16000_units_scales_the_font_as_far_as_it_fits(tmp_path):
    """Anchors and kerns are 16-bit too, and can reach beyond the glyph boxes."""
    from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
    path = make_ttf(tmp_path / "t.ttf")
    font = TTFont(path)
    addOpenTypeFeaturesFromString(font, "feature kern { pos l o -5000; } kern;")     # x 8 = -40000
    font.save(path)
    r = run("--ppem", "14.67", path)
    assert r.returncode == 0 and "wider" in r.stdout and "too large" in r.stdout, r.stdout + r.stderr
    assert 4000 < TTFont(path)["head"].unitsPerEm < 16000


def test_a_truetype_font_that_is_not_darkened_is_left_alone(tmp_path):
    path = make_ttf(tmp_path / "t.ttf")
    before = path.read_bytes()
    r = run("--ppem", "60", path)                  # stems of 4.8 px: beyond the darkening curve
    assert r.returncode == 0 and "left as it is" in r.stdout and path.read_bytes() == before, r.stdout


def test_darken_refuses_a_truetype_font_darkening_cannot_reach(tmp_path):
    _, copy, _ = baked_ttf(tmp_path)
    r = fonttune_cli("darken", "--ppem", "14.67", copy)
    assert r.returncode == 2 and "baked in" in r.stderr, r.stdout + r.stderr


def variable_ttf(path, **kwargs):
    from fontTools.ttLib import newTable
    font = TTFont(make_ttf(path, **kwargs))
    fvar = font["fvar"] = newTable("fvar")
    fvar.axes, fvar.instances = [], []
    font.save(path)
    return path


def test_dropout_control_alone_is_not_hinting(tmp_path):
    """Unhinted fonts carry it (Roboto Flex): it does not depend on the units per em."""
    for path in (make_ttf(tmp_path / "s.ttf", scan_prep=True), variable_ttf(tmp_path / "v.ttf", scan_prep=True)):
        r = run("--ppem", "14.67", "--no-weight", path)
        font = TTFont(path)
        assert r.returncode == 0 and font["head"].unitsPerEm == 16000 and "prep" in font, r.stdout + r.stderr


@pytest.mark.parametrize("opcode", [0x73, 0x13, 0x10, 0x77, 0x8F],
                         ids=["DELTAC1", "SZP0", "SRP0", "S45ROUND", "unknown"])
def test_a_prep_that_does_more_than_dropout_control_is_hinting(tmp_path, opcode):
    path = make_ttf(tmp_path / "t.ttf", scan_prep=True)
    font = TTFont(path)
    font["prep"].program.fromBytecode(bytes([0xB8, 0x01, 0xFF, 0x85, 0xB0, 0x00, opcode]))
    font.save(path)
    before = path.read_bytes()
    r = run("--ppem", "14.67", "--no-weight", path)
    assert r.returncode == 0 and "hint step" in r.stdout and path.read_bytes() == before, r.stdout + r.stderr


def test_a_cut_short_kern_table_leaves_the_font_alone(tmp_path):
    from fontTools.ttLib.tables.DefaultTable import DefaultTable
    path = make_ttf(tmp_path / "t.ttf")
    font = TTFont(path)
    font["kern"] = DefaultTable("kern")
    font["kern"].data = bytes([0, 0, 0, 1, 0, 0])              # the subtable header stops here
    font.save(path)
    before = path.read_bytes()
    r = run("--ppem", "14.67", path)
    assert r.returncode == 0 and "kern" in r.stdout and path.read_bytes() == before, r.stdout + r.stderr


def test_a_variable_truetype_font_gets_no_weight_and_keeps_its_hints(tmp_path):
    for name, args, said in (("plain.ttf", [], "no weight"), ("hinted.ttf", ["--no-weight"], "variable")):
        path = variable_ttf(tmp_path / name, bytecode=bool(args))
        before = path.read_bytes()
        r = run("--ppem", "14.67", "--hint-follows", *args, path)
        assert r.returncode == 0 and said in r.stdout and "left as it is" in r.stdout, r.stdout + r.stderr
        assert "turn the hint step on" not in r.stdout and path.read_bytes() == before


def test_glyph_instructions_count_as_hinting(tmp_path):
    path = make_ttf(tmp_path / "t.ttf")
    font = TTFont(path)
    font["glyf"]["l"].program.fromBytecode(bytes([0xB0, 0x00, 0x2F]))           # MDAP
    font.save(path)
    r = run("--ppem", "14.67", path)
    assert r.returncode == 0 and "hint step" in r.stdout, r.stdout + r.stderr


def test_a_kern_table_that_cannot_be_scaled_leaves_the_font_alone(tmp_path):
    from fontTools.ttLib import newTable
    from fontTools.ttLib.tables._k_e_r_n import KernTable_format_unkown
    path = make_ttf(tmp_path / "t.ttf")
    font = TTFont(path)
    kern = font["kern"] = newTable("kern")
    kern.version = 0
    sub = KernTable_format_unkown(2)
    sub.data = bytes([0, 0, 0, 14, 2, 1, 0, 0, 0, 0, 0, 0, 0, 0])
    kern.kernTables = [sub]
    font.save(path)
    before = path.read_bytes()
    r = run("--ppem", "14.67", path)
    assert r.returncode == 0 and "kern" in r.stdout and "left as it is" in r.stdout, r.stdout + r.stderr
    assert path.read_bytes() == before


def test_tracking_is_scaled_with_the_units(tmp_path):
    from fontTools.ttLib import newTable
    from fontTools.ttLib.tables._t_r_a_k import TrackData, TrackTableEntry
    path = make_ttf(tmp_path / "t.ttf")
    font = TTFont(path)
    font["name"].setName("Normal", 256, 3, 1, 0x409)
    trak = font["trak"] = newTable("trak")
    trak.version, trak.format, trak.reserved = 1.0, 0, 0
    trak.horizData = TrackData({0.0: TrackTableEntry({12.0: -40, 24.0: -10}, nameIndex=256)})
    trak.vertData = TrackData()
    font.save(path)
    r = run("--ppem", "14.67", "--no-weight", path)
    assert r.returncode == 0, r.stderr
    assert dict(TTFont(path)["trak"].horizData[0.0]) == {12.0: -320, 24.0: -80}


@pytest.mark.parametrize("tag", ["kerx", "ankr"])
def test_apple_positioning_tables_leave_the_font_alone(tmp_path, tag):
    from fontTools.ttLib.tables.DefaultTable import DefaultTable
    path = make_ttf(tmp_path / "t.ttf")
    font = TTFont(path)
    font[tag] = DefaultTable(tag)
    font[tag].data = bytes(16)
    font.save(path)
    before = path.read_bytes()
    r = run("--ppem", "14.67", path)
    assert r.returncode == 0 and tag in r.stdout and path.read_bytes() == before, r.stdout + r.stderr


def test_the_log_says_how_much_darkening_is_left(tmp_path):
    path = make_ttf(tmp_path / "t.ttf", wide=True)
    font = TTFont(path)
    font["glyf"]["dash"].coordinates.scale((2.5, 1))             # 12500 units wide: 2.56 x at most
    font["glyf"]["dash"].recalcBounds(font["glyf"])
    font.save(path)
    r = run("--ppem", "14.67", path)
    upm = TTFont(path)["head"].unitsPerEm
    assert r.returncode == 0 and upm < 8000, r.stdout + r.stderr
    assert "barely" not in r.stdout and f"about {round(6400 * 14.67 / upm)}%" in r.stdout, r.stdout


def test_cli_hands_the_step_none_and_whether_hinting_follows(tmp_path):
    hinted = make_ttf(tmp_path / "h.ttf", bytecode=True)
    r = fonttune_cli("run", "--no-config", "--hint", "natural", "--only", "bake_darkening",
                     "--bake-darkening", "14.67", "-o", tmp_path / "only", hinted)
    assert r.returncode == 0 and "hint step" in r.stdout, r.stdout + r.stderr
    assert (tmp_path / "only" / "h.ttf").read_bytes() == hinted.read_bytes()
    plain = make_ttf(tmp_path / "p.ttf")
    r = fonttune_cli("run", "--no-config", "--bake-darkening", "none", "-o", tmp_path / "none", plain)
    assert r.returncode == 0 and "no weight added" in r.stdout, r.stdout + r.stderr
    assert box(tmp_path / "none" / "p.ttf", "l") == box(plain, "l")


@pytest.mark.skipif(not shutil.which("ttfautohint"), reason="needs ttfautohint")
def test_the_pipeline_converts_rescales_and_hints(tmp_path):
    font = make(tmp_path / "t.otf")
    r = fonttune_cli("run", "--no-config", "--otf2ttf", "--hint", "natural", "--bake-darkening", "14.67",
                     "-o", tmp_path / "out", font)
    assert r.returncode == 0, r.stdout + r.stderr
    built = TTFont(tmp_path / "out" / "t.ttf")
    assert built["head"].unitsPerEm == 16000 and "fpgm" in built and "wider" in r.stdout, r.stdout


def _with_table(path, tag, data):
    from fontTools.ttLib.tables.DefaultTable import DefaultTable
    font = TTFont(path)
    font[tag] = DefaultTable(tag)           # raw bytes, as fontTools writes them back
    font[tag].data = data
    font.save(path)
    return path


@pytest.mark.parametrize("tag", ["SVG ", "sbix", "Silf", "Glat", "opbd", "lcar", "bsln", "zzzz"])
def test_a_table_that_cannot_be_rescaled_keeps_the_font(tmp_path, tag):
    """Anything not known to be scaled, unitless or dropped may hold font units."""
    from test_outlines import make_font
    path = _with_table(make_font(tmp_path / "t.ttf", "truetype"), tag, b"\0" * 16)
    before = path.read_bytes()
    r = run("--ppem", "14.67", path)
    assert r.returncode == 0 and f"cannot rescale {tag.strip()}" in r.stdout, r.stdout + r.stderr
    assert path.read_bytes() == before


def test_rescaling_scales_pclt_and_drops_the_signature(tmp_path):
    import struct
    from test_outlines import make_font
    path = make_font(tmp_path / "t.ttf", "truetype")
    pclt = bytearray(54)
    struct.pack_into(">HH", pclt, 8, 600, 500)         # pitch, xHeight
    struct.pack_into(">H", pclt, 16, 700)              # capHeight
    _with_table(path, "PCLT", bytes(pclt))
    _with_table(path, "DSIG", struct.pack(">LHH", 1, 0, 0))
    _with_table(path, "FFTM", b"\0" * 28)
    r = run("--ppem", "14.67", "--no-weight", path)
    assert r.returncode == 0 and "units per em 1000 -> 16000" in r.stdout, r.stdout + r.stderr
    with TTFont(path) as t:
        data = t.reader["PCLT"]
        assert struct.unpack_from(">HH", data, 8) == (9600, 8000)
        assert struct.unpack_from(">H", data, 16) == (11200,)
        assert "DSIG" not in t and "FFTM" in t


# --- the offset itself: no spikes, no crossings, separate shapes stay separate ----------

def polygon(pen, *points):
    pen.moveTo(points[0])
    for p in points[1:]:
        pen.lineTo(p)
    pen.closePath()


def chevron(pen):
    """A sharp concave join and a sharp tip, as in braces, xi and <."""
    polygon(pen, (100, 700), (900, 0), (900, 160), (340, 700), (900, 1240), (900, 1400))


def spur(pen):
    """The superior n of Akt (OFL), twice the size: a shoulder leaving a stem at an acute join."""
    pen.moveTo((116, 800))
    for point in ((116, 1400), (276, 1400), (276, 1332)):
        pen.lineTo(point)
    pen.qCurveTo((298, 1358), (356, 1396), (426, 1416), (468, 1416))
    pen.lineTo((476, 1416))
    pen.qCurveTo((540, 1416), (656, 1368), (728, 1266), (728, 1184))
    for point in ((728, 800), (568, 800), (568, 1148)):
        pen.lineTo(point)
    pen.qCurveTo((568, 1208), (496, 1264), (432, 1264))
    pen.lineTo((424, 1264))
    pen.qCurveTo((388, 1264), (320, 1240), (276, 1174), (276, 1112))
    pen.lineTo((276, 800))
    pen.closePath()


def close_dots(pen):
    """Two dots closer than the stems get wider."""
    rect(pen, 100, 1200, 260, 1360)
    rect(pen, 272, 1200, 432, 1360)


def on_points(path, glyph):
    """[[(x, y)] per contour] of every point of the outline."""
    font = TTFont(path)
    pen = RecordingPen()
    font.getGlyphSet()[glyph].draw(pen)
    out = []
    for op, points in pen.value:
        if op == "moveTo":
            out.append([])
        out[-1] += points
    return out


def growth(original, copy):
    """How much wider the step made the stem of l."""
    (x0, _, x1, _), (a0, _, a1, _) = outline(original, "l")[0], outline(copy, "l")[0]
    return (a1 - a0) - (x1 - x0)


@pytest.mark.parametrize("shape", [chevron, spur, ring])
def test_no_point_moves_further_than_a_stem_edge(tmp_path, monkeypatch, shape):
    """Widening by a segment moves no edge further than half of it: more is a spike."""
    monkeypatch.setitem(GLYPHS, "B", (shape, []))
    original, copy, _ = baked(tmp_path)
    half = growth(original, copy) / 2
    before, after = on_points(original, "B"), on_points(copy, "B")
    assert [len(c) for c in before] == [len(c) for c in after]           # point compatible
    worst = max(abs(a[0] - b[0]) for c, d in zip(before, after) for a, b in zip(c, d))
    assert worst <= half + 1, (worst, half)


def crossing_edges(contour):
    def side(p, q, r):
        v = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
        return (v > 0) - (v < 0)
    edges = [(a, b) for a, b in zip(contour, contour[1:] + contour[:1]) if a != b]
    return [(a, b, c, d) for i, (a, b) in enumerate(edges) for c, d in edges[i + 2:]
            if side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0]


@pytest.mark.parametrize("shape", [chevron, spur])
def test_widening_draws_no_loops(tmp_path, monkeypatch, shape):
    monkeypatch.setitem(GLYPHS, "B", (shape, []))
    _, copy, _ = baked(tmp_path)
    for contour in on_points(copy, "B"):
        assert not crossing_edges(contour), crossing_edges(contour)


def test_separate_shapes_do_not_merge(tmp_path, monkeypatch):
    monkeypatch.setitem(GLYPHS, "B", (close_dots, []))
    original, copy, _ = baked(tmp_path)
    assert growth(original, copy) > 12                                  # wider than the gap
    left, right = on_points(copy, "B")
    assert min(x for x, _ in right) - max(x for x, _ in left) >= 6


def island(pen):
    """A frame with a shape in its counter drawn like the counter (Nerd Fonts codicons): the
    nonzero rule still fills it."""
    pen.moveTo((0, 0)); pen.lineTo((0, 1400)); pen.lineTo((1000, 1400)); pen.lineTo((1000, 0))
    pen.closePath()                                               # the outline, clockwise
    rect(pen, 150, 150, 850, 1250)                                # the counter
    rect(pen, 400, 500, 600, 900)                                 # the island


def test_a_shape_inside_a_counter_gets_bolder_whichever_way_it_turns(tmp_path, monkeypatch):
    monkeypatch.setitem(GLYPHS, "D", (island, []))
    original, copy, _ = baked(tmp_path)
    outer, counter, inner = (b - a for a, b in zip(contours(original, "D"), contours(copy, "D")))
    assert outer > 10 and inner == outer and counter == -outer, (outer, counter, inner)


def block(x0, y0, x1, y1):
    return [(x0, y0, True), (x0, y1, True), (x1, y1, True), (x1, y0, True)]


@pytest.mark.parametrize("part", [
    block(100, -100, 200, 0),                 # end to end
    block(50, -100, 300, 0),                  # a wider foot under it
    block(100, 0, 300, 100),                  # overlapping, one side in common
    block(200, 0, 300, 100),                  # side by side, no gap
], ids=["stacked", "foot", "shared-side", "abutting"])
def test_touching_parts_of_a_letter_do_not_hold_a_stem_back(part):
    """A letter built from parts that meet is one shape: there is no gap to keep open."""
    from fonttune.steps.bake_darkening import emboldened
    moved = emboldened([block(100, 0, 200, 700), part], 50)
    assert [x for x, _ in moved[:4]] == [75, 75, 225, 225]


# --- a baked font is known as such, at whatever units per em it got ----------------------

def baked_below_8000(tmp_path, *args):
    path = make_ttf(tmp_path / "t.ttf", wide=True)
    font = TTFont(path)
    font["glyf"]["dash"].coordinates.scale((2.5, 1))             # 12500 units wide: 2.56 x at most
    font["glyf"]["dash"].recalcBounds(font["glyf"])
    font.save(path)
    r = run("--ppem", "14.67", *args, path)
    assert r.returncode == 0 and TTFont(path)["head"].unitsPerEm < 8000, r.stdout + r.stderr
    return path


@pytest.mark.parametrize("args", [(), ("--no-weight",)])
def test_darken_refuses_a_baked_truetype_below_8000_units(tmp_path, args):
    path = baked_below_8000(tmp_path, *args)
    assert darken.baked(str(path))
    r = fonttune_cli("darken", "--ppem", "14.67", path)
    assert r.returncode == 2 and "baked in" in r.stderr, r.stdout + r.stderr


def test_a_baked_truetype_below_8000_units_is_not_baked_again(tmp_path):
    path = baked_below_8000(tmp_path)
    before = path.read_bytes()
    r = run("--ppem", "14.67", path)
    assert r.returncode == 0 and "already" in r.stdout and path.read_bytes() == before, r.stdout


def test_an_untouched_font_is_not_taken_for_a_baked_one(tmp_path):
    assert not darken.baked(str(make_ttf(tmp_path / "t.ttf")))


@pytest.mark.skipif(not shutil.which("ttfautohint"), reason="needs ttfautohint")
def test_hinting_keeps_the_mark_of_a_baked_font(tmp_path):
    path = baked_below_8000(tmp_path)
    hinted = tmp_path / "h.ttf"
    r = subprocess.run(["ttfautohint", "--symbol", str(path), str(hinted)], capture_output=True, text=True)
    assert r.returncode == 0 and darken.baked(str(hinted)), r.stderr
