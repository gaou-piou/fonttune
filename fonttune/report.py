"""After the steps: the reports chosen with `check`, `darken` and `xheight`.

They read the built fonts and print what they measured; they never change a
font and never stop the run (a failing report is printed and skipped).
xheight measures each family's upright closest to Regular (that is the one text
is mostly drawn with); darken, whose curve is for the whole system, one such
font that has no darkening baked in.
"""
import os
import sys

from fontTools.ttLib import TTFont

from .outlines import is_collection


def regular(fonts):
    """The upright font whose usWeightClass is closest to 400, of normal width on a tie."""
    def key(f):
        try:
            with TTFont(f, lazy=True, fontNumber=0) as t:
                os2 = t["OS/2"]
                italic = bool(os2.fsSelection & 1) or t["post"].italicAngle != 0
                return (italic, abs(os2.usWeightClass - 400), abs(os2.usWidthClass - 5), str(f))
        except Exception:  # noqa: BLE001 - unreadable fonts go last
            return (True, 10 ** 6, 10, str(f))
    return min(fonts, key=key)


MAX_FAMILIES = 8   # above this, xheight measures only the families GNOME uses


def families(fonts):
    """-> {family: its upright closest to Regular}, by family name."""
    from .cli import family
    found = {}
    for f in fonts:
        try:
            with TTFont(f, lazy=True, fontNumber=0) as t:
                name = family(t)
        except Exception:  # noqa: BLE001 - unreadable fonts are the steps' to report
            continue
        found.setdefault(name, []).append(f)
    return {name: regular(found[name]) for name in sorted(found)}


def readable(fonts):
    """fonts without those that cannot be measured (bitmap emoji, a broken table), each
    named: one of them would make xheight fail for all, or be picked for darken."""
    try:
        from .ftrender import Renderer
        from .xheight import has_opsz
        with Renderer() as r:
            why = {}
            for f in fonts:
                try:
                    if reason := r.unreadable(f):
                        why[f] = reason
                    else:
                        has_opsz(f)
                except Exception as e:  # noqa: BLE001 - that font is left out
                    why[f] = str(e)
    except Exception:  # noqa: BLE001 - no freetype-py: the report itself says so
        return fonts
    for f, w in why.items():
        name = os.path.basename(f).encode(errors="replace").decode()
        print(f"\nfonttune: {name} not measured: {w}")
    return [f for f in fonts if f not in why]


def measured(fonts):
    """The fonts xheight measures: one per family, or, for a package of very many,
    those of the families GNOME uses (failing that, one font)."""
    from .system import usage_pt, usage_sizes
    if not fonts:
        return []
    regs = families(fonts)
    if len(regs) <= MAX_FAMILIES:
        return list(regs.values()) or [regular(fonts)]
    sizes = usage_sizes()
    used = [f for name, f in regs.items() if usage_pt(name, sizes)[1] != usage_pt("", [])[1]]
    why = "only those GNOME uses are"
    if not used:
        used, why = [regular(list(regs.values()))], "GNOME uses none of them, so only one is"
    if len(regs) > len(used):
        print(f"\nfonttune xheight: {len(regs) - len(used)} more families not measured ({why}); "
              "run `fonttune xheight FONT` for one of them")
    return used


def unbaked(fonts):
    """The fonts darken can measure: those without darkening baked in."""
    try:
        from .darken import baked
    except Exception:  # noqa: BLE001 - no freetype-py: the report itself says so
        return fonts

    def clean(f):
        try:
            return not baked(f)
        except Exception:  # noqa: BLE001 - let the report say what is wrong with it
            return True
    return [f for f in fonts if clean(f)]


def _call(title, module, argv, note=""):
    print(f"\n══ fonttune {title} ══", flush=True)
    if note:
        print(f"note: {note}\n", flush=True)
    try:
        from importlib import import_module
        import_module(f"{__package__}.{module}").main(argv)
    except SystemExit as e:  # argparse printed why and exits with a number
        if isinstance(e.code, str):
            print(f"  {e.code}")
    except Exception as e:  # noqa: BLE001 - a report must not fail the build
        print(f"  {module} skipped: {type(e).__name__}: {e}")
    sys.stdout.flush()


NOHINT_XHEIGHT = ("nohint is on: with its snippet enabled these families are drawn unhinted "
                  "and keep the exact x-height at every size; the table is what hintslight "
                  "does with the snippet off.")
NOHINT_DARKEN = ("nohint is on: with its snippet enabled these families are unhinted and the "
                 "curve does not reach the TrueType ones (CFF ones are still darkened if the "
                 "Regular is CFF); it still applies to every other font.")


def wanted(cfg):
    return [k for k in ("check", "xheight", "darken") if cfg.get(k) not in (False, "", None)]


def run(cfg, fonts, hs):
    """fonts: the built fonts; hs: the desktop hint style (system.hintstyle())."""
    fonts = [str(f) for f in fonts]
    if not fonts or not wanted(cfg):
        return
    if cfg.get("check"):
        _call("check", "check", [*fonts, *(["--fontbakery"] if cfg["check"] == "fontbakery" else [])])
    if not (cfg.get("xheight") or cfg.get("darken")):
        return
    single = [f for f in fonts if not is_collection(f)]
    if not single:
        for name in ("xheight", "darken"):
            if cfg.get(name):
                print(f"\nfonttune {name}: skipped: it measures a single font, and these are all "
                      "collections")
        return
    single = readable(single)
    if not single:
        return
    if cfg.get("xheight") and (picked := measured(single)):
        # the bytecode runs only when there is one and the desktop hints at medium/full
        mode = "full" if cfg.get("hint") and hs in ("medium", "full") else "slight"
        _call(f"xheight ({mode})", "xheight", [*picked, "--mode", mode], NOHINT_XHEIGHT
              if cfg.get("nohint") else "")
    if cfg.get("darken"):
        if plain := unbaked(single):
            if len(plain) < len(single):
                print(f"\nfonttune darken: {len(single) - len(plain)} of these fonts have darkening "
                      "baked in (bake_darkening): the system-wide curve would darken them twice")
            _call("darken", "darken", [regular(plain), "--ink", str(cfg["darken"])], NOHINT_DARKEN
                  if cfg.get("nohint") else "")
        else:
            print("\nfonttune darken: skipped: darkening is baked into these fonts (bake_darkening), "
                  "so a curve for them would darken them twice")
