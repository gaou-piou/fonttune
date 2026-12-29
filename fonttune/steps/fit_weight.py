#!/usr/bin/env python3
"""Find the Regular weight whose horizontal bars land on whole pixels.

With ttfautohint stem-width-mode 'nnn' (and FreeType's v40 interpreter, which
only hints y) a horizontal bar keeps its design thickness. At 16 ppem a 1.33px
bar is one solid row plus a faint one (blurry); a 1.1-1.2px bar is practically
one clean row. Snapping bars harder (nns/sss) breaks the stroke ratio instead,
so the remaining lever is the weight itself.

This script measures the bars (the '=' glyph) and the vertical stems (the 'l'
glyph) straight from the outlines of instances cut along the wght axis. No
rasteriser is needed: with nnn the pixel thickness is thickness * ppem / upem.
It prints a table and the wght closest to --base that puts the bar within
--tolerance of a whole number of pixels.

  fit_weight.py [--ppem 16] [--tolerance 0.25] [--base 400] [--lo 100]
                [--bar-glyph equal] [--stem-glyph l] [--axis TAG=VALUE ...]
                [--quiet] FONT.ttf

--quiet prints only the wght (for scripts). Exit 1 if no weight fits.
Works for any font with a 'wght' axis. --axis pins other axes (opsz=14,
wdth=75 ..., as for statics, clamped to the axis range); measure the design you
are going to cut. Axes not given stay at their defaults.
"""
import argparse
import contextlib
import math
import os
import sys

from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont


def contour_boxes(font, name, shear=0.0):
    """Bounding box of each contour, with x unslanted by shear (so that the width of a
    slanted stem is its stroke, not stroke plus lean)."""
    gs = font.getGlyphSet()
    pen = DecomposingRecordingPen(gs)
    gs[name].draw(pen)
    boxes, pts = [], []
    for op, args in pen.value:
        pts += [p for p in args if p]
        if op in ("closePath", "endPath"):
            if pts:
                xs, ys = [x + y * shear for x, y in pts], [p[1] for p in pts]
                boxes.append((min(xs), min(ys), max(xs), max(ys)))
            pts = []
    return boxes


def measure(vf_path, wght, bar_glyph, stem_glyph, pins=None):
    pins = pins or {}
    f = instantiateVariableFont(TTFont(vf_path), {**pins, "wght": wght}, inplace=False)
    shear = math.tan(math.radians(pins.get("slnt", f["post"].italicAngle)))
    cmap = f.getBestCmap()
    upem = f["head"].unitsPerEm

    def glyph(g):
        return cmap[ord("=")] if g == "equal" else (g if g in f.getGlyphOrder() else cmap[ord(g)])

    bars = contour_boxes(f, glyph(bar_glyph))
    stems = contour_boxes(f, glyph(stem_glyph), shear)
    bar = min(b[3] - b[1] for b in bars)       # thickness of one bar
    stem = min(s[2] - s[0] for s in stems)     # width of the stem
    return bar / upem, stem / upem


def rows_for(font, ppem, base=400, lo=100, step=5, bar_glyph="equal", stem_glyph="l",
             pins=None):
    """{wght: (bar px, stem px)} from base down to lo, at the pins of the other axes
    (already clamped). Empty when the axis starts above base."""
    axes = {x.axisTag: x for x in TTFont(font)["fvar"].axes}
    if "wght" not in axes:
        raise SystemExit("fit_weight: no wght axis")
    lo = max(lo, int(axes["wght"].minValue))
    if lo > base:
        return {}
    # Instancing is slow: cut every 50 units and interpolate in between
    # (stroke thickness is close to linear in wght within an axis segment).
    knots = sorted({base, lo, *range((lo + 49) // 50 * 50, base, 50)})
    meas = {w: measure(font, w, bar_glyph, stem_glyph, pins) for w in knots}

    def interp(w, i):
        if w in meas:
            return meas[w][i]
        for k0, k1 in zip(knots, knots[1:]):
            if k0 <= w <= k1:
                t = (w - k0) / (k1 - k0)
                return meas[k0][i] + t * (meas[k1][i] - meas[k0][i])

    return {w: (interp(w, 0) * ppem, interp(w, 1) * ppem)
            for w in range(base, lo - 1, -step)}


def pick(rows, tolerance):
    for w, (bar, _stem) in rows.items():  # descending from base: first fit wins
        n = round(bar)
        if n >= 1 and abs(bar - n) <= tolerance:
            return w
    return None


def best_regular(font, ppem=16.0, tolerance=0.25, pins=None):
    return pick(rows_for(font, ppem, pins=pins), tolerance)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("font")
    ap.add_argument("--ppem", type=float, default=16.0)
    ap.add_argument("--tolerance", type=float, default=0.25)
    ap.add_argument("--base", type=int, default=400)
    ap.add_argument("--lo", type=int, default=100)
    ap.add_argument("--step", type=int, default=5)
    ap.add_argument("--bar-glyph", default="equal")
    ap.add_argument("--stem-glyph", default="l")
    ap.add_argument("--axis", action="append", default=[], metavar="TAG=VALUE")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()

    pins = {}
    if a.axis:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import statics
        with contextlib.redirect_stdout(sys.stderr):    # --quiet prints only the wght
            pins = statics.clamp_pins(a.font, statics.parse_pins(a.axis, "fit_weight"),
                                      "fit_weight")

    base = a.base
    rows = rows_for(a.font, a.ppem, base, a.lo, a.step, a.bar_glyph, a.stem_glyph, pins)
    if not rows:
        sys.exit(f"fit_weight: the wght axis of {a.font} starts above {base}")
    lo = min(rows)
    best = pick(rows, a.tolerance)

    if a.quiet:
        if best is None:
            sys.exit(1)
        print(best)
        return
    print(f"{a.font}: bars/stems at {a.ppem:g} ppem (nnn keeps design thickness)")
    print("  wght   bar px  stem px  bar/stem  bar off-grid")
    for w, (bar, stem) in rows.items():
        mark = "  <-- fit" if w == best else ""
        if w % 50 == 0 or w == best or w == base:
            print(f"  {w:4d}   {bar:5.2f}   {stem:5.2f}    {bar/stem:4.2f}      "
                  f"{abs(bar - round(bar)):4.2f}{mark}")
    if best is None:
        print(f"no wght in {lo}-{base} puts the bar within {a.tolerance}px of a whole pixel")
        sys.exit(1)
    print(f"recommended Regular wght: {best}  (ink {rows[best][1]/rows[base][1]:.0%} of wght {base})")


if __name__ == "__main__":
    main()
