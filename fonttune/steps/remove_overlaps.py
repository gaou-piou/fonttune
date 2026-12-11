#!/usr/bin/env python3
"""Merge overlapping contours of static TrueType fonts and clear the overlap flags.

Usage:  remove_overlaps.py [--hint-follows] FONT.ttf [FONT.ttf ...]

Glyphs carrying OVERLAP_SIMPLE (first point flag 0x40) or OVERLAP_COMPOUND
(component flag 0x400) are drawn by FreeType with 4x4 oversampling, which moves
30-42% of the pixels at 13-20 px (`fonttune check`, "overlap"). Fonts cut with
fontTools' instancer or exported from some editors set the flag on every glyph.
The contours are merged with skia-pathops (fontTools.ttLib.removeOverlaps), only
for the flagged glyphs and the glyphs they are built from, then the flags are cleared.

What is left alone, with a line saying why:
  variable fonts     gvar deltas fit the unmerged contours; merging would break
                     them. Cut statics instead (`fonttune statics` removes them).
  CFF fonts          no flag exists; run otf2ttf first (it never sets one).
  hinted fonts       a font with bytecode (fpgm, or glyph programs) loses the instructions of every
                     glyph that changes; skipped, unless --hint-follows says the
                     hint step re-hints the font afterwards.
  fonts with no flagged glyph are not rewritten at all.
A glyph that pathops cannot simplify keeps its font unchanged (nothing is saved; any
pathops error is caught)
and the build goes on: this step never fails a build. Without skia-pathops the
whole step is skipped with a note.
"""
import argparse
import sys

from fontTools.ttLib import TTFont

OVERLAP_SIMPLE = 0x40
OVERLAP_COMPOUND = 0x0400


def flagged_glyphs(font):
    """Glyphs FreeType oversamples: their own flag, or a flagged component."""
    glyf, order = font["glyf"], font.getGlyphOrder()
    own = set()
    for name in order:
        g = glyf[name]
        if g.isComposite():
            if any(c.flags & OVERLAP_COMPOUND for c in g.components):
                own.add(name)
        elif g.numberOfContours > 0 and g.flags[0] & OVERLAP_SIMPLE:
            own.add(name)
    return own


def with_components(font, names):
    """names plus every glyph they are built from, down to the simple glyphs: a flagged
    composite whose base was never flagged can still overlap inside that base."""
    glyf, out, todo = font["glyf"], set(names), list(names)
    while todo:
        g = glyf[todo.pop()]
        if g.isComposite():
            for c in g.components:
                if c.glyphName not in out:
                    out.add(c.glyphName)
                    todo.append(c.glyphName)
    return out


def has_program(font, names):
    glyf = font["glyf"]
    for n in names:
        g = glyf[n]
        if g.numberOfContours != 0 and not g.isComposite() and len(g.program.getBytecode()):
            return True
    return False


def clear_flags(font):
    from array import array
    glyf = font["glyf"]
    for name in font.getGlyphOrder():
        g = glyf[name]
        if g.isComposite():
            for c in g.components:
                c.flags &= ~OVERLAP_COMPOUND
        elif g.numberOfContours > 0:
            g.flags = array("B", (f & ~OVERLAP_SIMPLE for f in g.flags))


def process(path, hint_follows):
    """-> (message, changed)."""
    font = TTFont(path)
    if "fvar" in font:
        return "variable font: left as it is (cut statics with `fonttune statics`)", False
    if "glyf" not in font:
        return "no TrueType outlines: nothing to do", False
    names = flagged_glyphs(font)
    if not names:
        return "no glyph flagged as overlapping", False
    names = with_components(font, names)
    if ("fpgm" in font or has_program(font, names)) and not hint_follows:
        return (f"{len(names)} flagged glyphs, but the font has bytecode that merging would "
                "strip from them: left as it is (enable the hint step to re-hint)"), False
    from fontTools.ttLib.removeOverlaps import removeOverlaps
    try:
        removeOverlaps(font, glyphNames=sorted(names), removeHinting=False, ignoreErrors=False)
    except Exception as exc:  # noqa: BLE001 - RemoveOverlapsError, pathops errors: never fail a build
        return f"pathops could not merge a glyph ({exc}): left as it is", False
    clear_flags(font)
    font.save(path)
    return f"merged and unflagged {len(names)} glyphs", True


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hint-follows", action="store_true",
                    help="the hint step runs afterwards: fonts with bytecode may be changed")
    ap.add_argument("fonts", nargs="+")
    a = ap.parse_args()
    try:
        import pathops  # noqa: F401
    except ImportError:
        print("remove_overlaps: skia-pathops is not installed (python-skia-pathops): "
              "step skipped, fonts left as they are", file=sys.stderr)
        return
    for path in a.fonts:
        msg, _ = process(path, a.hint_follows)
        print(f"  {path.split('/')[-1]}: {msg}")


if __name__ == "__main__":
    main()
