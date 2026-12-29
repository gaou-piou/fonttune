#!/usr/bin/env python3
"""Put glyph advances and pair kerning on whole pixels at one target size.

With subpixel positioning every glyph starts at a fractional pixel, so the same
stem is rasterised differently from letter to letter (one dark column here, two
grey ones there) and the weight of a word looks uneven. If every advance and every
kern value is a whole number of pixels at the target size, all glyphs start on the
pixel grid and identical letters render identically, with subpixel positioning on
or off. The grid also holds at whole multiples of the size (32 px at 200%
scaling). At other sizes positions are fractional again, and the rounding shows as
spacing changes: up to half a target pixel per glyph, scaled with the size.

  pixel_grid.py [--ppem 16] -o OUTDIR FONT...

Static TrueType-flavoured fonts only (hmtx is the only place the advances live,
HVAR / CFF widths are not touched): variable and CFF fonts and monospaced fonts are
copied unchanged. Outlines and mark anchors are not moved; the rounding goes into the
right sidebearing, and kerning values (GPOS and the legacy 'kern' table) are rounded to
whole pixels: at the target size a pair's gap changes by at most half a pixel, and kerns
under half a pixel become 0 (Inter at 16 ppem keeps 6 of 15 kerned test pairs). Glyphs
that connect through their advance edge (box and block elements, cursive scripts, the
headline of Devanagari, Bengali and relatives) are only ever rounded down, by less than a
pixel, so a join can overlap but never open. Tables caching the old pixel widths (hdmx,
LTSH) are dropped.

The grid is exact only when unitsPerEm / ppem is a whole number of font units
(2048 at 16, 1000 at 20). Otherwise every advance is off by a fraction of a unit and
the error adds up along a line (up to 0.5 px over 80 characters); a warning says so.
"""
import argparse, math, os, shutil, unicodedata
from fontTools.ttLib import TTFont


def rnd(v, unit):
    return int(round(v / unit)) * unit


# scripts whose letters meet at the advance edge (cursive joining or a headline)
CONNECTING = ("ADLAM", "ARABIC", "BENGALI", "CHORASMIAN", "DEVANAGARI", "DOGRA", "GURMUKHI",
              "HANIFI ROHINGYA", "KAITHI", "MANDAIC", "MANICHAEAN", "MODI", "MONGOLIAN",
              "NANDINAGARI", "NKO", "OLD UYGHUR", "PHAGS-PA", "PSALTER PAHLAVI", "SHARADA",
              "SIDDHAM", "SOGDIAN", "SYLOTI NAGRI", "SYRIAC", "TAKRI", "TIRHUTA")


def connects(cp):
    # box drawing, block elements, symbols for legacy computing
    if 0x2500 <= cp <= 0x259F or 0x1FB00 <= cp <= 0x1FBFF: return True
    name = unicodedata.name(chr(cp), "")
    return name.startswith(tuple(s + " " for s in CONNECTING))


def joining_glyphs(font):
    """Glyphs those characters can be shaped into: the cmap, then GSUB."""
    from fontTools import subset
    s = subset.Subsetter()
    s.glyphs = {g for cp, g in (font.getBestCmap() or {}).items() if connects(cp)}
    if "GSUB" in font and s.glyphs: font["GSUB"].closure_glyphs(s)
    return s.glyphs


def legacy_kern_values(font):
    """(table, pair) of every horizontal kerning value of the 'kern' table."""
    kern = font["kern"]
    apple = getattr(kern, "version", 0) == 1.0
    for st in getattr(kern, "kernTables", []):
        if not hasattr(st, "kernTable"): continue
        # vertical, minimum and cross-stream subtables are not advances
        if (st.coverage & 0xE0) if apple else (st.coverage & 7) != 1: continue
        for pair in st.kernTable:
            yield st.kernTable, pair


def kern_values(font):
    gpos = font["GPOS"].table
    if gpos.LookupList is None: return
    for lk in gpos.LookupList.Lookup:
        for st in lk.SubTable:
            if lk.LookupType == 9: st = st.ExtSubTable
            if st.__class__.__name__ != "PairPos": continue
            if st.Format == 1:
                for ps in st.PairSet:
                    for pvr in ps.PairValueRecord:
                        yield pvr.Value1
            else:
                for c1 in st.Class1Record:
                    for c2 in c1.Class2Record:
                        yield c2.Value1


def process(src, dst, ppem):
    f = TTFont(src)
    if "fvar" in f or "glyf" not in f or f["post"].isFixedPitch or "CFF " in f or "CFF2" in f:
        shutil.copy(src, dst); return "skipped"
    if ppem <= 0: raise SystemExit("--ppem must be positive")
    unit = f["head"].unitsPerEm / ppem
    if abs(unit - round(unit)) > 1e-6:
        print(f"  warning: {os.path.basename(src)}: {f['head'].unitsPerEm} units / {ppem:g} ppem "
              f"= {unit:.3f} units per pixel; advances cannot all be whole pixels "
              f"(pick a ppem that divides the units per em)")
    hmtx = f["hmtx"].metrics
    n = 0
    joining = joining_glyphs(f)
    for g, (adv, lsb) in list(hmtx.items()):
        if adv <= 0: continue            # combining marks
        if g in joining:                 # never wider: a gap would open at the join
            new = int(round(math.floor(adv / unit) * unit)) or adv
        else:
            new = int(round(max(unit, rnd(adv, unit))))
        if new != adv: hmtx[g] = (new, lsb); n += 1
    if n:
        for tag in ("hdmx", "LTSH"):     # they cache the old widths in pixels
            if tag in f: del f[tag]
    k = 0
    if "GPOS" in f:
        for v in kern_values(f):
            if v is not None and getattr(v, "XAdvance", None):
                nv = int(round(rnd(v.XAdvance, unit)))
                if nv != v.XAdvance: v.XAdvance = nv; k += 1
    if "kern" in f:
        for table, pair in legacy_kern_values(f):
            nv = int(round(rnd(table[pair], unit)))
            if nv != table[pair]: table[pair] = nv; k += 1
        if any(not hasattr(t, "kernTable") for t in getattr(f["kern"], "kernTables", [None])):
            print(f"  warning: {os.path.basename(src)}: part of the legacy kern table cannot be "
                  f"read and is not rounded")
    if "kerx" in f:
        print(f"  warning: {os.path.basename(src)}: kerx kerning is not rounded")
    f["hhea"].advanceWidthMax = max(a for a, _ in hmtx.values())
    f.save(dst)
    return f"{n} advances, {k} kern values"


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("fonts", nargs="+"); p.add_argument("-o", "--out", required=True)
    p.add_argument("--ppem", type=float, default=16)
    a = p.parse_args()
    os.makedirs(a.out, exist_ok=True)
    for src in a.fonts:
        print(os.path.basename(src), process(src, os.path.join(a.out, os.path.basename(src)), a.ppem))
