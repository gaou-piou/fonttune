#!/usr/bin/env python3
"""Draw FreeType's stem darkening into the outlines, so every program shows the same weight.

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
    system FreeType, per FontDict). No edge moves further than half of it, and separate shapes
    (dot and accent) keep at least half of the gap between them;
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
headings come out bolder than before. CFF2 fonts are left as they are.

What this does, per TrueType font
---------------------------------
FreeType's autohinter darkens TrueType fonts, and no table of the font can stop
it. But FreeType 2.15 computes the amount in pixels and applies it in font units,
so its strength is 64 x ppem / unitsPerEm of what was meant: at 14.67 px about
half at 2000 units per em, next to nothing at 16000. So the font is rescaled to
16000 units per em (less if its glyphs would not fit), and its stems are widened
like the CFF ones. A FreeType that corrects this would darken the font again.

Rescaling drops TrueType instructions: a font that has them is changed only when
the hint step follows (--hint-follows). No weight can be drawn into a variable
font. TrueType heights need no BlueScale.

--no-weight only switches darkening off: every program then draws as thin as
Chromium does.

Usage:  bake_darkening.py --ppem 14.67 [--all-sizes] [--no-weight] [--hint-follows] FONT...
        (edited in place)
"""
import argparse
import ctypes
import io
import math
import os
import re
import struct
import sys
import tempfile
from pathlib import Path

from fontTools.misc.psCharStrings import T2CharString, T2OutlineExtractor
from fontTools.pens.boundsPen import BoundsPen
from fontTools.subset import Options, Subsetter
from fontTools.ttLib import TTFont
from fontTools.ttLib.scaleUpem import scale_upem

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from freetype.ft_enums import FT_LOAD_RENDER  # noqa: E402
from freetype.ft_structs import FT_Face, FT_GlyphSlot  # noqa: E402

from fonttune.darken import BAKED, marked, renderer, version_strings  # noqa: E402
from fonttune.ftrender import MODES  # noqa: E402

STOCK = [500, 400, 1000, 275, 1667, 275, 2333, 0]     # FreeType's darkening curve
LOAD = MODES["slight"] & ~FT_LOAD_RENDER          # light hinting; rendered after widening
SAMPLE = ("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
          "αβγδεζηθικλμνξοπρστυφχψωабвгдежзиклмнопрстуфх")
SAMPLE_SIZE = 80
SIZES = range(11, 33)     # px: where --all-sizes keeps the heights
SUPPRESS_UP_TO = 24       # px: below it round letters stay level with flat ones
TARGET_UPM = 16000        # TrueType: where the autohinter's darkening all but vanishes
IMMUNE_UPM = 8000         # TrueType: a font this fine is not darkened by more than about 2%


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


def winding(edges, x, y):
    turns = 0
    for (x0, y0), (x1, y1) in edges:
        if (y0 <= y) != (y1 <= y) and x0 + (x1 - x0) * (y - y0) / (y1 - y0) > x:
            turns += 1 if y1 > y0 else -1
    return turns


def ink_sides(contours):
    """Per contour, +1 for ink on the left of its travel and -1 for ink on the right: what the
    nonzero rule fills beside its longest edges. FreeType decides it once per glyph, so a shape
    drawn the other way round (Nerd Fonts icons) would get thinner."""
    edges = [[(a[:2], b[:2]) for a, b in zip(c, c[1:] + c[:1]) if a[:2] != b[:2]] for c in contours]
    all_edges = [e for es in edges for e in es]
    usual = 1 if sum(area(c) for c in contours) > 0 else -1
    sides = []
    for es in edges:
        vote = 0.0
        for (x0, y0), (x1, y1) in sorted(es, key=lambda e: -math.dist(*e))[:12]:
            length = math.dist((x0, y0), (x1, y1))
            x, y = (x0 + x1) / 2, (y0 + y1) / 2
            nx, ny = (y0 - y1) / length / 8, (x1 - x0) / length / 8     # to the left
            left, right = winding(all_edges, x + nx, y + ny), winding(all_edges, x - nx, y - ny)
            if bool(left) != bool(right):
                vote += length if left else -length
        sides.append(usual if not vote else 1 if vote > 0 else -1)
    return sides


def unit_steps(contour, i):
    """The unit vectors into and out of point i and their lengths, past points that sit on it;
    None for a contour that is one spot."""
    x, y = contour[i][:2]
    out = []
    for step in (-1, 1):
        for k in range(1, len(contour)):
            px, py = contour[(i + step * k) % len(contour)][:2]
            if (px, py) != (x, y):
                dx, dy = (x - px, y - py) if step < 0 else (px - x, py - y)
                length = math.hypot(dx, dy)
                out.append((dx / length, dy / length, length))
                break
    return out if len(out) == 2 else None


def shifts(contour, side, half):
    """[(dx, dy)] per point for stems 2 x half wider; side: +1 for ink left of the travel.

    This is the dilation of the shape by a horizontal segment, on the points it has: no edge
    moves sideways further than half, so no join can spike."""
    out = []
    for i in range(len(contour)):
        steps = unit_steps(contour, i)
        if not steps:
            out.append((0.0, 0.0))
            continue
        (ax, ay, before), (bx, by, after) = steps
        n1, n2 = side * ay, side * by           # the outward normals' x
        dot = ax * bx + ay * by
        if n1 * n2 >= 0 or min(abs(n1), abs(n2)) <= 1e-3:       # both edges go the same way
            v = (n1 + n2) / (1 + dot) if dot > -1 + 1e-9 else 0.0
            out.append((half * max(-1.0, min(1.0, v)), 0.0))
        elif side * (ax * by - ay * bx) < 0:    # concave, edges moving apart or together
            # where the two moved edges meet: along both, which moves the join up or down
            det = bx * ay - ax * by
            if abs(det) <= 1e-9:
                out.append((0.0, 0.0))
                continue
            s1, s2 = math.copysign(1, n1), math.copysign(1, n2)
            t = -(s2 - s1) * half * by / det
            r = -(s2 - s1) * half * ay / det
            keep = min(1.0, before / 2 / abs(t) if t else 1.0, after / 2 / abs(r) if r else 1.0)
            out.append((keep * max(-half, min(half, s1 * half + t * ax)), keep * t * ay))
        else:                                   # a convex tip: the steeper edge leads
            out.append((half * (n1 ** 3 + n2 ** 3) / (abs(n1) ** 3 + abs(n2) ** 3), 0.0))
    return out


def crosses(a, b, c, d):
    """Whether segments ab and cd cross (touching does not count)."""
    def turn(p, q, r):
        v = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
        return (v > 0) - (v < 0)
    return turn(a, b, c) * turn(a, b, d) < 0 and turn(c, d, a) * turn(c, d, b) < 0


def bounds(contour):
    xs, ys = [p[0] for p in contour], [p[1] for p in contour]
    return min(xs), min(ys), max(xs), max(ys)


def rooms(contours, moves, half):
    """How far each point may move sideways without a shape closing more than half of its gap
    to another one (dot and accent, two dots). Only empty space is a gap: the parts a letter is
    built from, which cross, overlap or touch, are left to merge."""
    ink = [(p[:2], q[:2]) for c in contours for p, q in zip(c, c[1:] + c[:1])]
    room = [[half] * len(c) for c in contours]
    boxes = [bounds(c) for c in contours]
    reach = 4 * half
    for i, a in enumerate(contours):
        for j, b in enumerate(contours):
            (a0, b0, a1, b1), (c0, d0, c1, d1) = boxes[i], boxes[j]
            if i == j or b1 < d0 or d1 < b0 or a1 + reach < c0 or c1 + reach < a0:
                continue
            edges = [(k, (k + 1) % len(b)) for k in range(len(b))]
            if any(crosses(a[p - 1], a[p], b[k], b[m]) for p in range(len(a)) for k, m in edges):
                continue
            for p, point in enumerate(a):
                x, y = point[:2]
                if not moves[i][p][0]:
                    continue
                way = math.copysign(1, moves[i][p][0])
                nearest = None
                for k, m in edges:
                    (x0, y0), (x1, y1) = b[k][:2], b[m][:2]
                    if y0 != y1 and min(y0, y1) <= y <= max(y0, y1):
                        gap = (x0 + (x1 - x0) * (y - y0) / (y1 - y0) - x) * way
                        if gap > 1e-9 and (nearest is None or gap < nearest[0]):
                            nearest = gap, k, m
                if nearest and nearest[0] < reach and not any(      # both sides take a quarter at most
                        winding(ink, x + way * nearest[0] / 2, y + dy) for dy in (-0.01, 0.01)):
                    room[i][p] = min(room[i][p], nearest[0] / 4)
                    for k in nearest[1:]:
                        room[j][k] = min(room[j][k], nearest[0] / 4)
    return room


def unloop(old, new, half):
    """Collapse each small loop the moves made at a join (a swallowtail) onto the point where
    it crosses itself; the points stay."""
    count, new = len(new), list(new)
    for span in range(2, min(8, count - 1)):
        for i in range(count):
            j = (i + span) % count
            a, b, c, d = new[i], new[(i + 1) % count], new[j], new[(j + 1) % count]
            if not crosses(a, b, c, d) or crosses(old[i], old[(i + 1) % count], old[j], old[(j + 1) % count]):
                continue
            t = (((c[0] - a[0]) * (d[1] - c[1]) - (c[1] - a[1]) * (d[0] - c[0]))
                 / ((b[0] - a[0]) * (d[1] - c[1]) - (b[1] - a[1]) * (d[0] - c[0])))
            x, y = a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])
            inner = [(i + k) % count for k in range(1, span + 1)]
            if all(math.hypot(new[k][0] - x, new[k][1] - y) <= 4 * half and abs(x - old[k][0]) <= half + 0.5
                   for k in inner):
                for k in inner:
                    new[k] = round(x), round(y)
    return new


def emboldened(contours, amount):
    """contours ([[(x, y, on curve)]]) with vertical stems amount wider and the same centre;
    -> the moved points of all contours, rounded, in order.

    FT_Outline_EmboldenXY is not used: it moves a join as far as the miter goes, so sharp
    ones spike, and it lets neighbouring shapes run into each other."""
    half = amount / 2
    moves = [shifts(c, side, half) for c, side in zip(contours, ink_sides(contours))]
    out = []
    for contour, move, room in zip(contours, moves, rooms(contours, moves, half)):
        new = [(round(x + max(-limit, min(limit, dx))), round(y + dy * (limit / half if half else 0)))
               for (x, y, _), (dx, dy), limit in zip(contour, move, room)]
        out += unloop(contour, new, half)
    return out


def widen(strings, name, amount):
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
    moved = iter(emboldened(contours, amount))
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

def stock_curve(driver="cff"):
    """The darkening curve the desktop uses: FREETYPE_PROPERTIES, else FreeType's."""
    m = re.search(driver + r":darkening-parameters=([\d,]+)", os.environ.get("FREETYPE_PROPERTIES", ""))
    values = [int(v) for v in m.group(1).split(",") if v] if m else []
    return values if len(values) == 8 else STOCK


def widen_slot(outline, amount):
    """emboldened() on a loaded FreeType outline (26.6 pixels), so that what is measured is
    what gets drawn."""
    contours, start = [], 0
    for k in range(outline.n_contours):
        end = outline.contours[k]
        contours.append([(outline.points[i].x, outline.points[i].y, True) for i in range(start, end + 1)])
        start = end + 1
    for i, (x, y) in enumerate(emboldened(contours, amount)):
        outline.points[i].x, outline.points[i].y = x, y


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
                widen_slot(slot.contents.outline, amount * 64)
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
    r.lib.FT_Render_Glyph.argtypes = [FT_GlyphSlot, ctypes.c_int]


def dropout_control_only(prep):
    """The prep unhinted fonts carry: scan conversion, the same at every units per em."""
    ops = set(re.findall(r"^([A-Z0-9]+)\[", "\n".join(prep.program.getAssembly()), re.M))
    return ops <= {"PUSH", "PUSHB", "PUSHW", "NPUSHB", "NPUSHW", "SCANCTRL", "SCANTYPE"}


def has_instructions(font):
    glyf = font["glyf"]
    return "fpgm" in font or ("prep" in font and not dropout_control_only(font["prep"])) or any(
        getattr(glyf[name], "program", None) and glyf[name].program.getBytecode() for name in glyf.keys())


def drop_instructions(font):
    """Instructions are written for one unitsPerEm: ttfautohint writes new ones."""
    for name in font["glyf"].keys():
        font["glyf"][name].removeHinting()
    for table in ("fpgm", "prep", "cvt ", "cvar", "hdmx", "LTSH", "VDMX", "TTFA"):
        if table == "prep" and table in font and dropout_control_only(font[table]):
            continue
        if table in font:
            del font[table]


def fitting_upm(font):
    """TARGET_UPM, or what the largest glyph or metric leaves room for in 16-bit coordinates."""
    head, hhea = font["head"], font["hhea"]
    extent = max(abs(head.xMin), abs(head.xMax), abs(head.yMin), abs(head.yMax), abs(hhea.ascent),
                 abs(hhea.descent), max(advance for advance, _ in font["hmtx"].metrics.values()) / 2)
    upm = head.unitsPerEm
    return min(TARGET_UPM, int(upm * 32000 / extent)) if extent else TARGET_UPM


# Only these may be in a font that is rescaled: any other table may hold font units that
# would stay behind (SVG documents, sbix offsets, Graphite, opbd/lcar/bsln, ...)
RESCALABLE = frozenset((
    # scaled by fontTools' scale_upem
    "head", "hhea", "vhea", "hmtx", "vmtx", "maxp", "post", "OS/2", "glyf", "loca", "gvar", "CFF ",
    "CFF2", "VARC", "GPOS", "GDEF", "BASE", "MATH", "COLR", "kern", "VORG", "HVAR", "VVAR", "MVAR",
    # scaled here
    "trak", "PCLT",
    # no font units (bitmaps are measured in pixels)
    "GlyphOrder", "cmap", "name", "GSUB", "gasp", "STAT", "fvar", "avar", "CPAL", "meta", "feat",
    "prop", "morx", "mort", "ltag", "Zapf", "CBDT", "CBLC", "EBDT", "EBLC", "EBSC", "bdat", "bloc",
    "FFTM", "PfEd", "MERG", "Debg", "BDF ", "GISD", "TSI0", "TSI1", "TSI2", "TSI3", "TSI5", "TSIB",
    "TSIC", "TSID", "TSIJ", "TSIP", "TSIS", "TSIV",
    # dropped before saving
    "DSIG", "fpgm", "prep", "cvt ", "cvar", "hdmx", "LTSH", "VDMX", "TTFA"))


def unscalable(font):
    """The tables that hold (or may hold) font units and cannot be rescaled, as a list to name."""
    found = sorted(tag.strip() for tag in font.keys() if tag not in RESCALABLE)
    if "kern" in font:
        try:            # an unreadable table stays raw bytes, without kernTables
            readable = all(hasattr(t, "kernTable") for t in font["kern"].kernTables)
        except Exception:  # noqa: BLE001
            readable = False
        if not readable:
            found.append("kern (fontTools cannot read it)")
    return found


def scale_pclt(font, ratio):
    """PCLT's pitch, x-height and cap height are in font units; fontTools keeps it as bytes."""
    if "PCLT" not in font:
        return
    data = bytearray(font["PCLT"].data)
    for offset in (8, 10, 16):
        value, = struct.unpack_from(">H", data, offset)
        struct.pack_into(">H", data, offset, round(value * ratio))
    font["PCLT"].data = bytes(data)


def scale_tracking(font, ratio):
    """trak holds font units; scale_upem leaves it."""
    if "trak" not in font:
        return
    for data in (font["trak"].horizData, font["trak"].vertData):
        for entry in data.values():
            for size in list(entry):
                entry[size] = round(entry[size] * ratio)


def rescaled(path, upm, lowest):
    """-> (the font without instructions at upm units per em, or less where a value would not
    fit 16 bits (GPOS anchors and kerns can reach beyond the glyphs), its units per em);
    None when no scale above lowest can be written."""
    while upm >= lowest:
        font = TTFont(path)
        drop_instructions(font)
        if "DSIG" in font:                  # a signature of the font as it was
            del font["DSIG"]
        try:
            ratio = upm / font["head"].unitsPerEm       # before scale_upem changes it
            scale_tracking(font, ratio)
            scale_pclt(font, ratio)
            scale_upem(font, upm)
            font.save(io.BytesIO())
        except (struct.error, AssertionError, OverflowError, ValueError):
            upm = int(upm * 0.8)
            continue
        return font, upm
    return None


def widen_truetype(font, amount):
    """Widen the stems of every simple glyph; composites are made of them."""
    glyf = font["glyf"]
    for name in glyf.keys():
        glyph = glyf[name]
        if glyph.numberOfContours <= 0:
            continue
        contours, start = [], 0
        for end in glyph.endPtsOfContours:
            contours.append([(*glyph.coordinates[i], bool(glyph.flags[i] & 1)) for i in range(start, end + 1)])
            start = end + 1
        for i, point in enumerate(emboldened(contours, amount)):
            glyph.coordinates[i] = point
    for name, (advance, _) in list(font["hmtx"].metrics.items()):
        glyf[name].recalcBounds(glyf)
        font["hmtx"].metrics[name] = (advance, getattr(glyf[name], "xMin", 0))


def mark(font):
    """Say in the version string that the font was baked: its units per em may not tell
    (darken.baked)."""
    if "name" not in font:
        return
    records = version_strings(font)
    for record in records:
        record.string = f"{record.toUnicode()}; {BAKED}"
    if not records:
        font["name"].setName(f"Version {font['head'].fontRevision:.3f}; {BAKED}", 5, 3, 1, 0x409)


def bake_truetype(path, font, ppem, dark, plain, weight, hint_follows):
    upm = font["head"].unitsPerEm
    if marked(font):
        return "already baked"
    if upm >= IMMUNE_UPM:
        return f"already darkening-proof ({upm} units per em), left as it is"
    variable = "fvar" in font
    if variable and weight:
        return ("a variable TrueType font: no weight can be drawn into it (only darkening switched "
                "off, with --no-weight), left as it is")
    if has_instructions(font) and variable:
        return ("a variable font with TrueType hints, which rescaling would break and no step can "
                "write again, left as it is")
    if has_instructions(font) and not hint_follows:
        return ("has TrueType hints, which rescaling would break: turn the hint step on so that it "
                "is hinted again, left as it is")
    if names := unscalable(font):
        return f"cannot rescale {', '.join(names)}, left as it is"
    found = rescaled(path, fitting_upm(font), 2 * upm)
    if not found:
        return "cannot be rescaled (a value would not fit, or a table is broken), left as it is"
    font, new = found
    line = f"units per em {upm} -> {new}"
    if new < IMMUNE_UPM:        # strength left: 64 x ppem / units per em of what darkening means to add
        line += (f": FreeType still darkens it, at about {round(6400 * ppem / new)}% of the usual "
                 f"strength at {ppem:g} px")
    else:
        line += ", so FreeType's darkening barely reaches it"
    if new < TARGET_UPM:
        line += f" (some values are too large for {TARGET_UPM})"
    mark(font)
    if not weight:
        font.save(path)
        return line + "; no weight added"
    order = font.getGlyphOrder()
    with tempfile.TemporaryDirectory() as tmp:
        prepared = os.path.join(tmp, "prepared.ttf")
        font.save(prepared)
        amount = amount_for(dark, plain, path, prepared, ppem, sample(font, order), new)
    if amount < 1:
        return f"FreeType does not thicken this font at {ppem:g} px, left as it is"
    widen_truetype(font, amount)
    font.save(path)
    return line + f"; stems {amount:.0f} units wider (FreeType's darkening at {ppem:g} px)"


def bake(path, ppem, dark, plain, all_sizes=False, weight=True, hint_follows=False):
    """-> the line to report; the font is rewritten in place when it changes."""
    font = TTFont(path)
    if "CFF2" in font:
        return "a variable CFF2 font, left as it is"
    if "glyf" in font:
        return bake_truetype(path, font, ppem, dark["autofitter"], plain, weight, hint_follows)
    if "CFF " not in font:
        return "no outlines to change, left as it is"
    dark = dark["cff"]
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
    amounts, kept = [], 0
    if weight:
        with tempfile.TemporaryDirectory() as tmp:
            prepared = os.path.join(tmp, "prepared.otf")
            font.save(prepared)
            amounts = [amount_for(dark, plain, path, prepared, ppem, sample(font, names), upm)
                       for _, names in todo]
        if max(amounts) < 1:
            return f"FreeType does not thicken this font at {ppem:g} px, left as it is"
        for (_, names), amount in zip(todo, amounts):
            for name in names:
                kept += not widen(strings, name, amount)
    glyphs = font.getGlyphSet()
    for name, (advance, lsb) in list(font["hmtx"].metrics.items()):
        pen = BoundsPen(glyphs)
        glyphs[name].draw(pen)
        if pen.bounds:
            font["hmtx"].metrics[name] = (advance, round(pen.bounds[0]))
    font.save(path)

    shown = "/".join(f"{a:.0f}" for a in sorted({round(a) for a in amounts}))
    line = (f"stems {shown} units wider (FreeType's darkening at {ppem:g} px)" if weight else "no weight added")
    line += ", vertical-stem darkening off for this font"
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
                    help="CFF: same x-height and capitals with and without darkening from 11 to 32 px")
    ap.add_argument("--no-weight", dest="weight", action="store_false",
                    help="only switch darkening off; draw no weight in")
    ap.add_argument("--hint-follows", action="store_true",
                    help="TrueType instructions may be dropped: the font is hinted afterwards")
    a = ap.parse_args()
    if not (math.isfinite(a.ppem) and 4 <= a.ppem < 1000):
        ap.error("--ppem must be a size between 4 and 1000 px")

    with (renderer(stock_curve("cff")) as cff, renderer(stock_curve("autofitter")) as autofitter,
          renderer(None) as plain):
        dark = {"cff": cff, "autofitter": autofitter}
        for r in (cff, autofitter, plain):
            add_ft_calls(r)
        for path in a.fonts:
            line = bake(path, a.ppem, dark, plain, a.all_sizes, a.weight, a.hint_follows)
            print(f"  {os.path.basename(path)}: {line}")


if __name__ == "__main__":
    main()
