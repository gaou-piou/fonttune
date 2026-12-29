"""The outline format comes from the tables, never from the file suffix."""
import os
import shutil

import pytest

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

from test_cli import run

needs_hint = pytest.mark.skipif(not shutil.which("ttfautohint"), reason="ttfautohint not installed")


def _square(pen):
    pen.moveTo((100, 0))
    pen.lineTo((100, 700))
    pen.lineTo((500, 700))
    pen.lineTo((500, 0))
    pen.closePath()


def make_font(path, kind, family="Test", variable=False):
    """A small font with 'truetype', 'cff' or 'cff2' outlines, whatever path is called."""
    order = [".notdef", "H", "O", "o", "x"]
    fb = FontBuilder(1000, isTTF=kind == "truetype")
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap({ord(c): c for c in order[1:]})
    if kind == "truetype":
        glyphs = {}
        for g in order:
            pen = TTGlyphPen(None)
            _square(pen)
            glyphs[g] = pen.glyph()
        fb.setupGlyf(glyphs)
    else:
        cs = {}
        for g in order:
            pen = T2CharStringPen(None if kind == "cff2" else 600, None, CFF2=kind == "cff2")
            _square(pen)
            cs[g] = pen.getCharString()
    if kind == "cff":
        fb.setupCFF(family + "-Regular", {"FullName": family}, cs, {})
    fb.setupHorizontalMetrics({g: (600, 100) for g in order})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": family, "styleName": "Regular"})
    fb.setupOS2(sTypoAscender=800, sTypoDescender=-200, usWinAscent=800, usWinDescent=200, sxHeight=500,
                sCapHeight=700)
    fb.setupPost()
    if variable:
        fb.setupFvar([("wght", 400, 400, 900, "Weight")], [])
    if kind == "cff2":
        fb.setupCFF2(cs, regions=[{"wght": (0, 1, 1)}] if variable else None)
    fb.save(str(path))
    return path


def tables(path):
    with TTFont(path) as t:
        return set(t.keys())


def outs(d):
    return sorted(p.name for p in d.iterdir() if p.name != "fonttune.json")


def go(*a):
    r = run("run", "--no-config", "--no-ask", *map(str, a))
    assert r.returncode == 0, r.stdout + r.stderr
    return r


def test_otf2ttf_converts_by_content_not_suffix(tmp_path):
    src = tmp_path / "in"
    src.mkdir()
    make_font(src / "Cff.ttf", "cff")            # CFF under a .ttf name
    make_font(src / "Glyf.otf", "truetype")      # glyf under an .otf name
    out = tmp_path / "out"
    go("--otf2ttf", "-o", out, src / "Cff.ttf", src / "Glyf.otf")
    assert outs(out) == ["Cff.ttf", "Glyf.ttf"]
    for n in outs(out):
        assert "glyf" in tables(out / n) and "CFF " not in tables(out / n)


def test_otf2ttf_converts_static_cff2_and_leaves_variable_cff2(tmp_path):
    a = make_font(tmp_path / "S.otf", "cff2")
    b = make_font(tmp_path / "V.otf", "cff2", variable=True)
    out = tmp_path / "out"
    r = go("--otf2ttf", "-o", out, a, b)
    assert outs(out) == ["S.ttf", "V.otf"]
    assert "glyf" in tables(out / "S.ttf") and "CFF2" not in tables(out / "S.ttf")
    assert (out / "V.otf").read_bytes() == b.read_bytes()
    assert "variable CFF2" in r.stderr


@needs_hint
@pytest.mark.parametrize("name,kind", [("A.ttf", "cff"), ("B.otf", "truetype")])
def test_hint_reads_the_format_from_the_tables(tmp_path, name, kind):
    f = make_font(tmp_path / name, kind)
    out = tmp_path / "out"
    go("--hint", "balanced", "-o", out, f)
    (built,) = outs(out)
    assert "fpgm" in tables(out / built)


def test_hint_with_variable_cff2_does_not_fail(tmp_path):
    f = make_font(tmp_path / "V.otf", "cff2", variable=True)
    r = go("--hint", "balanced", "-o", tmp_path / "out", f)
    assert "plan: hint" in r.stdout and outs(tmp_path / "out") == ["V.otf"]


def test_added_otf2ttf_takes_its_place_in_the_step_order(tmp_path):
    f = make_font(tmp_path / "A.otf", "cff")
    r = run("run", "--no-config", "--pixel-grid", "16", "--hint", "balanced", "--bake-darkening", "15",
            "--dry-run", "-o", str(tmp_path / "o"), str(f))
    assert "plan: otf2ttf, bake_darkening, pixel_grid, hint" in r.stdout, r.stdout


def test_pixel_grid_left_out_of_the_plan_without_truetype(tmp_path):
    f = make_font(tmp_path / "A.otf", "cff")
    r = go("--pixel-grid", "16", "-o", tmp_path / "out", f)
    assert "plan: (copy only)" in r.stdout and "pixel_grid needs TrueType" in r.stderr


@pytest.mark.parametrize("extra", [[], ["--in-place"]])
def test_two_inputs_must_not_end_up_in_one_file(tmp_path, extra):
    d = tmp_path / "in"
    d.mkdir()
    a, b = make_font(d / "X.ttf", "truetype", "Keep"), make_font(d / "X.otf", "cff", "Other")
    before = a.read_bytes(), b.read_bytes()
    where = extra or ["-o", str(tmp_path / "out")]
    r = run("run", "--no-config", "--no-ask", "--otf2ttf", *where, str(a), str(b))
    assert r.returncode != 0 and "fonttune:" in r.stderr and "X.ttf" in r.stderr
    assert (a.read_bytes(), b.read_bytes()) == before and not (tmp_path / "out").exists()


@pytest.mark.parametrize("extra", [["--otf2ttf"], ["--hint", "balanced"]])
def test_in_place_does_not_overwrite_a_font_it_was_not_given(tmp_path, extra):
    a = make_font(tmp_path / "X.ttf", "truetype", "Keep")
    b = make_font(tmp_path / "X.otf", "cff", "Other")
    before = a.read_bytes(), b.read_bytes()
    r = run("run", "--no-config", "--no-ask", "--in-place", *extra, str(b))
    assert r.returncode != 0 and "already exists" in r.stderr
    assert (a.read_bytes(), b.read_bytes()) == before


@pytest.mark.parametrize("name,extra", [("G.ttf", []), ("G.otf", ["--otf2ttf"])])
def test_output_directory_holding_the_input_is_refused(tmp_path, name, extra):
    f = make_font(tmp_path / name, "truetype" if name.endswith("ttf") else "cff")
    before = f.read_bytes()
    r = run("run", "--no-config", "--no-ask", *extra, "-o", str(tmp_path), str(f))
    assert r.returncode != 0 and "--in-place" in r.stderr and "Traceback" not in r.stderr
    assert f.read_bytes() == before and sorted(os.listdir(tmp_path)) == [name]


def test_rerun_into_the_same_output_still_works(tmp_path):
    f = make_font(tmp_path / "A.otf", "cff")
    for _ in range(2):
        go("--otf2ttf", "-o", tmp_path / "out", f)
    assert outs(tmp_path / "out") == ["A.ttf"]


# --- the questions ------------------------------------------------------------

def _facts(tmp_path, *kinds, **kw):
    from fonttune.cli import facts
    return facts([str(make_font(tmp_path / f"F{i}.otf", k, f"F{i}", **kw)) for i, k in enumerate(kinds)])


def _ask(monkeypatch, fx, answers, cfg=(), skip=()):
    """Drive ask_config: answers {key: value}, everything else keeps its default."""
    from fonttune import prompts
    from fonttune.cli import DEFAULTS
    asked = []

    def answer(key, default):
        asked.append(key)
        v = answers.get(key, default)
        return v.pop(0) if isinstance(v, list) else v

    monkeypatch.setattr(prompts, "yesno", lambda k, text, d, *a: answer(k, d))
    monkeypatch.setattr(prompts, "choice", lambda k, text, opts, d, *a: answer(k, d))
    monkeypatch.setattr(prompts, "number", lambda k, *a: answer(k, "16"))
    monkeypatch.setattr(prompts, "text_line", lambda k, *a: answer(k, ""), raising=False)
    monkeypatch.setattr(prompts, "hintstyle", lambda: "medium")
    monkeypatch.setattr("builtins.input", lambda *a: "")
    return prompts.ask_config({**DEFAULTS, **dict(cfg)}, fx, set(skip)), asked


def test_facts_cff_means_convertible(tmp_path):
    fx = _facts(tmp_path, "cff2", variable=True)
    assert not fx["cff"] and not fx["truetype"]


def test_pixel_grid_on_cff_asks_to_convert(tmp_path, monkeypatch):
    fx = _facts(tmp_path, "cff")
    cfg, asked = _ask(monkeypatch, fx, {"otf2ttf": [False, True], "pixel_grid": "16", "hint": ""})
    assert cfg["otf2ttf"] is True and cfg["pixel_grid"] == "16" and asked.count("otf2ttf") == 2


def test_pixel_grid_declined_conversion_keeps_even_spacing(tmp_path, monkeypatch):
    fx = _facts(tmp_path, "cff")
    cfg, asked = _ask(monkeypatch, fx, {"otf2ttf": False, "pixel_grid": "16", "hint": "",
                                        "even_spacing": "latin"})
    assert cfg["pixel_grid"] == "" and cfg["even_spacing"] == "latin" and not cfg["otf2ttf"]


def test_pixel_grid_given_for_cff_without_conversion_is_dropped(tmp_path, monkeypatch, capsys):
    fx = _facts(tmp_path, "cff")
    cfg, asked = _ask(monkeypatch, fx, {"even_spacing": "latin"}, cfg={"pixel_grid": "16", "hint": ""},
                      skip={"pixel_grid", "otf2ttf", "hint"})
    assert cfg["pixel_grid"] == "" and cfg["even_spacing"] == "latin"
    assert "[pixel_grid] skipped" in capsys.readouterr().out


def test_hint_turns_the_conversion_on_in_the_summary(tmp_path, monkeypatch):
    fx = _facts(tmp_path, "cff")
    cfg, _ = _ask(monkeypatch, fx, {"otf2ttf": False, "pixel_grid": "off", "hint": "balanced"})
    assert cfg["otf2ttf"] is True
