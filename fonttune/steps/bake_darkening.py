#!/usr/bin/env python3
"""Draw FreeType's stem darkening into CFF outlines, so every program shows the same weight.

The problem
-----------
FreeType can thicken thin stems at small sizes (FREETYPE_PROPERTIES,
no-stem-darkening=0). GTK and Firefox do it; Chromium and Electron never do, so
the same font looks thinner there. Chromium also draws at whole pixel sizes
(11 pt is 14.67 px, Chromium uses 15) and, without darkening, FreeType boosts
the x-height at small sizes: the letters come out taller too.

What this does, per CFF font
----------------------------
  * widens every glyph's vertical stems by the amount that gives the font at
    --ppem the ink FreeType's darkening gives it now (found by rendering with the
    system FreeType, per FontDict);
  * declares a stem width (StdVW) so large that FreeType no longer darkens the
    vertical stems. Horizontal stems it still darkens, whatever the font says: the
    widening is chosen so that both kinds of program land around today's weight;
  * lowers BlueScale where x-height or capitals would otherwise take other rows at
    Chromium's size, trying each value on FreeType and keeping round letters level
    with flat ones below 24 px. With --all-sizes it takes the value under which they
    differ at the fewest sizes from 11 to 32 px (none for Manrope); what is left the
    step lists.

Heights, advance widths and horizontal hints stay. Only what a font can decide
is covered: subpixel or grayscale antialiasing and the pixel size stay the
program's choice. Darkening fades out at large sizes, the drawn weight does not:
headings come out bolder than before. TrueType and CFF2 fonts are left as they
are.

Usage:  bake_darkening.py --ppem 14.67 [--all-sizes] FONT...   (edited in place)
"""
import argparse
import ctypes
import math
import os
import re
import sys
import tempfile
from pathlib import Path

from fontTools.misc.psCharStrings import T2CharString, T2OutlineExtractor
from fontTools.pens.boundsPen import BoundsPen
from fontTools.subset import Options, Subsetter
from fontTools.ttLib import TTFont

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from freetype.ft_enums import FT_LOAD_RENDER  # noqa: E402
from freetype.ft_structs import FT_Face, FT_GlyphSlot, FT_Outline, FT_Vector  # noqa: E402

from fonttune.darken import renderer  # noqa: E402
from fonttune.ftrender import MODES  # noqa: E402

STOCK = [500, 400, 1000, 275, 1667, 275, 2333, 0]     # FreeType's darkening curve
LOAD = MODES["slight"] & ~FT_LOAD_RENDER          # light hinting; rendered after widening
SAMPLE = ("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
          "αβγδεζηθικλμνξοπρστυφχψωабвгдежзиклмнопрстуфх")
SAMPLE_SIZE = 80
SIZES = range(11, 33)     # px: where --all-sizes keeps the heights
SUPPRESS_UP_TO = 24       # px: below it round letters stay level with flat ones


# --- charstrings -------------------------------------------------------------

class LogPen:
    """Appends the path segments of a charstring to log."""

    def __init__(self, log):
        self.log = log

    def moveTo(self, p):
        self.log.append(("move", [p]))

    def lineTo(self, p):
        self.log.append(("line", [p]))

    def curveTo(self, *points):
        self.log.append(("curve", list(points)))

    def closePath(self):
        pass

    endPath = closePath

    def addComponent(self, name, transform):
        self.log.append(("component", name))


class Recorder(T2OutlineExtractor):
    """Interprets a charstring into its hints, hint masks and path, in order."""

    def __init__(self, charstring):
        private = charstring.private
        self.log = []
        super().__init__(LogPen(self.log), getattr(private, "Subrs", []), charstring.globalSubrs,
                         private.nominalWidthX, private.defaultWidthX, private)
        self.execute(charstring)

    def stems(self, operator):
        args = self.popallWidth()
        self.hintCount += len(args) // 2
        if args:
            self.log.append((operator, list(args)))

    def op_hstem(self, index):
        self.stems("hstem")

    def op_vstem(self, index):
        self.stems("vstem")

    def op_hstemhm(self, index):
        self.stems("hstemhm")

    def op_vstemhm(self, index):
        self.stems("vstemhm")

    def op_hintmask(self, index, operator="hintmask"):
        if not self.hintMaskBytes:
            self.stems("vstemhm")           # vertical stems left on the stack
            self.hintMaskBytes = (self.hintCount + 7) // 8
        mask, index = self.callingStack[-1].getBytes(index, self.hintMaskBytes)
        self.log.append((operator, mask))
        return mask, index

    def op_cntrmask(self, index):
        return self.op_hintmask(index, "cntrmask")


def widened_stems(args, amount):
    """Vertical stem hints (deltas) with every stem amount wider around its centre."""
    out, old, new = [], 0, 0
    for start, size in zip(args[::2], args[1::2]):
        low = old + start
        old = low + size
        left = round(low - amount / 2)
        width = round(size + amount) if size > 0 else size
        out += [left - new, width]
        new = left + width
    return out


def program(log, width, private):
    """A flat charstring from a Recorder log."""
    out = [] if width == private.defaultWidthX else [width - private.nominalWidthX]
    x = y = 0
    for kind, value in log:
        if kind in ("hstem", "vstem", "hstemhm", "vstemhm"):
            out += [*value, kind]
        elif kind in ("hintmask", "cntrmask"):
            out += [kind, value]
        else:
            for px, py in value:
                out += [px - x, py - y]
                x, y = px, py
            out.append({"move": "rmoveto", "line": "rlineto", "curve": "rrcurveto"}[kind])
    return [*out, "endchar"]


# --- outlines ----------------------------------------------------------------

def area(contour):
    """Twice the signed area of the control polygon."""
    return sum(x0 * y1 - x1 * y0 for (x0, y0, _), (x1, y1, _) in zip(contour, contour[1:] + contour[:1]))


def against_the_outline(contours):
    """Indexes of the contours of separate shapes drawn the wrong way round. FreeType decides
    the direction once per glyph, so such a shape (Nerd Fonts icons) would get thinner.

    Contours whose boxes meet form one shape, with its counters and crossing strokes; a shape
    is turned as a whole, when its largest contour runs against the glyph."""
    boxes = [(min(x for x, _, _ in c), min(y for _, y, _ in c),
              max(x for x, _, _ in c), max(y for _, y, _ in c)) for c in contours]
    areas = [area(c) for c in contours]
    total = sum(areas)
    left, flip = set(range(len(contours))), set()
    while left:
        shape = [left.pop()]
        for i in shape:                                   # grows while it is walked
            a0, b0, a1, b1 = boxes[i]
            near = {j for j in left if boxes[j][0] <= a1 and a0 <= boxes[j][2]
                    and boxes[j][1] <= b1 and b0 <= boxes[j][3]}
            left -= near
            shape += near
        if areas[max(shape, key=lambda i: abs(areas[i]))] * total < 0:
            flip.update(shape)
    return flip


def emboldened(lib, contours, amount):
    """contours ([[(x, y, on curve)]], font units) with vertical stems amount wider and the
    same centre, by FreeType's own emboldening."""
    flip = against_the_outline(contours)
    turned = [c[::-1] if i in flip else c for i, c in enumerate(contours)]
    points = [p for c in turned for p in c]
    if not points:
        return []
    vectors = (FT_Vector * len(points))(*((round(x * 64), round(y * 64)) for x, y, _ in points))
    tags = (ctypes.c_ubyte * len(points))(*(1 if on else 2 for _, _, on in points))
    ends, total = [], 0
    for c in turned:
        total += len(c)
        ends.append(total - 1)
    outline = FT_Outline(len(ends), len(points), vectors, tags, (ctypes.c_short * len(ends))(*ends), 0)
    lib.FT_Outline_EmboldenXY(ctypes.byref(outline), round(amount * 64), 0)
    moved = [(round(v.x / 64 - amount / 2), round(v.y / 64)) for v in vectors]
    out, start = [], 0
    for i, c in enumerate(turned):
        part = moved[start:start + len(c)]
        out += part[::-1] if i in flip else part
        start += len(c)
    return out


def widen(lib, strings, name, amount):
    """Widen the stems of one glyph. -> False for a seac glyph, which is kept."""
    charstring = strings[name]
    charstring.decompile()
    record = Recorder(charstring)
    if any(kind == "component" for kind, _ in record.log):
        return False
    contours = []
    for kind, value in record.log:
        if kind == "move":
            contours.append([(*value[0], True)])
        elif kind == "line":
            contours[-1].append((*value[0], True))
        elif kind == "curve":
            contours[-1] += [(*value[0], False), (*value[1], False), (*value[2], True)]
    moved = iter(emboldened(lib, contours, amount))
    log = []
    for kind, value in record.log:
        if kind in ("move", "line", "curve"):
            value = [next(moved) for _ in value]
        elif kind in ("vstem", "vstemhm"):
            value = widened_stems(value, amount)
        log.append((kind, value))
    strings[name] = T2CharString(program=program(log, record.width, charstring.private),
                                 private=charstring.private, globalSubrs=charstring.globalSubrs)
    return True


# --- how much ----------------------------------------------------------------

def stock_curve():
    """The darkening curve the desktop uses: FREETYPE_PROPERTIES, else FreeType's."""
    m = re.search(r"cff:darkening-parameters=([\d,]+)", os.environ.get("FREETYPE_PROPERTIES", ""))
    values = [int(v) for v in m.group(1).split(",") if v] if m else []
    return values if len(values) == 8 else STOCK


def ink(r, path, ppem, glyphs, amount=0.0):
    """Coverage of the glyph ids, widened by amount px after hinting."""
    face = FT_Face()
    if r.lib.FT_New_Face(r.handle, os.fsencode(path), 0, ctypes.byref(face)):
        raise RuntimeError(f"cannot open {path}")
    total = 0
    try:
        r._size(face, path, ppem)
        for gid in glyphs:
            if r.lib.FT_Load_Glyph(face, gid, LOAD):
                continue
            slot = face.contents.glyph
            if amount:
                r.lib.FT_Outline_EmboldenXY(ctypes.byref(slot.contents.outline), round(amount * 64), 0)
            if r.lib.FT_Render_Glyph(slot, 0):
                continue
            b = slot.contents.bitmap
            if b.rows:
                total += sum(ctypes.string_at(b.buffer, b.rows * abs(b.pitch)))
    finally:
        r.lib.FT_Done_Face(face)
    return total / 255


def amount_for(dark, plain, original, prepared, ppem, glyphs, upm):
    """Stem widening (font units) that puts prepared around the ink of the darkened original.

    A font can stop FreeType darkening its vertical stems, not its horizontal ones, so the
    two renderings of prepared still differ a little: the widening is the one whose mean
    of the two matches."""
    target = ink(dark, original, ppem, glyphs)

    def mean(amount):
        px = amount * ppem / upm
        return (ink(plain, prepared, ppem, glyphs, px) + ink(dark, prepared, ppem, glyphs, px)) / 2
    low, high = 0.0, 0.08 * upm
    if mean(low) >= target:
        return 0.0
    for _ in range(14):
        middle = (low + high) / 2
        if mean(middle) < target:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def sample(font, names):
    """Glyph ids to measure: letters and digits of this FontDict, else any it encodes."""
    cmap = font.getBestCmap() or {}
    names = set(names)
    chosen = [cmap[ord(c)] for c in SAMPLE if cmap.get(ord(c)) in names]
    if not chosen:
        encoded = sorted(set(cmap.values()) & names) or sorted(names)
        chosen = encoded[::max(1, len(encoded) // SAMPLE_SIZE)][:SAMPLE_SIZE]
    return [font.getGlyphID(n) for n in chosen]


# --- BlueScale ---------------------------------------------------------------

def rows(pixels):
    return math.floor(pixels + 0.5)


def differing_sizes(dark, plain, path, chars, sizes):
    """Those of sizes where chars take other rows without darkening than with it."""
    return [size for size in sizes
            if any(rows(plain.extent(path, size, c)[0]) != rows(dark.extent(path, size, c)[0]) for c in chars)]


def match_heights(dark, plain, path, ppem, sizes, tmp):
    """Set the BlueScale of x and H under which, darkened or not, they take the same rows: at
    ppem (not darkened: at Chromium's whole size) first, then at the fewest of sizes.

    Each value is tried on FreeType itself, which also moves top zones when it darkens. No
    value goes below SUPPRESS_UP_TO px of overshoot suppression, under which round letters
    would start to stand above flat ones; a tie keeps the higher value.
    -> (BlueScale before, after, sizes left), or None when the font has neither letter."""
    font = TTFont(path)
    cmap = font.getBestCmap() or {}
    strings = font["CFF "].cff[0].CharStrings

    def plain_glyph(name):                      # a seac glyph cannot be subset on its own
        strings[name].decompile()
        return not any(kind == "component" for kind, _ in Recorder(strings[name]).log)
    chars = [c for c in "xH" if ord(c) in cmap and plain_glyph(cmap[ord(c)])]
    if not chars:
        return None
    privates = {id(strings[cmap[ord(c)]].private): strings[cmap[ord(c)]].private for c in chars}
    upm = font["head"].unitsPerEm
    small = TTFont(path)
    options = Options(notdef_outline=True)
    options.drop_tables += ["FFTM"]             # FontForge's timestamps, which it warns about
    subsetter = Subsetter(options)
    subsetter.populate(unicodes=[ord(c) for c in chars])
    subsetter.subset(small)
    cff = small["CFF "].cff[0]
    probe = os.path.join(tmp, "probe.otf")

    def score(scale):
        for c in chars:
            cff.CharStrings[small.getBestCmap()[ord(c)]].private.BlueScale = scale
        small.save(probe)
        baked_size = sum(rows(plain.extent(probe, rows(ppem), c)[0]) != rows(dark.extent(probe, ppem, c)[0])
                         for c in chars)
        return baked_size, differing_sizes(dark, plain, probe, chars, sizes)

    own = max(getattr(p, "BlueScale", 0.039625) for p in privates.values())
    values = [own, *(k / upm for k in range(math.ceil(own * upm) - 1, SUPPRESS_UP_TO - 1, -1))]
    best, scale = None, own
    for value in values:
        found = score(value)
        if best is None or (found[0], len(found[1])) < (best[0], len(best[1])):
            best, scale = found, value
        if found == (0, []):
            break
    if scale != own:
        for private in privates.values():
            private.BlueScale = scale
        font.save(path)
    return own, scale, best[1]


# --- fonts -------------------------------------------------------------------

def add_ft_calls(r):
    """The calls Renderer does not declare."""
    r.lib.FT_Outline_EmboldenXY.argtypes = [ctypes.POINTER(FT_Outline), ctypes.c_long, ctypes.c_long]
    r.lib.FT_Render_Glyph.argtypes = [FT_GlyphSlot, ctypes.c_int]


def bake(path, ppem, dark, plain, all_sizes=False):
    """-> the line to report; the font is rewritten in place when it changes."""
    font = TTFont(path)
    if "CFF2" in font:
        return "a variable CFF2 font, left as it is"
    if "CFF " not in font:
        return "not a CFF font, left as it is (only CFF fonts can turn darkening off)"
    if stock_curve()[7] > 0:
        return ("the darkening curve still darkens wide stems (y4 > 0), so no font can switch it "
                "off: left as it is")
    cff = font["CFF "].cff
    cff.desubroutinize()
    strings = cff[0].CharStrings
    upm = font["head"].unitsPerEm
    order = font.getGlyphOrder()
    dicts = {}
    for name in order:
        private = strings[name].private
        dicts.setdefault(id(private), (private, []))[1].append(name)
    todo = [(p, names) for p, names in dicts.values() if not (getattr(p, "StdVW", None) or 0) >= upm]
    if not todo:
        return "already baked"

    for private, _ in todo:
        # FreeType darkens horizontal stems more when StdVW > 2 StdHW: keep that true
        across = getattr(private, "StdHW", None) or 0
        if not (across > 0 and (getattr(private, "StdVW", None) or 0.075 * upm) > 2 * across):
            private.StdHW = upm
        private.StdVW = upm                         # FreeType: stems this wide need no darkening
        for snap in ("StemSnapH", "StemSnapV"):
            private.rawDict.pop(snap, None)
            private.__dict__.pop(snap, None)
    with tempfile.TemporaryDirectory() as tmp:
        prepared = os.path.join(tmp, "prepared.otf")
        font.save(prepared)
        amounts = [amount_for(dark, plain, path, prepared, ppem, sample(font, names), upm)
                   for _, names in todo]
    if max(amounts) < 1:
        return f"FreeType does not thicken this font at {ppem:g} px, left as it is"

    kept = 0
    for (_, names), amount in zip(todo, amounts):
        for name in names:
            kept += not widen(plain.lib, strings, name, amount)
    glyphs = font.getGlyphSet()
    for name, (advance, lsb) in list(font["hmtx"].metrics.items()):
        pen = BoundsPen(glyphs)
        glyphs[name].draw(pen)
        if pen.bounds:
            font["hmtx"].metrics[name] = (advance, round(pen.bounds[0]))
    font.save(path)

    shown = "/".join(f"{a:.0f}" for a in sorted({round(a) for a in amounts}))
    line = f"stems {shown} units wider (FreeType's darkening at {ppem:g} px), vertical-stem darkening off for this font"
    with tempfile.TemporaryDirectory() as tmp:
        matched = match_heights(dark, plain, path, ppem, SIZES if all_sizes else [],
                                tmp)
    if matched and matched[1] != matched[0]:
        line += f", BlueScale {matched[0]:g} -> {matched[1]:g}"
    if kept:
        line += f"; {kept} seac glyph(s) kept as they are"
    if matched and all_sizes:
        left = matched[2]
        line += (f"; x-height or capitals still differ by a pixel at {', '.join(map(str, left))} px" if left
                 else f"; same heights at every size from {SIZES[0]} to {SIZES[-1]} px")
    return line


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("fonts", nargs="+")
    ap.add_argument("--ppem", type=float, required=True, help="size whose darkening is drawn in")
    ap.add_argument("--all-sizes", action="store_true",
                    help="same x-height and capitals with and without darkening from 11 to 32 px")
    a = ap.parse_args()
    if not (math.isfinite(a.ppem) and 4 <= a.ppem < 1000):
        ap.error("--ppem must be a size between 4 and 1000 px")

    with renderer(stock_curve()) as dark, renderer(None) as plain:
        add_ft_calls(dark)
        add_ft_calls(plain)
        for path in a.fonts:
            print(f"  {os.path.basename(path)}: {bake(path, a.ppem, dark, plain, a.all_sizes)}")


if __name__ == "__main__":
    main()
