"""Hints for the CFF alternates that feature_cmap encodes.

FreeType's autohinter takes a TrueType letter's alignment zones from the cmap,
so encoding an alternate is enough there. The CFF (Adobe) hinter reads the stem
hints stored in the glyph itself: an alternate the source font hinted wrong
(Manrope 5.000 a.ss01: its top stem starts at the top of the letter) is drawn up
to 1 px taller or shorter than its neighbours.

fix() re-hints, with fontforge, the alternates whose outline ends in an
alignment zone that no stem edge is in, unless most of the font's own letters
leave that zone without one too (then the alternate is hinted like them).
Outlines and widths are not touched, a glyph that reaches its zones keeps the
designer's hints, and a re-hinted one keeps the designer's stems that are drawn
(both edges are on the outline) and have an edge in a zone. CID-keyed fonts and
CFF2 are left as they are.
"""
import shutil
import string
import subprocess
import tempfile
from pathlib import Path

from fontTools.misc.psCharStrings import T2CharString
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.recordingPen import RecordingPen
from fontTools.ttLib import TTFont

# run by fontforge itself; arguments: input, output, glyph names. The designer's
# stems with an edge in a matching zone stay, if the outline has both edges;
# autoHint only adds the stems that do not overlap them. Ghost hints (size -20 or
# -21, a single edge) are autoHint's to place: a kept one would push out the stem
# that overlaps it.
SCRIPT = """\
import fontforge, sys
font = fontforge.open(sys.argv[1])

def zones(key):
    values = font.private[key] if key in font.private else ()
    return [(low - 1, high + 1) for low, high in zip(values[::2], values[1::2])]

blues = zones("BlueValues")
bottoms, tops = blues[:1] + zones("OtherBlues"), blues[1:]

def inside(y, areas):
    return any(low <= y <= high for low, high in areas)

def span(stem):
    return sorted((stem[0], stem[0] + stem[1]))

def overlap(a, b):
    return span(a)[0] < span(b)[1] and span(b)[0] < span(a)[1]

def drawn(stem, heights):
    return stem[1] not in (-20, -21) and all(any(abs(edge - y) <= 1 for y in heights)
                                             for edge in span(stem))

for name in sys.argv[3:]:
    if name in font:
        glyph = font[name]
        heights = [p.y for contour in glyph.foreground for p in contour if p.on_curve]
        own = [s for s in glyph.hhints if drawn(s, heights)
               and (inside(span(s)[0], bottoms) or inside(span(s)[1], tops))]
        glyph.autoHint()
        glyph.hhints = tuple(sorted(own + [new for new in glyph.hhints
                                           if not any(overlap(new, old) for old in own)]))
font.generate(sys.argv[2])
"""


def edges(program):
    """(bottom edges, top edges) of the horizontal stem hints of a flat charstring."""
    bottom, top, args, y = [], [], [], 0
    for token in program:
        if not isinstance(token, str):
            args.append(token)
            continue
        if token not in ("hstem", "hstemhm"):
            break
        if len(args) % 2:           # the advance width comes first
            del args[0]
        for start, size in zip(args[::2], args[1::2]):
            low = y + start
            y = low + size
            if size == -21:         # ghost hint: a bottom edge alone
                bottom.append(y)
            elif size == -20:       # ghost hint: a top edge alone
                top.append(low)
            else:
                bottom.append(low)
                top.append(y)
        args = []
    return bottom, top


def ends(charstring):
    """[(zone, a stem edge is there)] for the alignment zones the outline ends in.
    The charstring must be flat (no subroutine calls)."""
    charstring.decompile()
    pen = BoundsPen(None)
    pen.addComponent = lambda *_: None      # seac (deprecated): such a glyph is left alone
    charstring.draw(pen)
    if pen.bounds is None:
        return []
    private = charstring.private
    blues = getattr(private, "BlueValues", None) or []
    other = getattr(private, "OtherBlues", None) or []
    fuzz = getattr(private, "BlueFuzz", 1)
    zones = list(zip(blues[::2], blues[1::2]))
    bottom_zones = zones[:1] + list(zip(other[::2], other[1::2]))
    bottom, top = edges(charstring.program)

    def inside(y, zone):
        return zone[0] - fuzz <= y <= zone[1] + fuzz

    return [(zone, any(inside(edge, zone) for edge in found))
            for y, found, of_kind in ((pen.bounds[1], bottom, bottom_zones),
                                      (pen.bounds[3], top, zones[1:]))
            for zone in of_kind if inside(y, zone)]


def unused_zones(charstrings, cmap):
    """Zones where most of the font's own letters have no stem edge."""
    seen = {}
    for letter in string.ascii_letters:
        if ord(letter) in cmap:
            for zone, found in ends(charstrings[cmap[ord(letter)]]):
                seen.setdefault(zone, []).append(found)
    return {zone for zone, found in seen.items() if 2 * sum(found) < len(found)}


def missed(charstring, unused):
    """True when the outline ends in a zone the font uses and no stem edge is there."""
    return any(not found and zone not in unused for zone, found in ends(charstring))


def without_width(program):
    """A flat charstring without its leading advance width."""
    count, op = next((i, t) for i, t in enumerate(program) if isinstance(t, str))
    takes = {"rmoveto": 2, "hmoveto": 1, "vmoveto": 1}.get(op)
    return program[1:] if (count > takes if takes else count % 2) else program


def outline(charstring):
    pen = RecordingPen()
    charstring.draw(pen)                # also sets charstring.width
    return pen.value


def straightened(segments):
    """A recording with every straight curve written as a line, as fontforge does."""
    out, at = [], None
    for op, points in segments:
        if op == "curveTo" and len(points) == 3:
            (x0, y0), (x1, y1) = at, points[-1]
            dx, dy = x1 - x0, y1 - y0
            if (dx or dy) and all(dx * (y - y0) == dy * (x - x0)
                                  and 0 <= dx * (x - x0) + dy * (y - y0) <= dx * dx + dy * dy
                                  for x, y in points[:-1]):
                op, points = "lineTo", points[-1:]
        out.append((op, points))
        if points:
            at = points[-1]
    return out


def flat(path):
    font = TTFont(path)
    font["CFF "].cff.desubroutinize()
    return font


def fix(path, font, glyphs):
    """Re-hint in font (loaded from path) those of glyphs whose hints miss.
    -> (glyphs re-hinted, {glyph: why it keeps hints that miss})"""
    if "CFF " not in font:
        return [], {}
    source = flat(path)
    old = source["CFF "].cff[0].CharStrings
    unused = unused_zones(old, source.getBestCmap() or {})
    bad = [g for g in glyphs if missed(old[g], unused)]
    if not bad:
        return [], {}
    if hasattr(font["CFF "].cff[0], "ROS"):     # fontforge renames their glyphs
        return [], dict.fromkeys(bad, "CID-keyed fonts are not re-hinted")
    fontforge = shutil.which("fontforge")
    if not fontforge:
        return [], dict.fromkeys(bad, "fontforge not found")
    with tempfile.TemporaryDirectory() as tmp:
        script, out = Path(tmp, "hint.py"), Path(tmp, "out.otf")
        script.write_text(SCRIPT)
        r = subprocess.run([fontforge, "-lang=py", "-script", str(script), str(Path(path).resolve()),
                            str(out), *bad], capture_output=True, cwd=tmp)
        if r.returncode or not out.is_file():
            return [], dict.fromkeys(bad, "fontforge failed")
        new = flat(out)["CFF "].cff[0].CharStrings
        strings = font["CFF "].cff[0].CharStrings
        done, kept = [], {}
        for g in bad:
            current = strings[g]
            drawn = outline(current)
            new[g].decompile()
            program = without_width(new[g].program)
            if current.width != current.private.defaultWidthX:
                program = [current.width - current.private.nominalWidthX, *program]
            hinted = T2CharString(program=program, private=current.private,
                                  globalSubrs=current.globalSubrs)
            if straightened(outline(hinted)) != straightened(drawn):
                kept[g] = "fontforge would change its outline"
            elif missed(hinted, unused):
                kept[g] = "fontforge finds no better hints"
            else:
                strings[g] = hinted
                done.append(g)
    return done, kept
