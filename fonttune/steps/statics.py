#!/usr/bin/env python3
"""Cut static instances out of variable fonts, with proper RIBBI naming.

Usage:
  statics.py -o OUTDIR --family NAME [--suffix S] [--weights "300 400 ..."]
             [--axis TAG=VALUE ...] [--regular-wght N|auto] [--no-scale]
             [--fit-ppem 16] [--fit-tolerance 0.25] VF.ttf [VF.ttf ...]

Why
---
font-patcher drops fvar/gvar, some programs cannot use variable fonts, and a
static is hinted on its own: ttfautohint takes its blue zones from that exact
weight instead of from the default master.

fontTools' instancer can name instances from STAT, but static families need the
RIBBI split (nameID 1/2 vs 16/17), so names, style bits and italic metadata are
written here:

  nameID 1/2     RIBBI family + style ("Akt SemiBold" / "Italic")
  nameID 16/17   typographic family + subfamily ("Akt" / "SemiBold Italic")
  nameID 3/4/6   unique ID, full name, PostScript name
  OS/2           usWeightClass, usWidthClass (wdth pin), fsSelection
                 ITALIC/BOLD/REGULAR (USE_TYPO_METRICS / WWS are kept)
  head.macStyle, post.italicAngle and hhea caret slope for italics

--axis pins any other axis (opsz=14, wdth=75, FLAR=100, slnt=-10 ...); axes not
given stay at their default. opsz=auto is the GNOME interface font size in
points, without text-scaling-factor (GTK scales through the resolution):
Pango (1.56.2 and later) sets opsz to the point size when it draws a variable
font, outlines included, so statics cut there look like the VF does in the UI (Roboto
Flex at 12 pt / 16 px: opsz 14 instead of 12 is 2.3% less ink, 1.2% narrower).
A pin outside the axis range is clamped to it. A font counts as italic when slnt is pinned to a
non-zero value, when its ital axis (if it has one) is at a non-zero value, or,
without an ital axis, when the input font is already italic (fsSelection /
italicAngle).
A CFF2 source gives static CFF fonts, written as .otf (TrueType sources: .ttf).
Their glyph names are lost when the source has several FontDicts: such a CFF font
must be CID-keyed, and its post table must be 3.0 (no names).

--suffix is appended to the family ("Condensed", "Flare") so fontconfig never
mixes widths or voices in one family.

--regular-wght N (at least 100 and below 700; or "auto": measured with
fit_weight.py) cuts the Regular at wght N instead of 400 and, unless --no-scale, re-spaces the weights below 700
linearly (400-700, and the lighter ones from the axis minimum, at least 100,
to 400) so the family stays evenly stepped; the files are still named as the
standard weights. A weight the axis does not reach is skipped, with a line.
"""
import argparse
import math
import os
import sys

from fontTools.cffLib.specializer import (commandsToProgram, generalizeCommands,
                                          programToCommands, specializeCommands)
from fontTools.misc.psCharStrings import T2OutlineExtractor
from fontTools.pens.recordingPen import RecordingPen
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import OverlapMode, instantiateVariableFont

WEIGHTS = {100: "Thin", 200: "ExtraLight", 300: "Light", 400: "Regular",
           500: "Medium", 600: "SemiBold", 700: "Bold", 800: "ExtraBold",
           900: "Black", 1000: "ExtraBlack"}
WIDTH_CLASS = {25: 1, 50: 1, 62.5: 2, 75: 3, 87.5: 4, 100: 5, 112.5: 6,
               125: 7, 150: 8, 151: 8}
FS_ITALIC, FS_BOLD, FS_REGULAR = 1 << 0, 1 << 5, 1 << 6


def num(s, prog="statics"):
    try:
        v = float(s)
    except ValueError:
        v = math.nan
    if not math.isfinite(v):
        sys.exit(f"{prog}: not a number: {s!r}")
    return int(v) if v.is_integer() else v


def cut_for(w, regular, scale, lightest=100):
    """wght to cut for the standard weight w when Regular is cut at `regular`.

    The weights below Regular are re-spaced from `lightest`, the axis minimum (at
    least 100), so that the axis ends keep their weight."""
    if regular is None or regular == 400:
        return w
    if w == 400:
        return regular
    if not scale or w >= 700:
        return w
    if w < 400:
        if lightest >= 400:          # no lighter weight to re-space
            return w
        return round(lightest + (w - lightest) * (regular - lightest) / (400 - lightest))
    return round(regular + (w - 400) * (700 - regular) / 300)


def ui_pt():
    """GNOME interface font size in points (fonttune.system; 12 when unreadable)."""
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    from fonttune.system import font_pt
    pt = font_pt()
    print(f"statics: opsz auto: {pt:g} (interface font size in points)")
    return pt


def parse_pins(items, prog="statics"):
    """{tag: value} from the --axis TAG=VALUE arguments (opsz=auto: the UI size)."""
    pins = {}
    for item in items:
        tag, _, val = item.partition("=")
        if not tag or not val:
            sys.exit(f"{prog}: --axis wants TAG=VALUE, got {item!r}")
        pins[tag] = ui_pt() if (tag, val.lower()) == ("opsz", "auto") else num(val, prog)
    return pins


def clamp_pins(path, pins, prog="statics"):
    """Pins clamped to path's axis ranges (noted once); exits on a bad pin.

    Called for every font before anything is written."""
    with TTFont(path, lazy=True) as font:
        if "fvar" not in font:
            sys.exit(f"{prog}: {path} is not a variable font")
        axes = {ax.axisTag: (ax.minValue, ax.maxValue) for ax in font["fvar"].axes}
    for tag in pins:
        if tag not in axes:
            sys.exit(f"{prog}: {path} has no {tag} axis (has {', '.join(axes)})")
    if "wght" not in axes:
        sys.exit(f"{prog}: {path} has no wght axis")
    clamped = {t: min(max(v, axes[t][0]), axes[t][1]) for t, v in pins.items()}
    for t in pins:
        if clamped[t] != pins[t]:
            print(f"{prog}: {t}={pins[t]:g} is outside {axes[t][0]:g}-{axes[t][1]:g} "
                  f"in {os.path.basename(path)}, using {clamped[t]:g}")
    for tag in ("slnt", "ital"):
        if pins.get(tag) and not clamped[tag]:
            sys.exit(f"{prog}: {tag}={pins[tag]:g} clamps to 0 in {path}, which would "
                     "overwrite the upright")
    return clamped


MOVETO_ARGS = {"rmoveto": 2, "hmoveto": 1, "vmoveto": 1}


def point_masks(charstring):
    """-> ({segment end: hint mask}, {segment start: hint mask}) of a desubroutinized
    charstring with hint substitutions."""
    ends, starts, current, at = {}, {}, [None], [(0, 0)]

    class Extractor(T2OutlineExtractor):
        def op_hintmask(self, index):
            current[0], index = super().op_hintmask(index)
            return current[0], index

    class Pen(RecordingPen):
        def _keep(self, *points):
            x, y = points[-1]
            start, at[0] = at[0], (round(x), round(y))
            if current[0]:
                ends.setdefault(at[0], current[0])
                starts.setdefault(start, current[0])

        moveTo = lineTo = curveTo = _keep

    private = charstring.private
    extractor = Extractor(Pen(), getattr(private, "Subrs", []), charstring.globalSubrs,
                          private.nominalWidthX, private.defaultWidthX)
    extractor.execute(charstring)
    return ends, starts


def with_hints(old, new):
    """new's outline with old's stem hints and hint substitutions (both desubroutinized).

    Merging overlaps only removes edges, so every stem still is where it was. A point takes
    the mask it had; one created at an intersection takes that of the segment that started
    where its own starts, or keeps the one in force."""
    ends, starts = point_masks(old)
    program = old.program
    start = next(i for i, t in enumerate(program) if t in MOVETO_ARGS)
    head = program[:start - MOVETO_ARGS[program[start]]]      # width, stems, first mask
    current = head[-1] if len(head) > 1 and head[-2] == "hintmask" else None
    out, run, x, y = list(head), [], 0, 0
    for op, args in generalizeCommands(programToCommands(new.program)):
        if op in ("", "endchar"):       # the width is in head
            continue
        points = args if op == "rrcurveto" else args[-2:]
        before = (round(x), round(y))
        x, y = x + sum(points[0::2]), y + sum(points[1::2])
        mask = ends.get((round(x), round(y))) or starts.get(before) or current
        if mask != current:
            out += commandsToProgram(specializeCommands(run, generalizeFirst=False))
            out += ["hintmask", mask]
            run, current = [], mask
        run.append((op, args))
    return out + commandsToProgram(specializeCommands(run, generalizeFirst=False)) + ["endchar"]


def remove_cff_overlaps(font):
    """Merge the overlapping contours of a static CFF font and keep its hinting.

    removeOverlaps drops the blue zones and stem widths by default, and redraws each glyph
    it merges without hints: FreeType then no longer aligns them."""
    from fontTools.ttLib.removeOverlaps import removeOverlaps
    cff = font["CFF "].cff
    cff.desubroutinize()
    strings = cff.topDictIndex[0].CharStrings
    before = {name: strings[name] for name in font.getGlyphOrder()}
    removeOverlaps(font, removeHinting=False)
    for name, old in before.items():
        if strings[name] is not old:
            old.decompile()
            strings[name].program = with_hints(old, strings[name])


def make_static(path, outdir, family, suffix, weight, cut, pins):
    """pins: already clamped by clamp_pins()."""
    font = TTFont(path)
    axes = {ax.axisTag: ax for ax in font["fvar"].axes}
    wax = axes.get("wght")
    if wax is None:
        sys.exit(f"statics: {path} has no wght axis")
    if not wax.minValue <= cut <= wax.maxValue:
        # this master does not reach that weight
        print(f"statics: skipped {WEIGHTS[weight]} ({weight}): wght {cut:g} is outside "
              f"{wax.minValue:g}-{wax.maxValue:g} in {os.path.basename(path)}")
        return None
    italic_src = bool(font["OS/2"].fsSelection & FS_ITALIC) or font["post"].italicAngle != 0
    limits = {t: a.defaultValue for t, a in axes.items()}
    limits.update(pins)
    limits["wght"] = cut
    # an ital axis says which of the two this instance is, whatever the source's
    # flags say about its default
    ital = limits.get("ital")
    italic = italic_src if ital is None else bool(ital)
    italic = italic or bool(pins.get("slnt", 0))
    # REMOVE merges overlapping contours. The default (KEEP_AND_SET_FLAGS) marks
    # every glyph OVERLAP_SIMPLE, and FreeType renders such glyphs with 4x4
    # oversampling: slower and slightly different coverage at the joins.
    # a CFF2 source gives a static CFF font: CFF2 is the variable-font form, which
    # ttfautohint and much else cannot read in a static
    cff2 = "CFF2" in font
    font = instantiateVariableFont(
        font, limits, updateFontNames=False, downgradeCFF2=cff2,
        overlap=OverlapMode.KEEP_AND_DONT_SET_FLAGS if cff2 else OverlapMode.REMOVE)
    if cff2:
        remove_cff_overlaps(font)
    if "STAT" in font:
        # a static font does not need STAT (and `trak = "stat"` adds one)
        del font["STAT"]

    fam = family + (" " + suffix if suffix else "")
    wname = WEIGHTS[weight]
    sub = ("Italic" if italic else "Regular") if weight == 400 else wname + (" Italic" if italic else "")
    ribbi = weight in (400, 700)
    fam1 = fam if ribbi else f"{fam} {wname}"
    sub2 = (("Bold " if weight == 700 else "") + ("Italic" if italic else "")).strip() or "Regular"
    ps = fam.replace(" ", "") + "-" + sub.replace(" ", "")
    vendor = (font["OS/2"].achVendID or "").strip() or "FTUN"
    ver = (font["name"].getDebugName(5) or "Version 1.0").replace("Version ", "").split(";")[0]

    name = font["name"]
    # IDs >= 256 that nothing references any more (axis, instance and STAT names) and
    # 25 describe axes this font no longer has; the labels of stylistic sets, character
    # variants, `size` and CPAL entries stay, or a later step would reuse their IDs
    name.removeUnusedNames(font)
    name.removeNames(nameID=25)
    for nid, val in ((1, fam1), (2, sub2), (3, f"{ver};{vendor};{ps}"),
                     (4, f"{fam} {sub}"), (6, ps), (16, fam), (17, sub)):
        name.removeNames(nameID=nid)
        if nid in (16, 17) and ribbi and (fam1, sub2) == (fam, sub):
            continue
        name.setName(val, nid, 3, 1, 0x409)
        name.setName(val, nid, 1, 0, 0)

    os2 = font["OS/2"]
    os2.usWeightClass = weight
    if "wdth" in pins:
        os2.usWidthClass = WIDTH_CLASS[min(WIDTH_CLASS, key=lambda k: abs(k - pins["wdth"]))]
    sel = os2.fsSelection & ~(FS_ITALIC | FS_BOLD | FS_REGULAR)
    if italic:
        sel |= FS_ITALIC
    if weight == 700:
        sel |= FS_BOLD
    if not italic and weight != 700:
        sel |= FS_REGULAR
    os2.fsSelection = sel
    font["head"].macStyle = (1 if weight == 700 else 0) | (2 if italic else 0)
    if "slnt" in pins:
        font["post"].italicAngle = float(pins["slnt"])
    if not italic:
        font["post"].italicAngle = 0
    angle = -font["post"].italicAngle
    hhea = font["hhea"]
    if italic and angle:
        hhea.caretSlopeRise = font["head"].unitsPerEm
        hhea.caretSlopeRun = round(hhea.caretSlopeRise * math.tan(math.radians(angle)))
        hhea.caretOffset = 0
    else:
        hhea.caretSlopeRise, hhea.caretSlopeRun = 1, 0
    if "CFF " in font:          # CFF carries its own copy of the names
        cff = font["CFF "].cff
        cff.fontNames = [ps]
        top = cff.topDictIndex[0]
        top.FamilyName, top.FullName = (v.encode("latin-1", "replace").decode("latin-1")
                                        for v in (fam, f"{fam} {sub}"))
        top.Weight = wname
    out = os.path.join(outdir, ps + (".otf" if "CFF " in font else ".ttf"))
    font.save(out)
    print(f"  {fam1:28s} {sub2:12s} (wght {cut:g})")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("-o", "--outdir", required=True)
    ap.add_argument("--family", required=True)
    ap.add_argument("--suffix", default="")
    ap.add_argument("--weights", default="100 200 300 400 500 600 700 800 900")
    ap.add_argument("--axis", action="append", default=[], metavar="TAG=VALUE")
    ap.add_argument("--regular-wght", default="")
    ap.add_argument("--no-scale", action="store_true")
    ap.add_argument("--fit-ppem", type=float, default=16.0)
    ap.add_argument("--fit-tolerance", type=float, default=0.25)
    ap.add_argument("fonts", nargs="+")
    a = ap.parse_args(argv)

    pins = parse_pins(a.axis)
    weights = [num(w) for w in a.weights.split()]
    for w in weights:
        if w not in WEIGHTS:
            sys.exit(f"statics: weight {w} is not one of {sorted(WEIGHTS)}")
    per_font = {path: clamp_pins(path, pins) for path in a.fonts}
    lightest = {}
    for path in a.fonts:
        with TTFont(path, lazy=True) as font:
            lightest[path] = max(100, next(ax.minValue for ax in font["fvar"].axes
                                           if ax.axisTag == "wght"))
    regular = None
    if a.regular_wght:
        if a.regular_wght == "auto":
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import fit_weight
            best = fit_weight.best_regular(a.fonts[0], a.fit_ppem, a.fit_tolerance,
                                           per_font[a.fonts[0]])
            if best and best != 400:
                print(f"statics: regular-wght auto: bars fit at wght {best} ({a.fit_ppem:g} ppem)")
                regular = best
            else:
                print("statics: regular-wght auto: 400 already fits (or nothing does); unchanged")
        else:
            regular = num(a.regular_wght)
            # from Bold up the re-spaced Medium and SemiBold would reach or pass Bold
            if not 100 <= regular < 700:
                sys.exit("statics: --regular-wght must be at least 100 and below 700 (Bold)")
        if regular and 400 not in weights:
            weights = [400] + weights
    os.makedirs(a.outdir, exist_ok=True)
    made = 0
    for path in a.fonts:
        for w in weights:
            if make_static(path, a.outdir, a.family, a.suffix, w,
                           cut_for(w, regular, not a.no_scale, lightest[path]),
                           per_font[path]):
                made += 1
    if not made:
        sys.exit("statics: no instance produced")
    return 0


if __name__ == "__main__":
    sys.exit(main())
