import subprocess
import sys
from pathlib import Path

import pytest

BIN = Path(__file__).resolve().parent.parent / "bin" / "fonttune"


def clean_env():
    """os.environ without the caller's FONTTUNE_* answers or config directory."""
    import os
    env = {k: v for k, v in os.environ.items() if not
           (k.startswith("FONTTUNE_") and k not in ("FONTTUNE_DEV", "FONTTUNE_LIBFREETYPE"))}
    env["XDG_CONFIG_HOME"] = _empty_config().name
    return env


def run(*a, env=None):
    """bin/fonttune; env defaults to clean_env()."""
    if env is None:
        env = clean_env()
    return subprocess.run([sys.executable, str(BIN), *a], capture_output=True, text=True, env=env)


_CONFIG = None


def _empty_config():
    """One empty config directory for the session (no saved fonttune settings)."""
    global _CONFIG
    if _CONFIG is None:
        import tempfile
        _CONFIG = tempfile.TemporaryDirectory(prefix="fonttune-test-config-")
    return _CONFIG


def desktop(tmp_path, font="Adwaita Sans 11", scale=1.0):
    """Environment whose gsettings reports this interface font and text scale."""
    d = tmp_path / "gsettings-bin"
    d.mkdir(exist_ok=True)
    gs = d / "gsettings"
    gs.write_text(f"#!/bin/sh\ncase \"$3\" in font-name) echo \"'{font}'\";; "
                  f"text-scaling-factor) echo {scale};; esac\n")
    gs.chmod(0o755)
    return {**clean_env(), "PATH": str(d)}


def test_steps_listed():
    r = run("steps")
    assert r.returncode == 0 and "pixel_grid" in r.stdout


def test_grid_and_spacing_exclusive():
    r = run("run", "--pixel-grid", "14", "--even-spacing", "all", "--dry-run",
            "-o", "/tmp/ft_unused", str(BIN))
    assert r.returncode != 0 and "mutually exclusive" in r.stderr


def test_dry_run_plan():
    r = run("run", "--profile", "clean", "--dry-run", "-o", "/tmp/ft_unused", str(BIN))
    assert r.returncode == 0 and "otf2ttf" in r.stdout and "alts" in r.stdout


def test_config_saved_and_reused(tmp_path):
    env = {**clean_env(), "XDG_CONFIG_HOME": str(tmp_path)}
    r = subprocess.run([sys.executable, str(BIN), "run", "--gasp", "sized", "--save",
                        "--dry-run", "-o", str(tmp_path / "o"), str(BIN)],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0
    assert 'gasp = "sized"' in (tmp_path / "fonttune" / "config.toml").read_text()
    r = subprocess.run([sys.executable, str(BIN), "run", "--dry-run", "-o", str(tmp_path / "o"),
                        str(BIN)], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
    assert "gasp" in r.stdout


def test_only_skip_and_unknown_step():
    r = run("run", "--profile", "clean", "--dry-run", "--in-place", "--skip", "alts", str(BIN))
    assert r.returncode == 0 and "alts" not in r.stdout
    r = run("run", "--dry-run", "--in-place", "--only", "nope", str(BIN))
    assert r.returncode != 0 and "unknown step" in r.stderr


def test_configure_writes_file_and_env_layer(tmp_path):
    out = tmp_path / "c.toml"
    env = {**clean_env(), "FONTTUNE_OTF2TTF": "true", "FONTTUNE_TRAK": "13"}
    r = subprocess.run([sys.executable, str(BIN), "configure", "--no-config", "--save-to", str(out),
                        str(BIN)], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
    assert r.returncode == 0
    t = out.read_text()
    assert "otf2ttf = true" in t and 'trak = "13"' in t


def test_trak_auto_resolves_to_ui_font_size(tmp_path):
    from fontTools.ttLib import TTFont
    src = next(iter(sorted(Path("/usr/share/fonts").rglob("SF-Pro-Rounded-*.ttf"))), None)
    if not src or "trak" not in TTFont(src, lazy=True):
        import pytest
        pytest.skip("needs a font with a trak table")
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune import system
    r = run("run", "--trak", "auto", "-o", str(tmp_path / "o"), str(src))
    assert r.returncode == 0, r.stderr
    assert f"trak auto -> bake at {system.auto_pt():g} pt" in r.stdout
    assert "trak" not in TTFont(tmp_path / "o" / src.name)


def test_hint_plan_and_validation():
    r = run("run", "--hint", "balanced", "--dry-run", "-o", "/tmp/ft_unused", str(BIN))
    assert r.returncode == 0 and "hint" in r.stdout
    r = run("run", "--hint", "bogus", "--dry-run", "-o", "/tmp/ft_unused", str(BIN))
    assert r.returncode != 0 and "unknown hint preset" in r.stderr
    r = run("run", "--hint", "light", "--hint-mode", "xyz", "--dry-run", "-o", "/tmp/ft_unused", str(BIN))
    assert r.returncode != 0 and "hint_mode" in r.stderr


def test_hint_runs_and_hintconf(tmp_path):
    import shutil

    from fontTools.ttLib import TTFont
    src = next(iter(sorted(Path("/usr/share/fonts").rglob("*.ttf"))), None)
    if not src or not shutil.which("ttfautohint"):
        import pytest
        pytest.skip("needs a system TTF and ttfautohint")
    out = tmp_path / "o"
    r = run("run", "--hint", "light", "-o", str(out), str(src))
    assert r.returncode == 0, r.stderr
    assert "fpgm" in TTFont(out / src.name)
    c = tmp_path / "80.conf"
    r = run("hintconf", "-o", str(c), str(out / src.name))
    assert r.returncode == 0 and 'name="hintstyle"' in c.read_text()


def test_advice_text():
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune import advice, cli
    st = {"firefox": {"mozilla/x.default": {"enabled": "true"}},
          "chromium_flag_files": ["brave-flags.conf"], "gtk": {"gtk-4.0": "false"},
          "rendering": "manual"}
    cfg = dict(cli.DEFAULTS, pixel_grid="14", hint="balanced")
    txt = advice.render(cfg, hs="slight", state=st)
    assert "force-enabled = true already set" in txt and "ignores the bytecode" in txt
    assert "now false, set true" in txt and "add --disable-font-subpixel-positioning" not in txt
    cfg = dict(cli.DEFAULTS, even_spacing="all")
    txt = advice.render(cfg, hs="slight", state=st)
    assert "remove --disable-font-subpixel-positioning" in txt and "already right" in txt
    assert "keep it" in txt
    assert "hint style is" in advice.render(dict(cli.DEFAULTS), hs="medium", state=st)
    # GTK4 under font-rendering=automatic ignores the key; GTK3 has no such key
    auto = dict(st, rendering="automatic", gtk={"gtk-4.0": "true", "gtk-3.0": "true"})
    txt = advice.render(dict(cli.DEFAULTS, pixel_grid="16"), hs="slight", state=auto)
    assert "ignores gtk-hint-font-metrics" in txt and "GTK3 has no such setting" in txt
    assert "now true" not in txt and "already right" not in txt
    txt = advice.render(dict(cli.DEFAULTS), hs="slight", state=auto)
    assert "which is what you want" in txt
    # switching to manual for the bytecode: say what GTK4's metrics default does then
    txt = advice.render(dict(cli.DEFAULTS, hint="balanced"), hs="full", state=dict(auto, gtk={}))
    assert "font-hinting full; GTK4 then hints the metrics" in txt
    assert "[Settings] gtk-hint-font-metrics=false" in txt
    txt = advice.render(dict(cli.DEFAULTS, hint="balanced", pixel_grid="16"), hs="slight",
                        state=dict(auto, gtk={}))
    assert "font-hinting medium" in txt and "then hints the metrics" not in txt
    txt = advice.render(dict(cli.DEFAULTS, hint="balanced"), hs="medium",
                        state=dict(st, rendering="manual"))
    assert "GTK4 runs the bytecode" in txt and "hard-codes" not in txt
    txt = advice.render(dict(cli.DEFAULTS, hint="balanced", gasp="sized"), hs="full", state=st)
    assert "lacks symmetric smoothing" in txt
    txt = advice.render(dict(cli.DEFAULTS, hint="natural", gasp="sized"), hs="full", state=st)
    assert "lacks symmetric smoothing" not in txt and "stem mode nnn" in txt
    txt = advice.render(dict(cli.DEFAULTS, hint="sharp", gasp="sized"), hs="full", state=st)
    assert "lacks symmetric smoothing" not in txt and "stem mode sss" in txt
    txt = advice.render(dict(cli.DEFAULTS, hint="natural", hint_mode="qsq", gasp="sized"), hs="full", state=st)
    assert "lacks symmetric smoothing" in txt
    txt = advice.render(dict(cli.DEFAULTS, hint="balanced", hint_mode="qsn", gasp="sized"), hs="full", state=st)
    assert "lacks symmetric smoothing" in txt                    # measured: 23-46% of pixels
    txt = advice.render(dict(cli.DEFAULTS, hint="", gasp="sized"), hs="full", state=st)
    assert "lacks symmetric smoothing" not in txt and "gasp only matters" in txt
    txt = advice.render(dict(cli.DEFAULTS, gasp="smooth"), hs="slight", state=st)
    assert "only matters to FreeType when the bytecode runs" in txt
    # unknown rendering = GTK's default, automatic; the warning needs no settings.ini
    txt = advice.render(dict(cli.DEFAULTS, pixel_grid="16"), hs="slight",
                        state=dict(st, rendering="", gtk={}))
    assert "font-rendering is automatic" in txt and "already right" not in txt
    txt = advice.render(dict(cli.DEFAULTS, pixel_grid="16", hint="balanced"), hs="slight",
                        state=dict(auto, gtk={}))
    assert txt.count("font-rendering manual") == 1
    # manual rendering without gtk-4.0/settings.ini: GTK4's default is true
    txt = advice.render(dict(cli.DEFAULTS), hs="slight", state=dict(st, gtk={}))
    assert "does not exist" in txt and "gtk-hint-font-metrics=false" in txt
    txt = advice.render(dict(cli.DEFAULTS, pixel_grid="16"), hs="slight", state=dict(st, gtk={}))
    assert "does not exist" not in txt and "default (true) is already right" in txt
    txt = advice.render(dict(cli.DEFAULTS), hs="slight", state=dict(st, gtk={"gtk-4.0": None}))
    assert "now unset (true), set false" in txt
    txt = advice.render(dict(cli.DEFAULTS, pixel_grid="16"), hs="slight",
                        state=dict(st, gtk={"gtk-4.0": None}))
    assert "unset (true): already right" in txt


def test_probe_reads_gtk4_rendering(tmp_path, monkeypatch):
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune import advice
    d = tmp_path / ".config" / "gtk-4.0"
    d.mkdir(parents=True)
    (d / "settings.ini").write_text("[Settings]\ngtk-font-rendering=manual\n")
    monkeypatch.setattr(advice, "_gsettings", lambda k: "")
    assert advice.probe(tmp_path)["rendering"] == "manual"
    (d / "settings.ini").write_text("[Settings]\n")
    assert advice.probe(tmp_path)["rendering"] == "automatic"


def test_statics_help_and_fit_weight_dispatch():
    assert "--regular-wght" in run("statics", "--help").stdout
    assert "--ppem" in run("fit-weight", "--help").stdout


def test_statics_remove_overlaps(tmp_path):
    """Statics must not carry OVERLAP_SIMPLE flags: FreeType oversamples those glyphs."""
    import pytest
    from fontTools.ttLib import TTFont
    vf = Path("/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf")
    if not vf.exists():
        pytest.skip("needs a variable TTF")
    r = run("statics", "-o", str(tmp_path), "--family", "T", "--weights", "400", str(vf))
    assert r.returncode == 0, r.stderr
    out = TTFont(next(tmp_path.glob("*.ttf")))
    glyf = out["glyf"]
    assert not any(glyf[n].numberOfContours > 0 and glyf[n].flags[0] & 0x40
                   for n in out.getGlyphOrder())


def test_variable_fonts_skip_hint_and_grid(monkeypatch, capsys):
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune import prompts
    asked = []
    monkeypatch.setattr(prompts, "choice", lambda k, *a: asked.append(k) or a[-1])
    monkeypatch.setattr(prompts, "yesno", lambda k, *a: asked.append(k) or a[-1])
    monkeypatch.setattr(prompts, "hintstyle", lambda: "full")
    from fonttune.cli import DEFAULTS
    vf = {"trak": False, "gridable": False, "hintable": False, "variable": True}
    cfg = prompts.ask_config({**DEFAULTS, "hint": "natural"}, vf)
    assert "hint" not in asked and "pixel_grid" not in asked and cfg["hint"] == ""
    out = capsys.readouterr().out
    assert "[pixel_grid] skipped" in out and "[hint] skipped" in out
    asked.clear()
    prompts.ask_config(DEFAULTS, {**vf, "gridable": True, "hintable": True, "variable": False})
    assert "hint" in asked and "pixel_grid" in asked


def test_dev_toggle(tmp_path):
    env = {**clean_env(), "XDG_CONFIG_HOME": str(tmp_path)}
    r = lambda *a: subprocess.run([sys.executable, str(BIN), "dev", *a], capture_output=True,  # noqa: E731
                                  text=True, env=env)
    assert r().stdout.startswith("no local tree")
    assert r("set").stdout.startswith("local tree:")
    assert (tmp_path / "fonttune" / "dev").read_text().strip() == str(BIN.parent.parent)
    assert r("unset").stdout.startswith("no local tree") and not (tmp_path / "fonttune" / "dev").exists()
    assert r("on").stdout.startswith("local tree:")  # the old names still work
    assert r("off").stdout.startswith("no local tree")
    assert r("set", str(tmp_path)).returncode != 0  # not a fonttune tree
    assert r("set", str(BIN.parent.parent)).stdout.startswith("local tree:")


def test_pixel_grid_asked_before_even_spacing(monkeypatch, capsys):
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune import prompts
    from fonttune.cli import DEFAULTS
    answers = {"pixel_grid": "14", "even_spacing": "all"}
    asked = []
    monkeypatch.setattr(prompts, "choice", lambda k, *a: asked.append(k) or answers.get(k, a[-1]))
    monkeypatch.setattr(prompts, "yesno", lambda k, *a: a[-1])
    monkeypatch.setattr(prompts, "hintstyle", lambda: "slight")
    static = {"trak": False, "gridable": True, "hintable": True, "variable": False}
    cfg = prompts.ask_config(DEFAULTS, static)
    assert asked.index("pixel_grid") < asked.index("hint") and "even_spacing" not in asked
    assert cfg["pixel_grid"] == "14" and cfg["even_spacing"] == ""
    assert "[even_spacing] skipped" in capsys.readouterr().out
    answers["pixel_grid"], asked[:] = "off", []
    cfg = prompts.ask_config(DEFAULTS, static)
    assert asked.index("pixel_grid") < asked.index("even_spacing") and cfg["even_spacing"] == "all"
    # a profile default must not hide even_spacing on a variable font
    asked[:] = []
    cfg = prompts.ask_config({**DEFAULTS, "pixel_grid": "auto"}, {**static, "gridable": False,
                                                                  "variable": True})
    assert "even_spacing" in asked and cfg["pixel_grid"] == ""


def test_facts_skip_irrelevant_questions(tmp_path, monkeypatch, capsys):
    sys.path.insert(0, str(BIN.parent.parent))
    from fontTools.fontBuilder import FontBuilder

    from fonttune import prompts
    from fonttune.cli import DEFAULTS, facts

    def font(path, style, weight):
        fb = FontBuilder(1000, isTTF=True)
        fb.setupGlyphOrder([".notdef"])
        fb.setupCharacterMap({})
        fb.setupGlyf({".notdef": __import__("fontTools.pens.ttGlyphPen", fromlist=["x"])
                      .TTGlyphPen(None).glyph()})
        fb.setupHorizontalMetrics({".notdef": (500, 0)})
        fb.setupHorizontalHeader()
        fb.setupNameTable({"familyName": "T", "styleName": style})
        fb.setupOS2(usWeightClass=weight)
        fb.setupPost()
        fb.save(path)
        return str(path)

    ok = font(tmp_path / "ok.ttf", "Bold", 700)
    bad = font(tmp_path / "bad.ttf", "Bold", 600)
    assert facts([ok])["cff"] is False and facts([ok])["weights"] is False
    assert facts([ok, bad])["weights"] is True
    asked = []
    monkeypatch.setattr(prompts, "choice", lambda k, *a: asked.append(k) or a[-1])
    monkeypatch.setattr(prompts, "yesno", lambda k, *a: asked.append(k) or a[-1])
    monkeypatch.setattr(prompts, "hintstyle", lambda: "slight")
    prompts.ask_config(DEFAULTS, facts([ok]))
    out = capsys.readouterr().out
    assert "otf2ttf" not in asked and "weights" not in asked and "trak" not in asked
    assert "[otf2ttf] skipped" in out and "[weights] skipped" in out and "[trak] skipped" in out
    asked.clear()
    prompts.ask_config(DEFAULTS, facts([ok, bad]))
    assert "weights" in asked


def test_expose_alts(tmp_path, monkeypatch, capsys):
    sys.path.insert(0, str(BIN.parent.parent))
    from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    from fontTools.ttLib import TTFont

    from fonttune import prompts
    from fonttune.cli import DEFAULTS, facts

    names = [".notdef", "a", "aacute", "a.alt", "aacute.alt", "f", "t", "t.alt", "f_t",
             "f_t.alt", "zero", "zero.alt", "zero.cap", "zero.alt.cap", "zero.tf", "b", "b.ss01"]
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(names)
    fb.setupCharacterMap({0x61: "a", 0xE1: "aacute", 0x66: "f", 0x74: "t", 0x30: "zero",
                          0x62: "b"})
    fb.setupGlyf({n: TTGlyphPen(None).glyph() for n in names})
    fb.setupHorizontalMetrics({n: (600 if n == "zero.tf" else 500, 0) for n in names})
    fb.setupHorizontalHeader()
    fb.setupNameTable({"familyName": "T", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    path = tmp_path / "t.ttf"
    fb.save(str(path))
    font = TTFont(str(path))
    addOpenTypeFeaturesFromString(font, """
        feature aalt { feature ss01; sub a by a.alt; sub aacute by aacute.alt; sub t by t.alt;
            sub f_t by f_t.alt; sub zero by zero.alt; sub zero.cap by zero.alt;
            sub zero.tf by zero.alt; } aalt;
        feature liga { sub f t by f_t; } liga;
        feature case { sub zero by zero.cap; sub zero.alt by zero.alt.cap; } case;
        feature tnum { sub zero by zero.tf; } tnum;
        feature ss01 { sub b by b.ss01; } ss01;
        feature ccmp { sub b.ss01 by f t; } ccmp;
    """)
    font.save(str(path))

    assert facts([str(path)])["alts"] == ["a", "t", "0"]
    r = run("run", "--no-config", "--no-ask", "--alts", "--in-place", "--only", "alts", str(path))
    assert r.returncode == 0, r.stderr
    assert "cv01  a     2 glyph(s)  [aacute]" in r.stdout
    gsub = TTFont(str(path))["GSUB"].table
    subst = {}
    for fr in gsub.FeatureList.FeatureRecord:
        for i in fr.Feature.LookupListIndex:
            for st in gsub.LookupList.Lookup[i].SubTable:
                subst.setdefault(fr.FeatureTag, {}).update(getattr(st, "mapping", {}))
    assert subst["cv01"] == {"a": "a.alt", "aacute": "aacute.alt"}
    assert subst["cv02"] == {"t": "t.alt", "f_t": "f_t.alt"}
    # zero.cap gets the cap alternate; zero.tf is wider than zero.alt, so it is left alone
    assert subst["cv03"] == {"zero": "zero.alt", "zero.cap": "zero.alt.cap"}
    tags = [fr.FeatureTag for fr in gsub.FeatureList.FeatureRecord]
    assert tags == sorted(tags) and "ss01" in tags
    # cv lookups come last, after liga/case made their forms
    assert min(gsub.FeatureList.FeatureRecord[tags.index("cv01")].Feature.LookupListIndex) \
        > max(i for fr in gsub.FeatureList.FeatureRecord if fr.FeatureTag in ("liga", "case")
              for i in fr.Feature.LookupListIndex)

    asked = []
    monkeypatch.setattr(prompts, "choice", lambda k, *a: asked.append(k) or a[-1])
    monkeypatch.setattr(prompts, "yesno", lambda k, *a: asked.append(k) or a[-1])
    monkeypatch.setattr(prompts, "hintstyle", lambda: "slight")
    cfg = prompts.ask_config(DEFAULTS, {"trak": False, "gridable": True, "alts": ["a"]})
    assert "alts" in asked and cfg["alts"] is True
    asked.clear()
    prompts.ask_config(DEFAULTS, {"trak": False, "gridable": True, "alts": []})
    assert "alts" not in asked and "[alts] skipped" in capsys.readouterr().out


def test_darken_curve_hits_target_and_fades_out():
    import pytest
    font = "/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf"
    if not Path(font).is_file():
        pytest.skip("needs Adwaita Sans")
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune import darken
    from fonttune.ftrender import Renderer, system_path
    assert Path(system_path()).is_absolute()
    _, curve, gain = darken.fit(font, 16, 32, 0.025)
    assert darken.check(curve) == ""
    assert 0.01 < gain < 0.04
    [(_, gains, lost)] = darken.report([font], curve, [16, 32])
    assert abs(gains[1]) < 0.005 and lost == []
    assert darken.check([500, 400, 400, 300, 1667, 275, 2333, 0]) == "x must increase"
    assert darken.check([500, 400, 600, 100, 1667, 275, 2333, 0]) == "y must not increase"
    assert darken.check([500, 400, 600, 200, 1667, 100, 2333, 0]) == "a segment is steeper than -1"
    r = Renderer()
    assert r.version() != "" and r.ink(font, 16) > 0


def test_darken_curve_reaches_cff_at_every_hint_style_truetype_only_at_slight():
    """The premise of the darkening texts, on the system FreeType."""
    ttf = "/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf"
    cff = "/usr/share/fonts/gsfonts/C059-Roman.otf"
    if not (Path(ttf).is_file() and Path(cff).is_file()):
        pytest.skip("needs Adwaita Sans and C059")
    pytest.importorskip("freetype")
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune import darken
    stock = [500, 400, 1000, 275, 1667, 275, 2333, 0]
    with darken.renderer(None) as off, darken.renderer(stock) as on:
        for mode in ("slight", "full", "none"):
            assert on.ink(cff, 15, mode=mode) > 1.05 * off.ink(cff, 15, mode=mode), mode
            gain = on.ink(ttf, 15, mode=mode) / off.ink(ttf, 15, mode=mode) - 1
            assert gain > 0.05 if mode == "slight" else gain == 0, mode


def test_darkening_texts_tell_cff_apart_from_truetype(monkeypatch, capsys):
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune import advice, darken, prompts, report
    from fonttune.cli import DEFAULTS
    anywhere, kept = "CFF fonts under every hint style", "CFF ones are still darkened"
    seen = {}

    def choice(k, title, opts, default):
        seen[k] = title
        return default

    def yesno(k, title, default):
        seen[k] = title
        return True if k == "nohint" else default
    monkeypatch.setattr(prompts, "choice", choice)
    monkeypatch.setattr(prompts, "yesno", yesno)
    monkeypatch.setattr(prompts, "hintstyle", lambda: "medium")
    prompts.ask_config(DEFAULTS, {"trak": False, "gridable": True, "hintable": False, "variable": True,
                                  "freetype": True, "fontbakery": False,
                                  "slight_xheight": ("Inter-Regular.ttf", 14.6667, -0.002, -0.032)})
    notes = " ".join(capsys.readouterr().out.split())
    state = {"firefox": {}, "chromium_flag_files": [], "gtk": {}, "rendering": "automatic"}
    text = advice.render({**DEFAULTS, "nohint": True, "darken": "2.5"}, hs="medium", state=state)
    for where, got, want in (("hint style note", notes, anywhere), ("nohint note", notes, kept),
                             ("darken question", seen["darken"], anywhere),
                             ("nohint question", seen["nohint"], kept),
                             ("report note", report.NOHINT_DARKEN, kept),
                             ("advice, hint style", text, anywhere), ("advice, nohint", text, kept),
                             ("darken --help", darken.__doc__, anywhere)):
        assert want in " ".join(got.split()), where


def test_darken_cli(tmp_path):
    import pytest
    font = "/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf"
    if not Path(font).is_file():
        pytest.skip("needs Adwaita Sans")
    r = run("darken", "--ppem", "16", "--quiet", font)
    assert r.returncode == 0 and "autofitter:darkening-parameters=" in r.stdout
    r = run("darken", "--ppem", "16", font)
    assert "CFF fonts not at all" in " ".join(r.stdout.split()), r.stdout
    junk = tmp_path / "junk.ttf"
    junk.write_bytes(b"not a font")
    bitmap = next(Path("/usr/share/fonts/misc").glob("*.pcf.gz"), None)
    for args in (["--ppem", "nan", font], ["--zero-at", "inf", font], [str(tmp_path / "no.ttf")],
                 ["--quiet", "--ppem", "16", font, str(junk)], ["--ppem", "6000", font],
                 ["--ppem", "0.5", font], *([[str(bitmap)]] if bitmap else [])):
        r = run("darken", *args)
        assert r.returncode == 2 and "error:" in r.stderr and "Traceback" not in r.stderr, args


def test_hintslight_ignores_bytecode_and_gasp(tmp_path, monkeypatch):
    """System FreeType: ttfautohint and gasp change no pixel under hintslight; at full
    the bytecode runs, and on 2.15 gasp 'sized' changes a balanced (qsq) font but
    not a sharp (sss) one."""
    import shutil

    import pytest
    src = Path("/usr/share/fonts/noto/NotoSans-Regular.ttf")
    if not src.is_file() or not shutil.which("ttfautohint"):
        pytest.skip("needs Noto Sans and ttfautohint")
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune.ftrender import Renderer
    plain, hinted, sized = (tmp_path / n for n in ("plain.ttf", "hinted.ttf", "sized.ttf"))
    subprocess.run(["ttfautohint", "--dehint", str(src), str(plain)], check=True)
    shutil.copy(plain, hinted)
    steps = BIN.parent.parent / "fonttune" / "steps"
    subprocess.run([sys.executable, "-I", str(steps / "hint.py"), "balanced", str(hinted)], check=True)
    shutil.copy(hinted, sized)
    subprocess.run([sys.executable, "-I", str(steps / "set_gasp.py"), "sized", str(sized)], check=True)
    monkeypatch.setenv("FREETYPE_PROPERTIES", "truetype:interpreter-version=40")
    r = Renderer()
    try:
        def bitmaps(f, mode):
            return [d for _, _, _, d in r.glyphs(str(f), 16, mode=mode)]
        assert bitmaps(plain, "slight") == bitmaps(hinted, "slight") == bitmaps(sized, "slight")
        assert bitmaps(plain, "full") != bitmaps(hinted, "full")      # the bytecode does run at full
        if tuple(map(int, r.version().split("."))) < (2, 15):
            pytest.skip(f"FreeType {r.version()}: gasp reaches the bytecode from 2.15 on")
        assert bitmaps(hinted, "full") != bitmaps(sized, "full")
        # ...only when the 2nd and 3rd stem-mode letters differ: sharp (sss) is unchanged
        sharp, sharp_sized = tmp_path / "sharp.ttf", tmp_path / "sharp-sized.ttf"
        shutil.copy(plain, sharp)
        subprocess.run([sys.executable, "-I", str(steps / "hint.py"), "sharp", str(sharp)], check=True)
        shutil.copy(sharp, sharp_sized)
        subprocess.run([sys.executable, "-I", str(steps / "set_gasp.py"), "sized", str(sharp_sized)],
                       check=True)
        assert bitmaps(sharp, "full") == bitmaps(sharp_sized, "full")
    finally:
        r.close()


def test_xheight_snaps_under_hintslight(tmp_path):
    import pytest
    font = "/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf"
    if not Path(font).is_file():
        pytest.skip("needs Adwaita Sans")
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune import xheight
    rows = xheight.table(font, [12, 13.33, 16, 17.33])
    for ppem, exact, hinted, dx, _ in rows:
        assert hinted == round(hinted) and abs(hinted - exact) < 1   # the autofitter rounds it
        assert abs(dx - (hinted / exact - 1)) < 1e-9
    # x-height 1118/2048 em: 8.73 px at 16 ppem -> 9, 7.28 px at 13.33 -> 7
    assert [round(r[1], 2) for r in rows][1:3] == [7.28, 8.73]
    assert [r[2] for r in rows][1:3] == [7.0, 9.0]
    # opsz = pt without text scaling: 30 ppem at scale 1.25 is 18 pt (opsz 14-32 here)
    from fonttune.ftrender import Renderer
    [(_, exact, *_)] = xheight.table(font, [30], scale=1.25)
    with Renderer() as rr:
        at = {o: rr.extent(font, 30, "x", "none", {"opsz": o})[0] for o in (18, 22.5, 30)}
    assert exact == at[18] and len(set(at.values())) == 3
    env = desktop(tmp_path)                                  # scale 1: 12 pt = 16 ppem
    r = run("xheight", "--pt", "11,12", font, env=env)
    assert r.returncode == 0 and "clean sizes:" in r.stdout and "+3.0%" in r.stdout
    for args in (["--pt", "x"], ["--pt", "nan"], ["--pt", "inf"], ["--pt", ""], ["--pt", "0.5,12"], ["--pt", "8000"], ["--tolerance", "nan"]):
        r = run("xheight", *args, font, env=env)
        assert r.returncode == 2 and "Traceback" not in r.stderr, args
    junk = tmp_path / "junk.ttf"
    junk.write_bytes(b"not a font")
    r = run("xheight", font, str(junk), env=env)
    assert r.returncode == 2 and "cannot read" in r.stderr and "Traceback" not in r.stderr
    r = run("xheight", "--mode", "full", "--pt", "12", font, env=env)   # Adwaita Sans: no fpgm
    assert r.returncode == 1 and "no bytecode" in r.stdout and "hintmedium" in r.stdout



def test_check_flags_measured_problems(tmp_path):
    """check: overlap flags, hinted VF, gasp without symmetric smoothing; a clean
    static passes. The overlap flag alone must also change the rendering."""
    import shutil

    import pytest
    from fontTools.ttLib import TTFont, newTable
    from fontTools.varLib.instancer import OverlapMode, instantiateVariableFont
    vf = Path("/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf")
    if not vf.exists():
        pytest.skip("needs Adwaita Sans")
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune.check import check
    from fonttune.ftrender import Renderer
    clean, flagged = tmp_path / "clean.ttf", tmp_path / "flagged.ttf"
    instantiateVariableFont(TTFont(vf), {"wght": 400, "opsz": 14},
                            overlap=OverlapMode.REMOVE).save(clean)
    instantiateVariableFont(TTFont(vf), {"wght": 400, "opsz": 14},
                            overlap=OverlapMode.KEEP_AND_SET_FLAGS).save(flagged)
    assert check(str(clean)) == []
    assert [c for c, _ in check(str(flagged))] == ["overlap"]
    # same outlines, only the flag: FreeType's oversampling changes pixels
    only_flag = tmp_path / "onlyflag.ttf"
    f = TTFont(clean)
    for n in f.getGlyphOrder():
        g = f["glyf"][n]
        if not g.isComposite() and g.numberOfContours > 0:
            g.flags[0] |= 0x40
    f.save(only_flag)
    with Renderer() as r:
        a = b"".join(d for *_, d in r.glyphs(str(clean), 16))
        b = b"".join(d for *_, d in r.glyphs(str(only_flag), 16))
    assert len(a) == len(b) and sum(x != y for x, y in zip(a, b)) > 0.2 * len(a)   # measured 35%
    from fonttune.check import overlap_glyphs
    assert [c for c, _ in check(str(only_flag))] == ["overlap"]
    of = TTFont(only_flag)
    composites = [n for n in overlap_glyphs(of) if of["glyf"][n].isComposite()]
    assert composites          # unflagged composites of flagged parts are oversampled too
    # the component flag alone, on one composite: it and composites built on it
    f = TTFont(clean)
    comp = next(n for n in f.getGlyphOrder() if f["glyf"][n].isComposite())
    f["glyf"][comp].components[0].flags |= 0x0400
    assert comp in overlap_glyphs(f) and len(overlap_glyphs(f)) < len(composites)
    # bytecode in a static font is fine; no family name is not
    f = TTFont(clean)
    from fontTools.ttLib.tables import ttProgram
    f["fpgm"] = newTable("fpgm")
    f["fpgm"].program = ttProgram.Program()
    f["fpgm"].program.fromBytecode(b"")
    hinted_static = tmp_path / "hinted-static.ttf"
    f.save(hinted_static)
    assert check(str(hinted_static)) == []
    f["name"].removeNames(nameID=1)
    f["name"].removeNames(nameID=16)
    f.save(hinted_static)
    assert [c for c, _ in check(str(hinted_static))] == ["names"]
    # hinted VF and gasp without symmetric smoothing
    hvf = tmp_path / "hvf.ttf"
    t = TTFont(vf)
    t["prep"] = newTable("prep")
    t["prep"].program = ttProgram.Program()
    t["prep"].program.fromBytecode(b"")
    t["fpgm"] = newTable("fpgm")
    t["fpgm"].program = ttProgram.Program()
    t["fpgm"].program.fromBytecode(b"")
    t["gasp"] = newTable("gasp")
    t["gasp"].version, t["gasp"].gaspRange = 0, {8: 2, 16: 1, 0xFFFF: 3}
    t.save(hvf)
    assert [c for c, _ in check(str(hvf))] == ["vf-hints"]     # gasp: not a ttfautohint font
    t["name"].setName("Version 1.0; ttfautohint (v1.8.4)", 5, 3, 1, 0x409)
    t.save(hvf)
    msg = dict(check(str(hvf)))["gasp"]
    assert "0-8 ppem, 9-16 ppem, 17+ ppem" in msg
    t["gasp"].version, t["gasp"].gaspRange = 1, {20: 0xF, 0xFFFF: 0x3}   # only above 20 px:
    t.save(hvf)                                     # still moves Noto Sans pixels at 21-48 px
    assert "21+ ppem" in dict(check(str(hvf)))["gasp"]
    t["gasp"].gaspRange = {0xFFFF: 0xF}
    t.save(hvf)
    assert "gasp" not in dict(check(str(hvf)))
    # blank typographic family falls back to nameID 1
    t["name"].setName(" ", 16, 3, 1, 0x409)
    t.save(hvf)
    assert "names" not in dict(check(str(hvf)))

    # CLI: exit status and usage errors
    assert run("check", str(clean)).returncode == 0
    r = run("check", str(clean), str(flagged))
    assert r.returncode == 1 and "[overlap]" in r.stdout and "clean.ttf: ok" in r.stdout
    assert run("check", str(tmp_path / "missing.ttf")).returncode == 2
    broken = tmp_path / "broken.ttf"
    broken.write_bytes(b"\0\1\0\0garbage")
    r = run("check", str(broken), str(clean))
    assert r.returncode == 2 and "broken.ttf: cannot read (" in r.stdout and "clean.ttf: ok" in r.stdout
    if not shutil.which("fontbakery"):
        r = run("check", "--fontbakery", str(clean))
        assert r.returncode == 2 and "not installed" in r.stderr
    # collections are checked face by face
    from fontTools.ttLib import TTCollection
    ttc = TTCollection()
    ttc.fonts = [TTFont(clean), TTFont(flagged)]
    ttc.save(tmp_path / "pair.ttc")
    r = run("check", str(tmp_path / "pair.ttc"))
    assert r.returncode == 1 and "pair.ttc#0: ok" in r.stdout and "pair.ttc#1: 1 warning" in r.stdout
    # a failing fontbakery makes the status 1
    fb = tmp_path / "fb" / "fontbakery"
    fb.parent.mkdir()
    fb.write_text("#!/bin/sh\nexit 3\n")
    fb.chmod(0o755)
    r = run("check", "--fontbakery", str(clean), env={**clean_env(), "PATH": str(fb.parent)})
    assert r.returncode == 1 and "clean.ttf: ok" in r.stdout


def test_report_questions(monkeypatch, capsys):
    """check, xheight and darken are asked after gasp, explained, and skipped
    when the measurement cannot run."""
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune import prompts
    from fonttune.cli import DEFAULTS
    asked, answers = {}, {"check": "basic", "xheight": True, "darken": "2.5"}

    def choice(k, title, opts, default):
        asked[k] = (title, [v for v, _ in opts])
        return answers.get(k, default)

    def yesno(k, title, default):
        asked[k] = (title, None)
        return answers.get(k, default)
    monkeypatch.setattr(prompts, "choice", choice)
    monkeypatch.setattr(prompts, "yesno", yesno)
    monkeypatch.setattr(prompts, "hintstyle", lambda: "medium")
    static = {"trak": False, "gridable": True, "hintable": True, "variable": False}
    cfg = prompts.ask_config({**DEFAULTS, "hint": "balanced"},
                             {**static, "freetype": True, "fontbakery": False})
    assert (cfg["check"], cfg["xheight"], cfg["darken"]) == ("basic", True, "2.5")
    assert list(asked)[-3:] == ["check", "xheight", "darken"]
    assert "fontbakery" not in asked["check"][1] and "30-42%" in asked["check"][0]
    assert "the font's bytecode" in asked["xheight"][0]
    assert "stem darkening reaches TrueType fonts only under hintslight" in capsys.readouterr().out
    asked.clear()
    cfg = prompts.ask_config({**DEFAULTS, "xheight": True, "darken": "5"},
                             {**static, "freetype": False, "fontbakery": True})
    assert "fontbakery" in asked["check"][1] and "xheight" not in asked and "darken" not in asked
    assert cfg["xheight"] is False and cfg["darken"] == ""
    out = capsys.readouterr().out
    assert "[xheight] skipped" in out and "[darken] skipped" in out


def test_run_prints_reports(tmp_path):
    font = "/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf"
    if not Path(font).is_file():
        pytest.skip("needs Adwaita Sans")
    pytest.importorskip("freetype")
    env = desktop(tmp_path)
    r = run("run", "--no-ask", "--no-config", "--check", "basic", "--xheight", "--darken", "2.5",
            "-o", str(tmp_path / "out"), font, env=env)
    assert r.returncode == 0, r.stderr
    assert "reports after the steps: check, xheight, darken" in r.stdout
    for part in ("══ fonttune check ══", "══ fonttune xheight (slight) ══", "clean sizes:",
                 "══ fonttune darken ══", "FREETYPE_PROPERTIES="):
        assert part in r.stdout, part
    for args, why in ((["--darken", "30"], "darken is the ink gain"),
                      (["--darken", "x"], "darken is the ink gain"),
                      (["--check", "full"], "check must be")):
        r = run("run", "--no-ask", "--no-config", "--dry-run", *args, "-o", str(tmp_path / "o"),
                font, env=env)
        assert r.returncode != 0 and why in r.stderr, args


def test_report_picks_regular_and_survives_failures(tmp_path, capsys):
    sys.path.insert(0, str(BIN.parent.parent))
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    from fonttune import report

    def font(name, weight, italic=False):
        fb = FontBuilder(1000, isTTF=True)
        fb.setupGlyphOrder([".notdef"])
        fb.setupCharacterMap({})
        fb.setupGlyf({".notdef": TTGlyphPen(None).glyph()})
        fb.setupHorizontalMetrics({".notdef": (500, 0)})
        fb.setupHorizontalHeader()
        fb.setupNameTable({"familyName": "T", "styleName": name})
        fb.setupOS2(usWeightClass=weight, fsSelection=1 if italic else 0x40)
        fb.setupPost(italicAngle=-10 if italic else 0)
        fb.save(tmp_path / f"{name}.ttf")
        return str(tmp_path / f"{name}.ttf")

    fonts = [font("Bold", 700), font("Italic", 400, True), font("Light", 300)]
    junk = tmp_path / "junk.ttf"
    junk.write_bytes(b"not a font")
    assert report.regular([str(junk), *fonts]).endswith("Light.ttf")
    report._call("missing", "no_such_module", [])
    assert "no_such_module skipped" in capsys.readouterr().out


def test_ask_opsz(tmp_path):
    vf = "/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf"   # opsz 14-32
    if not Path(vf).is_file():
        pytest.skip("needs Adwaita Sans")
    from fontTools.ttLib import TTFont
    ax = next(a for a in TTFont(vf)["fvar"].axes if a.axisTag == "opsz")
    env = desktop(tmp_path, "Adwaita Sans 11")
    out = tmp_path / "answer"

    def ask(answers, font=vf):
        return subprocess.run([sys.executable, str(BIN), "ask", "opsz", font, "--out", str(out)],
                              input=answers, capture_output=True, text=True, env=env)
    r = ask("\n")
    assert r.returncode == 0 and out.read_text() == "auto\n"
    text = " ".join(r.stdout.split())
    assert f"11 pt now, cut at {ax.minValue:g}" in text and "STATIC_OPSZ" in text
    r = ask("custom\n40\n20\n")
    assert out.read_text() == "20\n" and f"between {ax.minValue:g} and {ax.maxValue:g}" in r.stdout
    ask("2\n")
    assert out.read_text() == f"{ax.defaultValue:g}\n"
    static = tmp_path / "static.ttf"
    t = TTFont(vf)
    from fontTools.varLib.instancer import instantiateVariableFont
    instantiateVariableFont(t, {a.axisTag: None for a in t["fvar"].axes}, inplace=True)
    t.save(static)
    r = ask("\n", str(static))
    assert r.returncode == 2 and "no opsz axis" in r.stderr


def _with_trak(src, dst, values):
    """Copy src to dst with an Apple trak table whose normal track is `values` {pt: units}."""
    from fontTools.ttLib import TTFont, newTable
    from fontTools.ttLib.tables._t_r_a_k import TrackData, TrackTableEntry
    f = TTFont(src)
    t = newTable("trak")
    t.version, t.format = 1.0, 0
    t.horizData = TrackData({0.0: TrackTableEntry({float(k): v for k, v in values.items()},
                                                  nameIndex=256)})
    t.vertData = TrackData()
    f["trak"] = t
    f.save(dst)
    return str(dst)


def test_trak_bake_shifts_every_instance_of_a_variable_font(tmp_path):
    """HVAR deltas add to hmtx, so a constant added there reaches every instance."""
    from fontTools.ttLib import TTFont
    from fontTools.varLib.instancer import instantiateVariableFont
    src = "/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf"
    if not Path(src).is_file() or "HVAR" not in TTFont(src, lazy=True):
        pytest.skip("needs Adwaita Sans (variable, with HVAR)")
    before = _with_trak(src, tmp_path / "before.ttf", {12: 0, 14: -22})
    after = tmp_path / "after.ttf"
    after.write_bytes(Path(before).read_bytes())
    r = subprocess.run([sys.executable, str(BIN.parent.parent / "fonttune" / "steps" / "strip_trak.py"),
                        "--bake", "14", str(after)], capture_output=True, text=True)
    assert r.returncode == 0 and "baked -22 units/glyph" in r.stdout, r.stdout
    assert "trak" not in TTFont(after)
    for wght in (400, 700):
        a, b = (instantiateVariableFont(TTFont(p), {"wght": wght})["hmtx"] for p in (before, after))
        assert a["H"][0] - 22 == b["H"][0] and a["o"][0] - 22 == b["o"][0], wght


def test_parse_font_and_usage_pt(monkeypatch):
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune import system
    assert system.parse_font("'SF Pro 14 @opsz=17'") == ("SF Pro", 14.0)
    assert system.parse_font("'Adwaita Sans Bold 11'") == ("Adwaita Sans", 11.0)
    assert system.parse_font("'Noto Sans, Bold 10.5'") == ("Noto Sans", 10.5)
    assert system.parse_font("") is None and system.parse_font("'Inter'") is None
    sizes = [("Inter", 11.0, "interface font"), ("SF Pro", 17.5, "document font")]
    assert system.usage_pt("sf pro", sizes)[0] == 17.5
    assert system.usage_pt("SF Pro Text", sizes) == (17.5, "document font 'SF Pro'")
    assert system.usage_pt("SF Pros", sizes)[1].startswith("interface size")  # not a prefix word
    monkeypatch.setattr(system, "_gsettings", lambda k: {
        "font-name": "'Inter 11'", "document-font-name": "'SF Pro 14 @opsz=17'",
        "monospace-font-name": "''", "text-scaling-factor": "1.25"}.get(k, ""))
    assert system.usage_sizes() == [("Inter", 13.75, "interface font"),
                                    ("SF Pro", 17.5, "document font")]


def test_trak_usage_bakes_each_family_at_its_gnome_size(tmp_path):
    from fontTools.ttLib import TTFont
    src = "/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf"
    if not Path(src).is_file():
        pytest.skip("needs Adwaita Sans")
    font = _with_trak(src, tmp_path / "AdwaitaSans-Regular.ttf", {12: 0, 14: -22})
    d = tmp_path / "bin"
    d.mkdir()
    (d / "gsettings").write_text("#!/bin/sh\ncase \"$3\" in font-name) echo \"'Inter 11'\";; "
                                 "document-font-name) echo \"'Adwaita Sans 14'\";; "
                                 "text-scaling-factor) echo 1.0;; esac\n")
    (d / "gsettings").chmod(0o755)
    env = {**clean_env(), "PATH": str(d)}
    r = run("run", "--no-ask", "--no-config", "--trak", "usage", "-o", str(tmp_path / "o"), font,
            env=env)
    assert r.returncode == 0, r.stderr
    assert "Adwaita Sans -> bake at 14 pt (document font 'Adwaita Sans')" in r.stdout
    assert "baked -22 units/glyph (14pt)" in r.stdout
    out = TTFont(tmp_path / "o" / "AdwaitaSans-Regular.ttf")
    assert "trak" not in out and out["hmtx"]["H"][0] == TTFont(src)["hmtx"]["H"][0] - 22
    r = run("run", "--no-ask", "--no-config", "--trak", "nope", "--dry-run", "-o",
            str(tmp_path / "o"), font, env=env)
    assert r.returncode != 0 and "auto, usage or a point size" in r.stderr


def test_trak_question_offers_usage_with_the_font_values(monkeypatch):
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune import prompts
    from fonttune.cli import DEFAULTS
    seen = {}

    def choice(k, title, opts, default):
        seen[k] = (title, dict(opts))
        return "usage" if k == "trak" else default
    monkeypatch.setattr(prompts, "choice", choice)
    monkeypatch.setattr(prompts, "yesno", lambda k, *a: a[-1])
    monkeypatch.setattr(prompts, "hintstyle", lambda: "slight")
    usage = [("SF Pro", 14.0, "document font 'SF Pro'", -22, 2048, [(12, 0), (14, -22)])]
    cfg = prompts.ask_config(DEFAULTS, {"trak": True, "trak_usage": usage, "gridable": False,
                                        "hintable": False, "variable": True})
    title, opts = seen["trak"]
    assert cfg["trak"] == "usage"
    assert "SF Pro at 14 pt (document font 'SF Pro'): -22 units/glyph (-1.07% of the em)" \
        in opts["usage"]
    assert "12 pt +0, 14 pt -22 units/glyph (2048 units per em)" in title


def test_nohint_question_config_and_snippet(tmp_path, monkeypatch, capsys):
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune import advice, prompts
    from fonttune.cli import DEFAULTS
    seen, pick = {}, {"hint": "nohint"}

    def yesno(k, title, default):
        seen[k] = title
        return True if k == "nohint" else default

    def choice(k, title, opts, default):
        seen[k] = (title, dict(opts))
        return pick.get(k, default)
    monkeypatch.setattr(prompts, "choice", choice)
    monkeypatch.setattr(prompts, "yesno", yesno)
    monkeypatch.setattr(prompts, "hintstyle", lambda: "slight")
    fx = {"trak": False, "gridable": True, "hintable": True, "variable": False,
          "slight_xheight": ("Inter-Regular.ttf", 14.6667, -0.002, -0.032)}
    # static fonts: nohint is one answer of the hint question, not a question of its own
    cfg = prompts.ask_config(DEFAULTS, fx)
    assert (cfg["hint"], cfg["nohint"]) == ("", True) and "nohint" not in seen
    assert "Inter-Regular.ttf at 14.67 ppem now by x-height -0.2%, lowercase/capitals -3.2%" \
        in seen["hint"][1]["nohint"]
    assert "lowercase against capitals -3.2%" in capsys.readouterr().out  # details once picked
    pick["hint"] = "natural"
    cfg = prompts.ask_config({**DEFAULTS, "nohint": True}, fx)
    assert (cfg["hint"], cfg["nohint"]) == ("natural", False)
    # variable fonts: no hint question, so nohint is asked on its own
    seen.clear()
    cfg = prompts.ask_config(DEFAULTS, {**fx, "hintable": False, "variable": True})
    assert cfg["nohint"] is True and "Inter-Regular.ttf at the size GNOME uses it (14.67 ppem now): " \
        "x-height -0.2%, lowercase against capitals -3.2%" in seen["nohint"]
    seen.clear()
    cfg = prompts.ask_config({**DEFAULTS, "hint": "natural", "nohint": True}, fx, skip={"hint"})
    assert "nohint" not in seen and cfg["nohint"] is False
    assert "[nohint] skipped: hint is 'natural'" in capsys.readouterr().out
    cfg = prompts.ask_config({**DEFAULTS, "hint": "natural", "nohint": True}, fx, skip={"nohint"})
    assert "[hint] skipped: nohint is set" in capsys.readouterr().out and cfg["hint"] == ""
    prompts.ask_config({**DEFAULTS, "nohint": True}, {**fx, "freetype": True}, skip={"nohint"})
    assert "nohint is on: with its snippet enabled" in capsys.readouterr().out
    state = {"firefox": {}, "chromium_flag_files": [], "gtk": {}, "rendering": "automatic"}
    text = advice.render({**DEFAULTS, "nohint": True, "darken": "2.5"}, hs="slight", state=state)
    assert "hintnone snippet" in text and "81-<package>-nohint.conf /etc/fonts/conf.d/" in text
    assert "the curve does not reach the TrueType ones" in text

    out = tmp_path / "c.toml"
    env = {**clean_env(), "FONTTUNE_NOHINT": "true"}
    r = run("configure", "--no-config", "--save-to", str(out), str(BIN), env=env)
    assert r.returncode == 0 and "nohint = true" in out.read_text()
    r = run("run", "--no-config", "--nohint", "--hint", "light", "--dry-run", "-o",
            str(tmp_path / "o"), str(BIN))
    assert r.returncode != 0 and "nohint and hint exclude each other" in r.stderr


def test_hintconf_none_covers_variable_and_unhinted_fonts(tmp_path):
    from fontTools.ttLib import TTFont
    vf = "/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf"
    if not Path(vf).is_file() or "fvar" not in TTFont(vf, lazy=True):
        pytest.skip("needs Adwaita Sans (variable)")
    c = tmp_path / "81.conf"
    r = run("hintconf", "--style", "none", "--name", "pkg", "-o", str(c), vf)
    assert r.returncode == 0 and "(hintnone)" in r.stdout
    t = c.read_text()
    assert "<string>Adwaita Sans</string>" in t and "<const>hintnone</const>" in t
    assert "prgname" not in t and "autohint" not in t and "Generated by pkg" in t
    assert "CFF ones are still darkened" in " ".join(t.split())
    import xml.etree.ElementTree as ET
    assert len(ET.fromstring(t.encode()).findall("match")) == 1    # well-formed XML
    r = run("hintconf", "-o", str(tmp_path / "80.conf"), vf)   # medium: VFs are left out
    assert r.returncode == 0 and "Adwaita Sans" not in (tmp_path / "80.conf").read_text()
    # fontconfig applies it: the family comes back with hintstyle 0 over a slight default
    import shutil
    if shutil.which("fc-match"):
        xdg = tmp_path / "xdg" / "fontconfig"
        xdg.mkdir(parents=True)
        (xdg / "fonts.conf").write_text(t)
        env = {**clean_env(), "XDG_CONFIG_HOME": str(tmp_path / "xdg")}
        r = subprocess.run(["fc-match", "-f", "%{hintstyle}", "Adwaita Sans"],
                           capture_output=True, text=True, env=env)
        assert r.stdout == "0", r.stdout


def test_xheight_suggests_a_near_size_or_nohint(tmp_path):
    font = "/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf"
    if not Path(font).is_file():
        pytest.skip("needs Adwaita Sans")
    pytest.importorskip("freetype")
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune.xheight import advise
    assert "12.5 pt is clean, 0.5 pt away" in advise(12, [12.5, 14], 0.03, 0.0)
    assert "nohint" in advise(11, [12.5], -0.002, -0.032) and "x/H" not in advise(11, [], 0.1, float("nan"))
    # no clean size near: say which size nearby comes closest, and where the clean one is
    near = [(10.5, 0.047, -0.03), (11, -0.002, -0.032), (11.5, 0.075, -0.001)]
    out = advise(11, [12.5], -0.002, -0.032, near=near)
    assert "stay at 11 pt" in out and "12.5 pt, 1.5 pt away" in out and "nohint" in out, out
    out = advise(11, [], 0.05, -0.04, near=[(10.5, 0.01, -0.02), (11, 0.05, -0.04)])
    assert "10.5 pt comes closest" in out and "+1.0%" in out and "-2.0%" in out, out
    # equal as printed: the size in use wins
    out = advise(11, [], 0.0, -0.032, near=[(10.5, 0.032, 0.0), (11, 0.0, -0.032)])
    assert "stay at 11 pt" in out, out
    # both changes count: 10.8 pt has the smaller worst one, 11 pt the smaller two together
    out = advise(11, [], -0.002, -0.032, near=[(10.8, 0.018, -0.030), (11, -0.002, -0.032)])
    assert "stay at 11 pt" in out, out
    # sizes near the one in use are tried every 0.1 pt, not only those listed:
    # Adwaita Sans is clean from 12.2 pt
    r = run("xheight", "--pt", "12", font, env=desktop(tmp_path, "Adwaita Sans 12"))
    assert r.returncode == 0 and "12.2 pt is clean, 0.2 pt away" in r.stdout, r.stdout
    # Adwaita Sans: 12 pt +3.0% (not clean), 12.5 pt clean; 11 pt -3.2% x/H, nothing clean near
    r = run("xheight", "--pt", "12,12.5", font, env=desktop(tmp_path, "Adwaita Sans 12"))
    assert r.returncode == 0 and "12.2 pt is clean, 0.2 pt away" in r.stdout, r.stdout
    r = run("xheight", "--pt", "12.5", font, env=desktop(tmp_path, "Adwaita Sans 11"))
    out = " ".join(r.stdout.split())
    assert "at the size it is used at (11 pt)" in out and "hintconf --style none" in out, out
    r = run("xheight", "--pt", "12.5", font, env=desktop(tmp_path, "Adwaita Sans 12.5"))
    assert "interface size" not in r.stdout                      # clean: nothing to suggest


def test_xheight_marks_the_size_the_family_is_used_at(tmp_path):
    font = "/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf"
    if not Path(font).is_file():
        pytest.skip("needs Adwaita Sans")
    pytest.importorskip("freetype")
    d = tmp_path / "bin"
    d.mkdir()
    (d / "gsettings").write_text("#!/bin/sh\ncase \"$3\" in font-name) echo \"'Inter 11'\";; "
                                 "monospace-font-name) echo \"'Adwaita Sans 12.5'\";; "
                                 "text-scaling-factor) echo 1.0;; esac\n")
    (d / "gsettings").chmod(0o755)
    r = run("xheight", "--pt", "11,12.5", font, env={**clean_env(), "PATH": str(d)})
    assert "used at 12.5 pt = 16.6667 ppem: monospace font 'Adwaita Sans'" in r.stdout, r.stdout
    assert "12.5  16.67" in r.stdout and "clean <- now" in r.stdout
    assert "nohint" not in r.stdout                    # its own size is clean


def test_monospace_fonts_are_not_offered_even_spacing(tmp_path, monkeypatch, capsys):
    """Kerning between pairs would break the columns of a monospace."""
    sys.path.insert(0, str(BIN.parent.parent))
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    from fonttune import prompts
    from fonttune.cli import DEFAULTS, facts

    def font(path, fixed):
        fb = FontBuilder(1000, isTTF=True)
        fb.setupGlyphOrder([".notdef"])
        fb.setupCharacterMap({})
        fb.setupGlyf({".notdef": TTGlyphPen(None).glyph()})
        fb.setupHorizontalMetrics({".notdef": (500, 0)})
        fb.setupHorizontalHeader()
        fb.setupNameTable({"familyName": "T", "styleName": "Regular"})
        fb.setupOS2(usWeightClass=400)
        fb.setupPost(isFixedPitch=fixed)
        fb.save(path)
        return str(path)

    mono, prop = font(tmp_path / "mono.ttf", 1), font(tmp_path / "prop.ttf", 0)
    assert facts([mono])["mono"] and not facts([prop])["mono"] and not facts([mono, prop])["mono"]
    asked = []
    monkeypatch.setattr(prompts, "choice", lambda k, *a: asked.append(k) or a[-1])
    monkeypatch.setattr(prompts, "yesno", lambda k, *a: asked.append(k) or a[-1])
    monkeypatch.setattr(prompts, "hintstyle", lambda: "slight")
    cfg = prompts.ask_config({**DEFAULTS, "even_spacing": "all"}, facts([mono]))
    assert "even_spacing" not in asked and cfg["even_spacing"] == ""
    assert "[even_spacing] skipped" in capsys.readouterr().out
    prompts.ask_config(DEFAULTS, facts([prop]))
    assert "even_spacing" in asked


def alts_font(path):
    """`a` has an alternate only aalt reaches; liga makes aa, case makes a.cap, both with one."""
    from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    names = [".notdef", "a", "a.alt", "a.cap", "a.alt.cap", "a_a", "a_a.alt"]
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(names)
    fb.setupCharacterMap({0x61: "a"})
    fb.setupGlyf({n: TTGlyphPen(None).glyph() for n in names})
    fb.setupHorizontalMetrics({n: (500, 0) for n in names})
    fb.setupHorizontalHeader()
    fb.setupNameTable({"familyName": "T", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    addOpenTypeFeaturesFromString(fb.font, """
        feature aalt { sub a by a.alt; sub a.cap by a.alt; sub a_a by a_a.alt; } aalt;
        feature liga { sub a a by a_a; } liga;
        feature case { sub a by a.cap; sub a.alt by a.alt.cap; } case;
    """)
    fb.save(str(path))
    return path


@pytest.mark.parametrize("via", ["flag", "fonts.conf", "no-feature-cmap"])
def test_features_can_turn_on_what_alts_adds(tmp_path, via):
    hb = pytest.importorskip("uharfbuzz")
    from fontTools.ttLib import TTFont
    path = alts_font(tmp_path / "t.ttf")
    conf = tmp_path / "fonts.conf"
    conf.write_text('<fontconfig><match target="font"><test name="family"><string>T</string></test>'
                    '<edit name="fontfeatures"><string>cv01</string></edit></match></fontconfig>')
    spec = ["--features", "fonts.conf", "--fonts-conf", str(conf)] if via == "fonts.conf" \
        else ["--features", "cv01"] + (["--no-feature-cmap"] if via == "no-feature-cmap" else [])
    r = run("run", "--no-config", "--no-ask", "--alts", *spec, "-o", str(tmp_path / "o"), str(path))
    assert r.returncode == 0, r.stderr
    out = tmp_path / "o" / "t.ttf"
    encoded = "a" if via == "no-feature-cmap" else "a.alt"
    assert TTFont(out).getBestCmap()[0x61] == encoded, r.stdout + r.stderr
    font = hb.Font(hb.Face(hb.Blob.from_file_path(str(out))))
    order = TTFont(out).getGlyphOrder()

    def shape(text, features):
        buf = hb.Buffer()
        buf.add_str(text)
        buf.guess_segment_properties()
        hb.shape(font, buf, features)
        return [order[i.codepoint] for i in buf.glyph_infos]
    assert shape("a", {}) == ["a.alt"]
    assert shape("aa", {}) == ["a_a.alt"]
    assert shape("a", {"case": True}) == ["a.alt.cap"]


MAKE_FEATURES = Path(__file__).resolve().parent.parent / "fonttune" / "steps" / "make_features.py"


def make_features(*a):
    return subprocess.run([sys.executable, "-I", str(MAKE_FEATURES), *map(str, a)],
                          capture_output=True, text=True)


def features_font(path, fea, names=("a", "b", "c"), cmap=None):
    from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    order = [".notdef", *names, *(f"{n}.x" for n in names), *(f"{n}.y" for n in names)]
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap(cmap or {ord(n): n for n in names})
    fb.setupGlyf({n: TTGlyphPen(None).glyph() for n in order})
    fb.setupHorizontalMetrics({n: (500, 0) for n in order})
    fb.setupHorizontalHeader()
    fb.setupNameTable({"familyName": "T", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    if fea:
        addOpenTypeFeaturesFromString(fb.font, fea)
    fb.save(str(path))
    return path


def shaped(path, text, script, language="dflt", features=None):
    hb = pytest.importorskip("uharfbuzz")
    from fontTools.ttLib import TTFont
    font = hb.Font(hb.Face(hb.Blob.from_file_path(str(path))))
    order = TTFont(path).getGlyphOrder()
    buf = hb.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    buf.script = script
    if language != "dflt":
        buf.language = language
    hb.shape(font, buf, features or {})
    return [order[i.codepoint] for i in buf.glyph_infos]


# ss02 is registered where calt is not (FreeSerif: ss02 for Devanagari only), with different
# lookups per language system
PARTIAL_CALT = """
languagesystem DFLT dflt;
languagesystem latn dflt;
languagesystem cyrl dflt;
languagesystem grek dflt;
languagesystem latn TRK;
lookup CALT { sub c by c.x; } CALT;
lookup A { sub a by a.x; } A;
lookup B { sub b by b.x; } B;
feature calt { script latn; language dflt; lookup CALT; } calt;
feature ss02 {
    script cyrl; language dflt; lookup A;
    script grek; language dflt; lookup B;
    script latn; language TRK exclude_dflt; lookup A;
} ss02;
"""


def test_features_reach_every_language_system_that_registers_them(tmp_path):
    from fontTools.ttLib import TTFont
    path = features_font(tmp_path / "t.ttf", PARTIAL_CALT)
    ref = {key: shaped(path, "abc", *key, features={"ss02": True})
           for key in (("Latn", "dflt"), ("Latn", "tr"), ("Cyrl", "dflt"), ("Grek", "dflt"))}
    r = make_features("--features", "ss02", path)
    assert r.returncode == 0, r.stderr
    for (script, language), want in ref.items():
        got = shaped(path, "abc", script, language)
        if (script, language) == ("Latn", "dflt"):   # its calt takes the lookups as before
            continue
        assert got == want, (script, language)
    gsub = TTFont(path)["GSUB"].table
    tags = [fr.FeatureTag for fr in gsub.FeatureList.FeatureRecord]
    assert tags == sorted(tags)


def test_features_survive_a_feature_variation(tmp_path):
    """A FeatureVariations substitution replaces a feature's lookups: the carrier must keep the
    baked ones there, and take the substituted ones of the baked tag."""
    from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
    from fontTools.fontBuilder import FontBuilder
    from fontTools.ttLib import TTFont

    path = features_font(tmp_path / "t.ttf", "")
    font = TTFont(path)
    fb = FontBuilder(font=font)
    fb.setupFvar([("wght", 100, 400, 900, "Weight")], [])
    fb.setupGvar({})
    addOpenTypeFeaturesFromString(font, """
        conditionset heavy { wght 600 900; } heavy;
        lookup A { sub a by a.x; } A;
        lookup H { sub b by b.y; } H;    # feaLib adds these to the default lookups
        lookup C { sub c by c.x; } C;
        lookup K { sub c.x by c.y; } K;
        feature calt { lookup C; } calt;
        feature ss02 { lookup A; } ss02;
        variation ss02 heavy { lookup H; } ss02;
        variation calt heavy { lookup K; } calt;
    """)
    font.save(path)
    hb = pytest.importorskip("uharfbuzz")

    def at(weight, features):
        hbf = hb.Font(hb.Face(hb.Blob.from_file_path(str(path))))
        hbf.set_variations({"wght": weight})
        buf = hb.Buffer()
        buf.add_str("abc")
        buf.guess_segment_properties()
        hb.shape(hbf, buf, features)
        order = TTFont(path).getGlyphOrder()
        return [order[i.codepoint] for i in buf.glyph_infos]
    want = {w: at(w, {"ss02": True}) for w in (400, 800)}
    assert want == {400: ["a.x", "b", "c.x"], 800: ["a.x", "b.y", "c.y"]}
    r = make_features("--features", "ss02", path)
    assert r.returncode == 0, r.stderr
    assert {w: at(w, {}) for w in (400, 800)} == want


def test_a_font_without_gsub_does_not_stop_the_set(tmp_path):
    with_gsub = features_font(tmp_path / "t.ttf", "feature ss02 { sub a by a.x; } ss02;")
    without = features_font(tmp_path / "n.ttf", "")
    before = without.read_bytes()
    r = make_features("--features", "ss02", "-o", tmp_path / "o", with_gsub, without)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "o" / "n.ttf").read_bytes() == before
    assert "'ss02' missing from 1 file(s)" in r.stdout
    r = make_features("--features", "ss02", without)       # alone: no font has the tag
    assert r.returncode != 0 and "no font in this set has ss02" in r.stderr


@pytest.mark.parametrize("tag", ["frac", "numr", "dnom"])
def test_fraction_features_are_refused(tmp_path, tag, capsys, monkeypatch):
    monkeypatch.syspath_prepend(str(BIN.parent.parent))
    """Applied to all text they turn every digit or slash into a piece of a fraction."""
    from fonttune.cli import features_from_conf
    path = features_font(tmp_path / "t.ttf", f"feature {tag} {{ sub a by a.x; }} {tag};")
    before = path.read_bytes()
    r = make_features("--features", tag, path)
    assert r.returncode != 0 and "--allow-risky" in r.stderr and path.read_bytes() == before
    assert make_features("--features", tag, "--allow-risky", path).returncode == 0

    conf = tmp_path / "fonts.conf"
    conf.write_text('<fontconfig><match target="font"><test name="family"><string>T</string></test>'
                    f'<edit name="fontfeatures"><string>{tag}</string></edit></match></fontconfig>')
    assert features_from_conf(conf, "") == []
    assert f"'{tag}' skipped (refused by make_features.py)" in capsys.readouterr().err


def test_alts_skips_what_a_class_based_context_already_reaches(tmp_path, monkeypatch):
    """A format 2 (class based) context of another feature reaches a.alt: it is no hidden
    alternate (Noto's ktVSI forms)."""
    monkeypatch.syspath_prepend(str(BIN.parent.parent))
    from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
    from fontTools.ttLib import TTFont
    from fontTools.ttLib.tables import otTables

    from fonttune.steps.expose_alts import scan

    path = features_font(tmp_path / "t.ttf", "", names=("a", "b", "c", "a.alt", "b.alt"),
                         cmap={ord(c): c for c in "abc"})
    font = TTFont(path)
    addOpenTypeFeaturesFromString(font, """
        feature aalt { sub a by a.alt; sub b by b.alt; } aalt;
        lookup N { sub a by a.alt; } N;
        feature calt { sub a' lookup N c; } calt;
    """)
    gsub = font["GSUB"].table
    chain = next(lk for lk in gsub.LookupList.Lookup if lk.LookupType == 6)
    st = otTables.ChainContextSubst()
    st.Format = 2
    st.Coverage = otTables.Coverage()
    st.Coverage.glyphs = ["a"]
    st.BacktrackClassDef, st.InputClassDef, st.LookAheadClassDef = (otTables.ClassDef()
                                                                    for _ in range(3))
    st.BacktrackClassDef.classDefs = {}
    st.InputClassDef.classDefs = {"a": 1}
    st.LookAheadClassDef.classDefs = {"c": 1}
    rule = otTables.ChainSubClassRule()
    rule.Backtrack, rule.Input, rule.LookAhead = [], [], [1]
    rule.BacktrackGlyphCount, rule.InputGlyphCount, rule.LookAheadGlyphCount = 0, 1, 1
    rule.SubstLookupRecord = chain.SubTable[0].SubstLookupRecord
    rule.SubstCount = len(rule.SubstLookupRecord)
    rules = otTables.ChainSubClassSet()
    rules.ChainSubClassRule, rules.ChainSubClassRuleCount = [rule], 1
    st.ChainSubClassSet, st.ChainSubClassSetCount = [None, rules], 2
    chain.SubTable = [st]
    font.save(path)

    assert scan(TTFont(path))[0] == {"b": ["b.alt"]}


@pytest.mark.parametrize("value,size", [("Inter 11 @opsz=11", 11.0),
                                        ("Inter Variable Medium 11 @wght=500", 11.0),
                                        ("Sans Bold Italic 10.5 @wght=700,opsz=10.5", 10.5),
                                        ("Cantarell, 11", 11.0)])
def test_auto_sizes_read_font_names_with_variations(monkeypatch, value, size):
    from fonttune import system
    monkeypatch.setattr(system, "_gsettings",
                        lambda key: f"'{value}'" if key == "font-name" else "1.0")
    assert system.font_pt() == size and system.auto_pt() == size
    assert system.auto_ppem() == round(size * 96 / 72, 4)


@pytest.mark.parametrize("trak", ["stat", ""])
def test_advice_does_not_promise_a_trak_table_that_a_patcher_drops(trak):
    from fonttune import advice
    from fonttune.cli import DEFAULTS
    state = {"firefox": {}, "chromium_flag_files": [], "gtk": {}, "rendering": "automatic"}
    text = " ".join(advice.render({**DEFAULTS, "trak": trak}, hs="slight", state=state).split())
    assert "FontForge" in text and "Nerd Fonts" in text, text


def test_xheight_names_the_nearest_clean_size_beyond_the_scan(tmp_path, monkeypatch, capsys):
    """Clean only at 12.5 pt (listed) and 20.8 pt: in use at 24 pt, 20.8 is the nearest."""
    font = "/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf"
    if not Path(font).is_file():
        pytest.skip("needs Adwaita Sans")
    pytest.importorskip("freetype")
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune import system, xheight

    def table(font, sizes, mode, r, scale=1.0):
        off = {round(12.5 * 96 / 72, 2): 0.0, round(20.8 * 96 / 72, 2): 0.0}
        return [(p, 8.0, 8.0, off.get(p, 0.05), 0.0) for p in sizes]

    monkeypatch.setattr(xheight, "table", table)
    monkeypatch.setattr(system, "text_scale", lambda: 1.0)
    monkeypatch.setattr(system, "usage_sizes", lambda: {})
    monkeypatch.setattr(system, "usage_pt", lambda family, usage: (24.0, "interface font"))
    xheight.main(["--pt", "12.5", font])
    out = " ".join(capsys.readouterr().out.split())
    assert "stay at 24 pt" in out and "20.8 pt, 3.2 pt away" in out, out


def _named_font(tmp_path, family, style, weight=400, upm=1000):
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    fb = FontBuilder(upm, isTTF=True)
    fb.setupGlyphOrder([".notdef"])
    fb.setupCharacterMap({})
    fb.setupGlyf({".notdef": TTGlyphPen(None).glyph()})
    fb.setupHorizontalMetrics({".notdef": (500, 0)})
    fb.setupHorizontalHeader()
    fb.setupNameTable({"familyName": family, "styleName": style})
    fb.setupOS2(usWeightClass=weight)
    fb.setupPost()
    path = tmp_path / f"{family}-{style}.ttf"
    fb.save(path)
    return str(path)


def _reports(monkeypatch, capsys, cfg, fonts, used=()):
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune import report, system

    calls = {}
    monkeypatch.setattr(report, "_call",
                        lambda title, module, argv, note="": calls.__setitem__(module, argv))
    monkeypatch.setattr(system, "usage_sizes", lambda: [(f, 11.0, "font") for f in used])
    report.run(cfg, fonts, "slight")
    return calls, capsys.readouterr().out


def test_report_xheight_measures_every_family(tmp_path, monkeypatch, capsys):
    a = _named_font(tmp_path, "A", "Regular")
    bold = _named_font(tmp_path, "A", "Bold", 700)
    b = _named_font(tmp_path, "B", "Regular")
    calls, _ = _reports(monkeypatch, capsys, {"xheight": True}, [bold, a, b])
    assert calls["xheight"] == [a, b, "--mode", "slight"]
    # a package with very many families: only those GNOME uses, and say so
    many = [_named_font(tmp_path, f"F{i:02}", "Regular") for i in range(10)]
    calls, out = _reports(monkeypatch, capsys, {"xheight": True}, many, used=["F03"])
    assert calls["xheight"] == [many[3], "--mode", "slight"] and "9 more families" in out, out
    calls, out = _reports(monkeypatch, capsys, {"xheight": True}, many)
    assert calls["xheight"] == [many[0], "--mode", "slight"] and "9 more families" in out, out


def test_report_darken_skips_baked_fonts(tmp_path, monkeypatch, capsys):
    baked = _named_font(tmp_path, "A", "Regular", upm=16000)
    plain = _named_font(tmp_path, "B", "Regular")
    calls, _ = _reports(monkeypatch, capsys, {"darken": "2.5"}, [baked, plain])
    assert calls["darken"] == [plain, "--ink", "2.5"]
    calls, out = _reports(monkeypatch, capsys, {"darken": "2.5"}, [baked])
    assert "darken" not in calls and "skipped" in out and "baked" in out, out


def test_report_darken_without_freetype_does_not_stop_the_build(tmp_path, monkeypatch, capsys):
    font = _named_font(tmp_path, "A", "Regular")
    monkeypatch.setitem(sys.modules, "fonttune.darken", None)   # its import raises
    calls, _ = _reports(monkeypatch, capsys, {"darken": "2.5"}, [font])
    assert calls["darken"] == [font, "--ink", "2.5"]   # _call then says why it is skipped


def test_report_xheight_leaves_out_what_freetype_cannot_read(tmp_path, monkeypatch, capsys):
    pytest.importorskip("freetype")
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune import ftrender

    good = _named_font(tmp_path, "A", "Regular")
    emoji = _named_font(tmp_path, "Emoji", "Regular")
    monkeypatch.setattr(ftrender.Renderer, "unreadable",
                        lambda self, f: "bitmap font" if f == emoji else "")
    calls, out = _reports(monkeypatch, capsys, {"xheight": True}, [good, emoji])
    assert calls["xheight"] == [good, "--mode", "slight"] and "bitmap font" in out, out
    calls, out = _reports(monkeypatch, capsys, {"xheight": True}, [emoji])
    assert "xheight" not in calls and "bitmap font" in out, out


def test_report_prefers_the_normal_width(tmp_path):
    from fontTools.ttLib import TTFont
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune import report

    condensed = _named_font(tmp_path, "A", "CondensedRegular")
    normal = _named_font(tmp_path, "A", "Regular")
    with TTFont(condensed) as t:
        t["OS/2"].usWidthClass = 3
        t.save(condensed)
    assert report.regular([condensed, normal]) == normal


def test_report_says_nothing_about_families_it_did_measure(tmp_path, monkeypatch, capsys):
    many = [_named_font(tmp_path, f"SF Pro {i}", "Regular") for i in range(9)]
    calls, out = _reports(monkeypatch, capsys, {"xheight": True}, many, used=["SF Pro"])
    assert len(calls["xheight"]) == 9 + 2 and "not measured" not in out, out
    many = [_named_font(tmp_path, f"F{i:02}", "Regular") for i in range(10)]
    _, out = _reports(monkeypatch, capsys, {"xheight": True}, many)
    assert "GNOME uses none of them" in out, out


def test_report_darken_warns_when_some_fonts_are_baked(tmp_path, monkeypatch, capsys):
    baked = _named_font(tmp_path, "A", "Regular", upm=16000)
    plain = _named_font(tmp_path, "B", "Regular")
    _, out = _reports(monkeypatch, capsys, {"darken": "2.5"}, [baked, plain])
    assert "twice" in out, out
    _, out = _reports(monkeypatch, capsys, {"darken": "2.5"}, [plain])
    assert "twice" not in out, out


def test_report_prints_why_a_report_gave_up(monkeypatch, capsys):
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune import darken, report

    def main(argv):
        raise SystemExit("darken: no 'o' to measure in X")

    monkeypatch.setattr(darken, "main", main)
    report._call("darken", "darken", [])
    assert "no 'o' to measure" in capsys.readouterr().out


def test_report_leaves_unusable_fonts_out_of_both_reports(tmp_path, monkeypatch, capsys):
    pytest.importorskip("freetype")
    sys.path.insert(0, str(BIN.parent.parent))
    from fonttune import ftrender, xheight

    good = _named_font(tmp_path, "B", "Regular")
    emoji = _named_font(tmp_path, "A", "Regular")
    broken = _named_font(tmp_path, "0", "Regular")
    odd = str(tmp_path / "x\udcff.ttf")   # a name that is not UTF-8
    Path(odd).write_bytes(Path(good).read_bytes())
    real = xheight.has_opsz

    def has_opsz(f):
        if f == broken:
            raise ValueError("bad fvar")
        return real(f)

    monkeypatch.setattr(xheight, "has_opsz", has_opsz)
    monkeypatch.setattr(ftrender.Renderer, "unreadable",
                        lambda self, f: "bitmap font" if f in (emoji, odd) else "")
    calls, out = _reports(monkeypatch, capsys, {"xheight": True, "darken": "2.5"},
                          [emoji, broken, odd, good])
    assert calls["xheight"] == [good, "--mode", "slight"], out
    assert calls["darken"] == [good, "--ink", "2.5"] and "bad fvar" in out, out
    out.encode()   # printable on a UTF-8 terminal
