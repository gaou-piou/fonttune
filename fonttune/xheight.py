"""Which UI sizes keep a font's x-height: the hinted x-height per size.

Under hintslight (GTK4's default, Chromium, most of the desktop) FreeType's
autofitter rounds the x-height to whole pixels (up from .375, aflatin.c),
rescales the vertical axis to match, then snaps the other heights (capitals,
ascenders) on their own. The lowercase grows or shrinks by a different amount
at every size (Adwaita Sans: +7.7% at 17 px, -3.9% at 13.33 px) and against
the capitals too. CFF fonts are hinted by FreeType's CFF hinter instead (their
own blue zones), under every hint style. Sizes where both stay within --tolerance are listed as clean.

The x-height is read from the top of 'x', the cap height from 'H', on the
system FreeType (outline only: no rasterisation, no anti-aliasing guesswork).
A variable font with an opsz axis is measured at opsz = the size in points,
which is what Pango (1.56.2 and later) uses. --mode full measures what
hintmedium/hintfull run: the bytecode of a TrueType font (one without it is
autohinted there too, and is skipped), the CFF hinter for CFF.
"""
import argparse
import math
import os
import sys
import textwrap

from fontTools.ttLib import TTFont

from .ftrender import Renderer

DEFAULT_PT = [9, 9.5, 10, 10.5, 11, 11.5, 12, 12.5, 13, 13.5, 14]


def has_opsz(font):
    with TTFont(font, lazy=True, fontNumber=0) as t:   # face 0, like FreeType
        return "fvar" in t and any(a.axisTag == "opsz" for a in t["fvar"].axes)


def autohinted_at_full(font):
    """A TrueType font without bytecode: hintmedium/full is the autofitter again. CFF outlines
    have FreeType's CFF hinter under every hint style, so they are measured."""
    with TTFont(font, lazy=True, fontNumber=0) as t:   # face 0, like FreeType
        return "glyf" in t and not ("fpgm" in t or "prep" in t)


def table(font, sizes, mode="slight", r=None, scale=1.0):
    """-> [(ppem, exact x-height, hinted x-height, x change, x/H change)].

    Raises ValueError when the font has no 'x'. opsz (if any) follows ppem
    as points: ppem * 72/96 / scale."""
    own = r is None
    r = r or Renderer()
    opsz = has_opsz(font)
    try:
        rows = []
        for p in sizes:
            axes = {"opsz": p * 72 / 96 / scale} if opsz else None
            ex, eh, hx, hh = (r.extent(font, p, c, m, axes) for m in ("none", mode) for c in "xH")
            if not (ex and hx):
                raise ValueError(f"{font} has no 'x'")
            dx = hx[0] / ex[0] - 1
            dr = (hx[0] / hh[0]) / (ex[0] / eh[0]) - 1 if eh and hh else float("nan")
            rows.append((p, ex[0], hx[0], dx, dr))
        return rows
    finally:
        if own:
            r.close()


NEAR = 0.5   # pt: how far from the interface size a clean size still counts as an answer


def advise(now_pt, clean, dx, dr, where="the interface size"):
    """What to do when the size a family is used at is not clean: a clean size
    close by, else drawing the family unhinted (fonttune's nohint)."""
    near = [c for c in clean if abs(c - now_pt) <= NEAR + 1e-9]
    ratio = "" if math.isnan(dr) else f", lowercase against capitals {dr * 100:+.1f}%"
    head = (f"  at {where} ({now_pt:g} pt) the x-height changes {dx * 100:+.1f}%"
            f"{ratio}")
    if near:
        best = min(near, key=lambda c: abs(c - now_pt))
        return f"{head}: {best:g} pt is clean, {abs(best - now_pt):g} pt away"
    return (f"{head}, and no size within {NEAR:g} pt of it is clean. To keep the design at "
            f"the size you use, draw this family unhinted: nohint (FONTTUNE_NOHINT=true in "
            f"the fonttune packages; `fonttune hintconf --style none FONT...` writes the "
            f"fontconfig rule): the x-height then stays exact at every size")


def main(argv=None):
    from .cli import family
    from .system import text_scale, usage_pt, usage_sizes
    ap = argparse.ArgumentParser(prog="fonttune xheight", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("fonts", nargs="+")
    ap.add_argument("--pt", help="comma-separated point sizes (default 9 to 14 in half points)")
    ap.add_argument("--mode", choices=("slight", "full"), default="slight",
                    help="slight: autofitter (default); full: the font's bytecode")
    ap.add_argument("--tolerance", type=float, default=1.5,
                    help="largest x-height and x/H change still clean, percent (default 1.5)")
    a = ap.parse_args(argv)
    try:
        pts = [float(x) for x in a.pt.split(",")] if a.pt is not None else DEFAULT_PT
    except ValueError:
        ap.error("--pt takes numbers separated by commas")
    if not all(math.isfinite(p) and p > 0 for p in pts):
        ap.error("--pt sizes must be positive numbers")
    if not (math.isfinite(a.tolerance) and a.tolerance >= 0):
        ap.error("--tolerance must be a number, not negative")
    with Renderer() as r:
        bad = [f"{f} ({why})" for f in a.fonts if (why := r.unreadable(f))]
    if bad:
        ap.error(f"cannot read {', '.join(bad)}")
    scale = text_scale()
    usage = usage_sizes()
    sizes = [round(p * 96 / 72 * scale, 2) for p in pts]
    if not all(1 <= s < 10000 for s in sizes):
        ap.error("--pt sizes must come to 1 to 9999 pixels at this text scale")
    print(f"text-scaling-factor {scale:g}; mode {a.mode}\n")
    measured = 0
    with Renderer() as r:
        for f in a.fonts:
            print(os.path.basename(f) + (" (opsz = pt)" if has_opsz(f) else ""))
            with TTFont(f, lazy=True, fontNumber=0) as t:
                used, where = usage_pt(family(t), usage)
            now = round(used * 96 / 72, 4)
            print(f"  used at {used / scale:g} pt = {now:g} ppem: {where}")
            if a.mode == "full" and autohinted_at_full(f):
                print("  no bytecode (fpgm/prep): FreeType autohints it under full too\n")
                continue
            try:
                rows = table(f, sizes, a.mode, r, scale)
            except ValueError as e:
                print(f"  skipped: {e}\n")
                continue
            measured += 1
            print("      pt   ppem   x exact  x hinted  change   x/H")
            clean = []
            ok = lambda dx, dr: abs(dx) * 100 <= a.tolerance and abs(dr) * 100 <= a.tolerance  # noqa: E731
            for pt, (p, ex, hx, dx, dr) in zip(pts, rows):
                if ok(dx, dr):
                    clean.append(pt)
                mark = (" clean" if ok(dx, dr) else "") + (" <- now" if abs(p - now) < 0.01 else "")
                ratio = "   n/a" if math.isnan(dr) else f"{dr * 100:+5.1f}%"
                print(f"  {pt:6g} {p:6g}  {ex:8.2f}  {hx:8.2f}  {dx * 100:+5.1f}%  {ratio}{mark}")
            print(f"  clean sizes: {', '.join(f'{c:g} pt' for c in clean) or 'none'}")
            at = [row for row in rows if abs(row[0] - now) < 0.01] or table(f, [now], a.mode, r, scale)
            if not ok(*at[0][3:5]):
                print(textwrap.fill(advise(now * 72 / 96 / scale, clean, at[0][3], at[0][4],
                                           "the size it is used at"),
                                    78, subsequent_indent="  "))
            print()
    print("change: hinted against exact x-height; x/H: lowercase against capitals (n/a: no 'H'). "
          + ("Only text hinted this way is affected (GTK4 automatic = hintslight)."
             if a.mode == "slight" else "Only text drawn with hintmedium/hintfull runs the bytecode (CFF fonts are hinted "
             "by the CFF hinter under every hint style)."))
    return 0 if measured else 1


if __name__ == "__main__":
    sys.exit(main())
