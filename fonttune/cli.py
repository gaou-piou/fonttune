"""fonttune command line: run a fixed pipeline of font steps over fonts.

    fonttune run [options] -o OUT FONT...
    fonttune steps
    fonttune ask opsz VF.ttf --out FILE
    fonttune --version

Fonts are copied to OUT first; every step then edits OUT in place, so the
inputs are never touched.  Step order and the PIXEL_GRID/EVEN_SPACING
exclusion live here, once, instead of in every PKGBUILD.
"""
import argparse
import json
import re
import os
import shutil
import subprocess
import sys
import tomllib
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import __version__, outlines
from .system import auto_ppem, auto_pt, usage_pt, usage_sizes

STEPS_DIR = Path(__file__).resolve().parent / "steps"
PROFILES_DIR = Path(__file__).resolve().parent.parent / "profiles"

# (key, description) in execution order
STEPS = [
    ("weights", "normalise OS/2 usWeightClass of static fonts (Apple, MiSans)"),
    ("trak", "remove / bake the Apple trak table, or add STAT so HarfBuzz applies it"),
    ("otf2ttf", "convert CFF outlines to TrueType (cu2qu); FreeType then autohints them"),
    ("overlaps", "merge the contours of glyphs flagged as overlapping (static TrueType) and clear the flag"),
    ("alts", "expose alternates only 'aalt' reaches as one cvXX per character (off by default)"),  # before every step that reads the features
    ("feature_cmap", "encode the alternates the baked features substitute, so they are hinted like letters"),
    ("bake_darkening", "draw FreeType's stem darkening into the outlines, so programs that never "
                       "darken (Chromium) show the same weight"),
    ("even_spacing", "class-kerning GPOS lookup that evens out letter pairs"),
    ("pixel_grid", "round advances and kerning to whole pixels at one ppem"),
    ("hint", "ttfautohint bytecode (FreeType runs it at hintmedium/hintfull only; see `hintconf`)"),
    ("features", "bake OpenType features into the font (and rename with a suffix)"),
    ("gasp", "rewrite the gasp table (sized|smooth|gridfit)"),
]
STEP_KEYS = [k for k, _ in STEPS]

DEFAULTS = {
    "otf2ttf": False, "overlaps": False, "weights": False, "trak": "", "even_spacing": "",
    "pixel_grid": "", "hint": "", "nohint": False, "hint_mode": "auto", "hint_min": "auto",
    "hint_max": "auto", "hint_limit": "auto", "hint_xheight": "auto", "hint_xsnap": "auto",
    "alts": False, "features": "", "feature_target": "calt", "feature_cmap": True,
    "feature_family": "", "feature_suffix": "", "gasp": "keep", "ppem": 16.0, "bake_darkening": "",
    "bake_all_sizes": False,
    "even_strength": "auto", "even_depth": "auto", "even_max": "auto", "even_min": "auto",
    # reports printed after the steps (fonttune/report.py); they never change a font
    "check": "", "xheight": False, "darken": "",
}
BOOLS = {"otf2ttf", "overlaps", "weights", "alts", "xheight", "nohint", "feature_cmap", "bake_all_sizes"}
PROMPTED = ("otf2ttf", "overlaps", "weights", "trak", "even_spacing", "pixel_grid", "hint", "nohint",
            "bake_darkening", "bake_all_sizes", "alts", "features", "feature_suffix", "gasp", "check", "xheight", "darken")

CONFIG = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "fonttune" / "config.toml"
DEV = CONFIG.with_name("dev")  # the local tree the PKGBUILDs use with FONTTUNE_DEV=true
FONTS_CONF = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "fontconfig" / "fonts.conf"


def save_config(cfg, path=CONFIG):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for k in DEFAULTS:
        v = cfg[k]
        if isinstance(v, bool):
            lines.append(f"{k} = {str(v).lower()}")
        elif isinstance(v, (int, float)):
            lines.append(f"{k} = {v}")
        else:
            lines.append(f'{k} = "{v}"')
    path.write_text("\n".join(lines) + "\n")


def family(t):
    """Typographic family (name ID 16, else 1) of an open TTFont, '' if none."""
    n = t["name"]
    for nid in (16, 1):
        r = n.getName(nid, 3, 1, 0x409) or n.getName(nid, 1, 0, 0)
        if r:
            return r.toUnicode()
    return ""


def trak_usage(fonts, sizes=None):
    """[(family, pt, why, units, upm, samples)] for each family with a trak table:
    the size GNOME uses it at (system.usage_pt), the tracking Apple asks for
    there, and [(pt, units)] at a few sizes to show what the table does."""
    from fontTools.ttLib import TTFont
    from .steps.strip_trak import tracking_at
    sizes = usage_sizes() if sizes is None else sizes
    out, seen = [], set()
    for f in fonts:
        try:
            t = TTFont(f, lazy=True)
            if "trak" not in t or family(t) in seen:
                continue
            fam = family(t)
            pt, why = usage_pt(fam, sizes)
            out.append((fam, pt, why, tracking_at(t, pt), t["head"].unitsPerEm,
                        [(x, tracking_at(t, x)) for x in (10, 12, 14, 17, 24)]))
            seen.add(fam)
        except Exception:  # noqa: BLE001 - unreadable fonts are reported by the steps
            continue
    return out


def slight_xheight(fonts):
    """(font name, ppem, x-height change, x/H change) of the Regular at the size
    GNOME uses its family at (system.usage_pt) under hintslight, or None when it
    cannot be measured."""
    from . import report, xheight
    from .system import text_scale
    try:
        from fontTools.ttLib import TTFont
        reg = report.regular([str(f) for f in fonts])
        with TTFont(reg, lazy=True, fontNumber=0) as t:
            pt, _ = usage_pt(family(t))
        [(ppem, _, _, dx, dr)] = xheight.table(reg, [round(pt * 96 / 72, 4)], "slight",
                                               scale=text_scale())
        return Path(reg).name, ppem, dx, dr
    except Exception:  # noqa: BLE001 - only decoration for the nohint question
        return None


def facts(fonts):
    """What the inputs allow, so prompts only ask relevant things."""
    from fontTools.ttLib import TTFont
    from .steps.fix_weights import target
    from .steps.expose_alts import plan
    trak, gridable, hintable, variable, cff, weights = False, True, True, False, False, False
    truetype, cff2vf, overlaps, pitches = False, False, 0, []
    fonts = [f for f in fonts if not outlines.is_collection(f)]     # no step edits them
    for f in fonts:
        try:
            t = TTFont(f, lazy=True)
        except Exception:  # noqa: BLE001
            continue
        trak |= "trak" in t
        pitches.append("post" in t and bool(t["post"].isFixedPitch))
        drawn = "glyf" in t or "CFF " in t or "CFF2" in t
        variable |= "fvar" in t
        k = outlines.kind(f)
        cff |= k in outlines.CONVERTIBLE
        cff2vf |= k == "cff2-variable"
        truetype |= k == "truetype"
        if "glyf" in t and "fvar" not in t:
            from .check import overlap_glyphs
            try:
                overlaps += bool(overlap_glyphs(t))
            except Exception:  # noqa: BLE001 - a damaged glyf table is the steps' to report
                pass
        w = target(t, warn=False)
        weights |= bool(w and w[1] != w[2])
        # ttfautohint hints a variable font at its default instance only: with
        # bytecode on, other weights are distorted (Inter wght 100: +64% ink at 13 px)
        if not drawn or "fvar" in t:
            hintable = False
        if "fvar" in t or not drawn:
            gridable = False
    try:
        alts = [k for _, k in plan([TTFont(f) for f in fonts])[1]]
    except Exception:  # noqa: BLE001
        alts = []
    try:  # darken and xheight measure through freetype-py's structs
        import freetype  # noqa: F401
        ft = True
    except ImportError:
        ft = False
    return {"trak": trak, "trak_usage": trak_usage(fonts) if trak else [], "gridable": gridable,
            "hintable": hintable, "variable": variable, "cff": cff, "truetype": truetype,
            "cff2vf": cff2vf, "overlaps": overlaps, "weights": weights, "mono": bool(pitches) and all(pitches), "alts": alts, "freetype": ft,
            "fontbakery": bool(shutil.which("fontbakery")),
            "slight_xheight": slight_xheight(fonts) if ft else None}


def die(msg):
    sys.exit(f"fonttune: {msg}")


def load_profile(name):
    p = Path(name)
    if not p.is_file():
        p = PROFILES_DIR / f"{name}.toml"
    if not p.is_file():
        die(f"profile not found: {name}")
    with open(p, "rb") as fh:
        return tomllib.load(fh)


def validate(cfg):
    if cfg["pixel_grid"] and cfg["even_spacing"]:
        die("pixel_grid and even_spacing are mutually exclusive: pixel_grid "
            "zeroes most of the small kerns even_spacing adds")
    if cfg["nohint"] and cfg["hint"]:
        die("nohint and hint exclude each other: under hintnone FreeType never runs the "
            "ttfautohint bytecode")
    if cfg["hint"] not in ("", "balanced", "sharp", "natural", "light"):
        die(f"unknown hint preset {cfg['hint']!r} (balanced, sharp, natural, light)")
    if str(cfg["hint_mode"]) != "auto" and not re.fullmatch(r"[nqs]{3}", str(cfg["hint_mode"])):
        die("hint_mode must be auto or 3 letters from n q s")
    for k in ("hint_min", "hint_max", "hint_limit", "hint_xheight"):
        if str(cfg[k]) != "auto" and not re.fullmatch(r"\d+", str(cfg[k])):
            die(f"{k} must be auto or a whole number")
    if cfg["gasp"] not in ("keep", "sized", "smooth", "gridfit"):
        die(f"unknown gasp mode {cfg['gasp']!r}")
    t = str(cfg["trak"])
    if t not in ("", "strip", "stat", "auto", "usage"):
        try:
            if float(t) <= 0:
                raise ValueError
        except ValueError:
            die(f"trak must be empty, strip, stat, auto, usage or a point size, not {t!r}")
    if cfg["even_spacing"] and not re.fullmatch(
            r"all|(latin|greek|cyrillic)(,(latin|greek|cyrillic))*", cfg["even_spacing"]):
        die("even_spacing must be all or a comma list of latin,greek,cyrillic")
    if cfg["pixel_grid"] and not re.fullmatch(r"auto|\d+(\.\d+)?", str(cfg["pixel_grid"])):
        die("pixel_grid must be empty, auto or a size in ppem")
    size = str(cfg["bake_darkening"])
    if size not in ("", "auto", "none") and not (re.fullmatch(r"\d+(\.\d+)?", size) and 4 <= float(size) < 1000):
        die(f"bake_darkening must be empty, auto, none or a size in px (4 to 1000), not {size!r}")
    for k in ("even_strength", "even_depth", "even_max", "even_min"):
        if str(cfg[k]) != "auto" and not re.fullmatch(r"\d+(\.\d+)?", str(cfg[k])):
            die(f"{k} must be auto or a number")
    sfx = cfg["feature_suffix"]
    if sfx and not re.fullmatch(r"\s*[A-Za-z0-9][A-Za-z0-9 ._-]*", sfx):
        die(f"feature_suffix {sfx!r} is not usable as a family suffix")
    if cfg["features"] != "fonts.conf":
        for t in str(cfg["features"]).replace(" ", ",").split(","):
            if t and not re.fullmatch(r"[A-Za-z0-9]{4}", t):
                die(f"features: {t!r} is not a feature tag (e.g. ss06)")
    if cfg["check"] not in ("", "basic", "fontbakery"):
        die(f"check must be empty, basic or fontbakery, not {cfg['check']!r}")
    d = str(cfg["darken"])
    if d:
        try:
            ok = 0 < float(d) <= 20
        except ValueError:
            ok = False
        if not ok:
            die(f"darken is the ink gain in percent, above 0 and at most 20, not {d!r}")


def hint_args(cfg):
    """The hint step's arguments for the settings that are not auto."""
    args = []
    for k in ("mode", "min", "max", "limit", "xheight", "xsnap"):
        v = str(cfg[f"hint_{k}"])
        if v != "auto":
            # =: a snapping list may begin with '-'
            args.append(f"--{k}={'' if k == 'xsnap' and v == 'none' else v}")
    return args


def check_hint(cfg):
    """Refuse hint settings ttfautohint would reject, before any step has changed a font."""
    from .steps.hint import problem
    if why := problem([cfg["hint"], "FONT", *hint_args(cfg)]):
        die(f"hint: {why}")


def py(step, *args):
    cmd = [sys.executable, "-I", str(STEPS_DIR / f"{step}.py"), *map(str, args)]
    subprocess.run(cmd, check=True)


def pmap(step, jobs, items):
    """Run one step per item (a list of args each) on `jobs` workers."""
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as ex:
        for fut in [ex.submit(py, step, *a) for a in items]:
            fut.result()


# ── features from fontconfig ────────────────────────────────────────────────
ALWAYS = {"kern", "liga", "ccmp", "locl", "mark", "mkmk", "calt", "clig", "rlig", "rvrn"}


def note(msg):
    print(f"  note: {msg}", file=sys.stderr)


def features_from_conf(conf, fam_re):
    """Active, bakeable fontfeatures tags of the <match target="font"> blocks
    whose family matches fam_re."""
    if not Path(conf).is_file():
        die(f"{conf} not found (use --fonts-conf)")
    from .steps.make_features import RISKY  # the one list of what is not for all text
    rx = re.compile(fam_re or "")
    tags = []
    for m in ET.parse(conf).getroot().iter("match"):
        if m.get("target") != "font":
            continue
        if not any(t.get("name") == "family" and rx.search((t.findtext("string") or "").strip())
                   for t in m.findall("test")):
            continue
        for e in m.findall("edit"):
            if e.get("name") != "fontfeatures":
                continue
            for st in e.findall("string"):
                tag = (st.text or "").strip()
                why = ("negated" if tag.startswith("-") else
                       "already applied by every shaper" if tag in ALWAYS else
                       "refused by make_features.py" if tag in RISKY else None)
                if why:
                    note(f"fonts.conf: '{tag}' skipped ({why})")
                elif tag not in tags:
                    tags.append(tag)
    return tags


def gsub_tags(files):
    from fontTools.ttLib import TTFont
    have = set()
    for p in files:
        f = TTFont(p, lazy=True)
        if "GSUB" in f:
            have |= {r.FeatureTag for r in f["GSUB"].table.FeatureList.FeatureRecord}
    return have


def resolve_features(cfg, files, ns):
    """-> comma list of tags to bake ('' = nothing)."""
    spec = cfg["features"]
    if spec != "fonts.conf":
        return ",".join(t for t in str(spec).replace(" ", ",").split(",") if t)
    tags = features_from_conf(ns.fonts_conf or FONTS_CONF, ns.features_match)
    have = gsub_tags(files)
    keep = []
    for t in tags:
        if t in have:
            keep.append(t)
        else:
            note(f"fonts.conf: '{t}' skipped (no font has it in GSUB)")
    print(f"fonttune: features from fonts.conf: {','.join(keep) or '<none>'}")
    return ",".join(keep)


def active(cfg, key):
    if key == "features":
        return bool(cfg["features"] or cfg["feature_suffix"])
    if key == "feature_cmap":
        return bool(cfg["features"] and cfg["feature_cmap"])
    return cfg.get(key) not in (False, "", "keep", None)


def run(cfg, ns, fonts, out, dry):
    off = [k for k in ns.only if not active(cfg, k)]
    if off:  # not an error: a PKGBUILD runs `--only weights,trak` whatever the config says
        note(f"--only {','.join(off)}: switched off in this configuration, not run "
             "(set it with its flag, a profile or config.toml)")
    if cfg["bake_all_sizes"] and not cfg["bake_darkening"]:
        note("bake_all_sizes does nothing without bake_darkening")
    names = [Path(f).name for f in fonts]
    if len(set(names)) < len(names):
        die("two input fonts share a file name; their outputs would overwrite each other")
    if ns.in_place and len({Path(f).resolve().parent for f in fonts}) > 1:
        die("--in-place needs all fonts in one directory (run once per directory)")
    plan = [k for k in STEP_KEYS if active(cfg, k)
            and (not ns.only or k in ns.only) and k not in ns.skip]
    kinds = {Path(f): outlines.kind(f) for f in fonts}
    convertible = any(k in outlines.CONVERTIBLE for k in kinds.values())
    if "hint" in plan and "otf2ttf" not in plan and "otf2ttf" not in ns.skip and convertible:
        plan = [k for k in STEP_KEYS if k in plan or k == "otf2ttf"]  # in its place, not last
        note("hint needs TrueType outlines: otf2ttf added")
    truetype = "truetype" in kinds.values() or ("otf2ttf" in plan and convertible)
    if "pixel_grid" in plan and not truetype:
        plan.remove("pixel_grid")
        note("pixel_grid needs TrueType fonts (enable otf2ttf); skipped")
    if "hint" in plan:
        check_hint(cfg)
    targets = output_paths(fonts, kinds, None if ns.in_place else out, "otf2ttf" in plan)
    print("fonttune", __version__, "plan:", ", ".join(plan) or "(copy only)")
    from . import report
    if report.wanted(cfg):
        print("fonttune: reports after the steps:", ", ".join(report.wanted(cfg)))
    if dry:
        return
    if ns.in_place:
        work = [Path(f) for f in fonts]
    else:
        out = Path(out)
        out.mkdir(parents=True, exist_ok=True)
        work = []
        for f in fonts:
            dst = out / Path(f).name
            shutil.copy2(f, dst)
            work.append(dst)
    final = dict(zip(work, targets))
    collections = [w for w in work if w.suffix.lower() in (".ttc", ".otc") or outlines.is_collection(w)]
    ttfs = [w for w in work if w.suffix.lower() in (".ttf", ".otf") and w not in collections]
    for w in collections:
        note(f"{w.name}: copied unchanged, no step edits collections")

    def truetype_of(files, step):
        """The TrueType fonts among files, with a line about the others."""
        keep = []
        for w in files:
            k = outlines.kind(w)
            if k in ("truetype", "unreadable"):      # an unreadable font fails the step loudly
                keep.append(w)
            else:
                note(f"{step}: {w.name}: not a TrueType font ({k}); left as it is")
        return keep
    jobs = ns.jobs or os.cpu_count() or 1
    workdir = ttfs[0].parent if ttfs else Path(".")

    def step_dir(name):
        d = workdir / f".fonttune-{name}"
        d.mkdir(exist_ok=True)
        return d

    def merge_back(d):
        for t in d.iterdir():
            shutil.move(t, workdir / t.name)
        d.rmdir()

    baked = {}

    def feature_tags():
        """The tags to bake, resolved once: feature_cmap and features must agree."""
        if "tags" not in baked:
            baked["tags"] = resolve_features(cfg, ttfs, ns) if cfg["features"] else ""
        return baked["tags"]

    for step in plan if ttfs else []:
        if step == "weights":
            py("fix_weights", *ttfs)
        elif step == "trak":
            t = str(cfg["trak"])
            if t == "stat":
                py("add_stat", *ttfs)
            elif t == "usage":
                from fontTools.ttLib import TTFont
                sizes, groups, told = usage_sizes(), {}, set()
                for w in ttfs:
                    with TTFont(w, lazy=True) as tt:
                        fam = family(tt)
                    pt, why = usage_pt(fam, sizes)
                    if fam not in told:
                        told.add(fam)
                        print(f"fonttune: trak usage: {fam or w.name} -> bake at {pt:g} pt ({why})")
                    groups.setdefault(pt, []).append(w)
                for pt, files in groups.items():
                    py("strip_trak", "--bake", f"{pt:g}", *files)
            else:
                py("strip_trak", *(["--bake", t] if t != "strip" else []), *ttfs)
        elif step == "otf2ttf":
            found = {w: outlines.kind(w) for w in ttfs}
            todo = [w for w in ttfs if found[w] in outlines.CONVERTIBLE]
            pmap("otf2ttf", jobs, [["--post-format", "2.0", "--max-error", "1.0",
                                    "--overwrite", "-o", final[w], w] for w in todo])
            for w in ttfs:
                if found[w] == "cff2-variable":
                    note(f"otf2ttf: {w.name}: variable CFF2 outlines cannot be converted to "
                         "TrueType; left as it is")
                if final[w] == w:
                    continue
                if w in todo:
                    w.unlink()
                else:                               # TrueType under an .otf name
                    w.replace(final[w])
                    note(f"otf2ttf: {w.name} already has TrueType outlines: renamed to {final[w].name}")
            ttfs = [final[w] for w in ttfs]
        elif step == "overlaps":
            py("remove_overlaps", *(["--hint-follows"] if "hint" in plan else []), *ttfs)
        elif step == "feature_cmap":
            tags = feature_tags()
            if tags:
                args = ["--features", tags, "--target", cfg["feature_target"]]
                for sk in ns.feature_skip:
                    args += ["--skip", sk]
                py("feature_cmap", *args, *ttfs)
        elif step == "bake_darkening":
            size = str(cfg["bake_darkening"])
            flags = [*(["--all-sizes"] if cfg["bake_all_sizes"] else []),
                     *(["--no-weight"] if size == "none" else []),
                     *(["--hint-follows"] if "hint" in plan else [])]
            py("bake_darkening", "--ppem", auto_ppem() if size in ("auto", "none") else size, *flags, *ttfs)
        elif step == "even_spacing":
            d = step_dir("even")
            args = ["--ppem", cfg["ppem"]]
            if cfg["even_spacing"] != "all":
                args += ["--script", cfg["even_spacing"]]
            for k in ("strength", "depth", "max", "min"):
                if str(cfg[f"even_{k}"]) != "auto":
                    args += [f"--{k}", cfg[f"even_{k}"]]
            pmap("even_spacing", jobs, [[*args, "-o", d, w] for w in ttfs])
            merge_back(d)
        elif step == "pixel_grid":
            grid = truetype_of(ttfs, "pixel_grid")
            d = step_dir("grid")
            pmap("pixel_grid", jobs, [["--ppem", cfg["pixel_grid"], "-o", d, w] for w in grid])
            merge_back(d)
        elif step == "hint":
            hinted = truetype_of(ttfs, "hint")
            from fontTools.ttLib import TTFont
            vf = [w for w in hinted if "fvar" in TTFont(w, lazy=True)]
            if vf:
                note(f"hint: {len(vf)} variable font(s) left unhinted: ttfautohint hints only "
                     "the default instance and distorts the others (cut statics to hint)")
                hinted = [w for w in hinted if w not in vf]
            pmap("hint", jobs, [[cfg["hint"], w, *hint_args(cfg)] for w in hinted])
        elif step == "alts":
            py("expose_alts", *ttfs)
        elif step == "features":
            tags = feature_tags()
            if tags:
                args = ["--features", tags, "--target", cfg["feature_target"]]
                if cfg["feature_family"]:
                    args += ["--family", cfg["feature_family"]]
                for s in ns.feature_skip:
                    args += ["--skip", s]
                py("make_features", *args, *ttfs)
            elif cfg["features"]:
                print("fonttune: no feature left to bake; fonts kept as they are")
            if cfg["feature_suffix"]:
                py("fix_names", "--suffix", cfg["feature_suffix"], *ttfs)
        elif step == "gasp":
            py("set_gasp", cfg["gasp"], *ttfs)

    if not ns.in_place:
        (Path(out) / "fonttune.json").write_text(json.dumps(
            {"fonttune": __version__, "steps": plan,
             "config": {k: cfg[k] for k in plan}}, indent=2) + "\n")
    if report.wanted(cfg):
        from .system import hintstyle
        report.run(cfg, [*ttfs, *collections], hintstyle())


def output_paths(fonts, kinds, out, converting):
    """Where each input's result goes (the otf2ttf step turns an .otf into a .ttf), after
    checking, before anything is written, that no font would be lost."""
    finals = []
    for f in map(Path, fonts):
        dst = f if out is None else Path(out) / f.name
        if converting and f.suffix.lower() == ".otf" and kinds[f] in (*outlines.CONVERTIBLE, "truetype"):
            dst = dst.with_suffix(".ttf")
        finals.append(dst)
    seen = set()
    for dst in finals:
        if dst.name in seen:
            die(f"two input fonts would both be written to {dst.name}; build them into separate "
                "directories")
        seen.add(dst.name)
    for f, dst in zip(map(Path, fonts), finals):
        if out is None:
            if dst != f and dst.exists():
                die(f"{dst} already exists: converting {f.name} would overwrite it")
            continue
        for written in (Path(out) / f.name, dst):
            if written.exists() and any(os.path.samefile(written, g) for g in fonts):
                die(f"-o {out} would overwrite the input {written}; choose another directory or "
                    "use --in-place")
    return finals


def parse_steps(v):
    ks = [x for x in (v or "").split(",") if x]
    for k in ks:
        if k not in STEP_KEYS:
            die(f"unknown step {k!r} (see: fonttune steps)")
    return ks


def env_layer():
    given = {}
    for k, d in DEFAULTS.items():
        v = os.environ.get(f"FONTTUNE_{k.upper()}")
        if v is None:
            continue
        if k in BOOLS:
            if v.lower() not in ("true", "false", "1", "0", "yes", "no"):
                die(f"FONTTUNE_{k.upper()} must be true or false")
            given[k] = v.lower() in ("true", "1", "yes")
        elif isinstance(d, float):
            given[k] = float(v)
        else:
            given[k] = v
    return given


def dev(action, path=None):
    """The local tree the PKGBUILDs build with under FONTTUNE_DEV=true (FONTTUNE_DEV_DIR overrides
    it for one build; neither set: ../fonttune next to the PKGBUILD, else the git source)."""
    if action in ("set", "on"):
        tree = Path(path).expanduser().resolve() if path else Path(__file__).resolve().parent.parent
        if not (tree / "fonttune" / "__init__.py").is_file():
            die(f"{tree} is not a fonttune tree (no fonttune/__init__.py)")
        DEV.parent.mkdir(parents=True, exist_ok=True)
        DEV.write_text(f"{tree}\n")
    elif action in ("unset", "off"):
        DEV.unlink(missing_ok=True)
    cur = DEV.read_text().strip() if DEV.is_file() else ""
    if cur:
        print(f"local tree: {cur}  ({DEV}): PKGBUILDs build with it under FONTTUNE_DEV=true, "
              "otherwise with the git source")
    else:
        print("no local tree set: under FONTTUNE_DEV=true PKGBUILDs try ../fonttune next to them, "
              "then the git source (`fonttune dev set [path]` sets one)")
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] in ("statics", "fit-weight"):
        # standalone tools: their own argument parsers (--help works there)
        mod = argv[0].replace("-", "_")
        return subprocess.run([sys.executable, "-I", str(STEPS_DIR / f"{mod}.py"), *argv[1:]]).returncode
    if argv and argv[0] == "darken":
        from .darken import main as darken
        return darken(argv[1:])
    if argv and argv[0] == "xheight":
        from .xheight import main as xheight
        return xheight(argv[1:])
    if argv and argv[0] == "check":
        from .check import main as check
        return check(argv[1:])
    if argv and argv[0] == "ask":
        from .prompts import ask_main
        return ask_main(argv[1:])
    ap = argparse.ArgumentParser(prog="fonttune")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("steps", help="list the pipeline steps in order")
    for name, hlp in (("statics", "cut static instances out of variable fonts (RIBBI names)"),
                      ("fit-weight", "find the Regular wght whose bars land on whole pixels"),
                      ("darken", "fit a FREETYPE_PROPERTIES stem-darkening curve to a font"),
                      ("xheight", "which UI sizes keep the font's x-height under hinting"),
                      ("check", "check built fonts for the rendering problems fonttune measured"),
                      ("ask", "ask a packaging question a PKGBUILD needs before the run "
                              "(opsz: the optical size statics are cut at)")):
        sub.add_parser(name, help=hlp, add_help=False)
    d = sub.add_parser("dev", help="set the local tree (default: this one, uncommitted edits included) "
                       "the PKGBUILDs build with under FONTTUNE_DEV=true")
    d.add_argument("action", nargs="?", choices=("set", "unset", "status", "on", "off"), default="status")
    d.add_argument("path", nargs="?", help="set: the fonttune tree (default: this one)")
    h = sub.add_parser("hintconf", help="write the fontconfig snippet that enables bytecode "
                       "hinting (--style medium) or turns hinting off (--style none)")
    h.add_argument("fonts", nargs="+")
    h.add_argument("--style", choices=("medium", "none"), default="medium",
                   help="medium: the fonts' ttfautohint bytecode (default); none: no hinting "
                        "for every family given (the nohint setting)")
    h.add_argument("--exclude", action="append", default=[], metavar="PROGRAM",
                   help="also leave this program (its executable name) out of the rule; repeatable")
    h.add_argument("-o", "--out", default="-", help="file to write (default: stdout)")
    h.add_argument("--name", default="fonttune")
    r = sub.add_parser("run", help="apply the pipeline")
    c = sub.add_parser("configure", help="ask the settings and save them (no fonts are changed)")
    for p in (r, c):
        p.add_argument("fonts", nargs="+")
        p.add_argument("--profile", help="settings file/name; no questions are asked")
        p.add_argument("--defaults", help="settings file/name used as the defaults the questions offer")
        p.add_argument("--config", help="read the settings from this file (no questions)")
        p.add_argument("--otf2ttf", action="store_true", default=None)
        p.add_argument("--overlaps", action="store_true", default=None,
                       help="merge overlapping contours of flagged glyphs (static TrueType)")
        p.add_argument("--weights", action="store_true", default=None)
        p.add_argument("--trak", help="'strip', 'stat', 'auto' (bake at the GNOME UI font size), 'usage' (bake "
                       "each family at the size GNOME uses it: interface, document or "
                       "monospace font) or a size in pt to bake")
        p.add_argument("--bake-darkening", dest="bake_darkening",
                       help="draw FreeType's stem darkening into the outlines, at 'auto' (the GNOME "
                            "interface size) or a size in px; 'none' only switches darkening off")
        p.add_argument("--bake-all-sizes", dest="bake_all_sizes", action="store_true", default=None,
                       help="with --bake-darkening: the same x-height and capitals with and without "
                            "darkening at every size from 11 to 32 px")
        p.add_argument("--even-spacing", dest="even_spacing", help="latin,greek,cyrillic or all")
        p.add_argument("--pixel-grid", dest="pixel_grid", help="auto or target ppem")
        p.add_argument("--ppem", type=float)
        p.add_argument("--even-strength", dest="even_strength")
        p.add_argument("--even-depth", dest="even_depth")
        p.add_argument("--even-max", dest="even_max")
        p.add_argument("--even-min", dest="even_min")
        p.add_argument("--alts", action="store_true", default=None,
                       help="expose alternates hidden in aalt as cvXX features")
        p.add_argument("--features", help="tag list or 'fonts.conf'")
        p.add_argument("--feature-target", dest="feature_target")
        p.add_argument("--no-feature-cmap", dest="feature_cmap", action="store_false", default=None,
                       help="keep the cmap as it is when features are baked (the alternates then stay "
                            "unhinted: FreeType's autohinter finds a glyph's script through the cmap)")
        p.add_argument("--feature-family", dest="feature_family")
        p.add_argument("--feature-suffix", dest="feature_suffix",
                       help="append to every family name (' Alt'), also where no feature applies")
        p.add_argument("--hint", help="ttfautohint preset: balanced, sharp, natural or light")
        p.add_argument("--nohint", action="store_true", default=None,
                       help="draw these families unhinted (hintnone) through a fontconfig snippet "
                            "the package ships: `fonttune hintconf --style none`")
        for k in ("mode", "min", "max", "limit", "xheight", "xsnap"):
            p.add_argument(f"--hint-{k}", dest=f"hint_{k}")
        p.add_argument("--gasp")
        p.add_argument("--check", help="report after the steps: basic or fontbakery")
        p.add_argument("--xheight", action="store_true", default=None,
                       help="report the sizes that keep the Regular's x-height")
        p.add_argument("--darken", help="report a stem-darkening curve for this ink gain (percent)")
        p.add_argument("--ask", action="store_true", help="prompt even when flags are given")
        p.add_argument("--no-ask", action="store_true")
        p.add_argument("--no-config", action="store_true", help="ignore ~/.config/fonttune/config.toml")
        p.add_argument("--save", action="store_true", help="write the final settings to config.toml")
    c.add_argument("--save-to", required=True, help="where to write the settings")
    r.add_argument("-o", "--out")
    r.add_argument("--in-place", action="store_true", help="edit the given fonts, no copy")
    r.add_argument("--only", default="", help="comma list of steps to run")
    r.add_argument("--skip", default="", help="comma list of steps to leave out")
    r.add_argument("-j", "--jobs", type=int, help="parallel fonts (default: all cores)")
    r.add_argument("--fonts-conf", help="fontconfig file for features=fonts.conf")
    r.add_argument("--features-match", default="", help="regex: only fonts.conf blocks whose family matches")
    r.add_argument("--feature-skip", action="append", default=[], metavar="TAG=REGEX[|WHY]",
                   help="do not bake TAG into fonts matching REGEX")
    r.add_argument("--dry-run", action="store_true", help="print the plan only")
    a = ap.parse_args(argv)

    if a.cmd == "steps":
        for k, d in STEPS:
            print(f"{k:13} {d}")
        return 0
    if a.cmd == "dev":
        return dev(a.action, a.path)
    if a.cmd == "hintconf":
        from . import hintconf
        if not all(x.strip() for x in a.exclude):
            die("--exclude takes a program name")
        hintconf.main(a.fonts, a.out, a.name, a.style, a.exclude)
        return 0
    if a.cmd == "run":
        if not a.in_place and not a.out:
            die("run needs -o OUT or --in-place")
        a.only, a.skip = parse_steps(a.only), parse_steps(a.skip)

    cfg = dict(DEFAULTS)
    if a.defaults:
        cfg.update(load_profile(a.defaults))
    fixed = bool(a.profile or a.config)
    if a.config:
        cfg.update(load_profile(a.config))
    elif not a.no_config and not a.profile and CONFIG.is_file():
        with open(CONFIG, "rb") as fh:
            cfg.update(tomllib.load(fh))
    if a.profile:
        cfg.update(load_profile(a.profile))
    given = env_layer()
    for k in DEFAULTS:
        v = getattr(a, k, None)
        if v is not None:
            given[k] = v
    cfg.update(given)
    for f in a.fonts:
        if not os.path.isfile(f):
            die(f"no such font: {f}")
    asked = bool(a.ask or (not a.no_ask and not fixed and sys.stdin.isatty()))
    if asked:
        from .prompts import ask_config
        fx = facts(a.fonts)
        cfg = ask_config(cfg, fx, set(given) if not a.ask else set())
    if a.save:
        save_config(cfg)
        print(f"fonttune: settings saved to {CONFIG}")
    if cfg["pixel_grid"] == "auto" and a.cmd == "run":
        cfg["pixel_grid"] = auto_ppem()
        print(f"fonttune: pixel_grid auto -> {cfg['pixel_grid']:g} ppem")
    if cfg["pixel_grid"] != "auto":
        cfg["pixel_grid"] = str(cfg["pixel_grid"]) if cfg["pixel_grid"] else ""
    cfg["trak"] = str(cfg["trak"]) if cfg["trak"] else ""
    if cfg["trak"] == "auto" and a.cmd == "run":
        cfg["trak"] = f"{auto_pt():g}"
        print(f"fonttune: trak auto -> bake at {cfg['trak']} pt")
    validate(cfg)
    if asked:
        from . import advice
        from .prompts import confirm
        if not confirm(advice.render(cfg, has_trak=fx["trak"])):
            die("aborted")
    if a.cmd == "configure":
        if cfg["hint"]:
            check_hint(cfg)
        save_config(cfg, a.save_to)
        print(f"fonttune: settings written to {a.save_to}")
        return 0
    try:
        run(cfg, a, a.fonts, a.out, a.dry_run)
    except subprocess.CalledProcessError as e:
        die(f"step failed: {' '.join(map(str, e.cmd[2:4]))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
