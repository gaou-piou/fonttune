#!/usr/bin/env python3
"""Encode the alternates a baked feature substitutes, so they are hinted like any letter.

The problem
-----------
FreeType's autohinter decides what a glyph is from the font's cmap: the glyph
of U+03B1 is a Greek letter, so its x-height and baseline get snapped to the
Greek blue zones. A glyph that no character points to (alpha.ss01, reached
only through GSUB) belongs to no script and is not snapped at all. Bake ss01
into calt (make_features.py) and every renderer shows the flat-tailed alpha,
but that alpha is now the one glyph on the line the autohinter leaves alone:
Akt at 14.67 ppem has an x-height of 8.0 px for omicron and 7.4 px for
alpha.ss01. The same holds for ttfautohint, which also finds its script
through the cmap.

What this does
--------------
For the tags that are going to be baked it follows each encoded character
through the font's single substitutions (GSUB lookup types 1 and 3), in lookup
order as HarfBuzz would apply them. Where the character ends up on a glyph no
character reaches, the cmap entry is pointed at that glyph. The text shapes
to the same glyphs as before (the substitution found nothing left to do) and
the autohinter now sees an ordinary letter.

Only features that are on for ALL text are worth this: it is the same decision
as baking them, so it follows the `features` step and takes the same tags.

What it leaves alone
--------------------
  * contextual and multiple/ligature substitutions: they depend on the
    neighbours, so no single glyph answers "what is this character now";
  * a character whose glyph is also read by a lookup of an always-on feature
    (ccmp, locl, rlig, liga, clig, calt, rvrn) that is not one of the baked
    ones. Pointing the cmap at the alternate would hide the character from
    that lookup (fi would stop being a ligature once f is f.ss02). These are
    listed with the feature that reads them. One case is not left alone: when
    the glyph is only context (backtrack or lookahead) of a contextual lookup,
    as a capital is for the colon rule of calt, the alternate is added to
    that context, so the rule still fires and the character can be encoded;
  * glyphs that are already encoded.

Usage
-----
    feature_cmap.py --features ss01,ss02,cv07 FONT...
    feature_cmap.py --features ss01 --dry-run FONT...
    feature_cmap.py --features ss03 --skip 'ss03=SF ?Mono|un-slashes the zero' FONT...

The font is edited in place, or written to -o OUTDIR under the same name.
"""
import argparse
import os
import sys
from pathlib import Path

from fontTools.ttLib import TTFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
from make_features import SkipRule, all_features, identity, lookups_of  # noqa: E402

# Features every shaper applies to all text; a lookup of one of these that
# reads a glyph must keep seeing the character it was written for.
ALWAYS_ON = ("ccmp", "locl", "rlig", "liga", "clig", "calt", "rvrn", "rclt")


def subtables(lookup):
    for st in lookup.SubTable:
        yield getattr(st, "ExtSubTable", st)


def simple_map(lookup):
    """{glyph: glyph} when every subtable is a single (1) or alternate (3)
    substitution, else None. Alternate substitution gives the first alternate,
    which is what a shaper uses for a feature turned on with value 1."""
    out = {}
    for st in subtables(lookup):
        kind = type(st).__name__
        if kind == "SingleSubst":
            for k, v in st.mapping.items():
                out.setdefault(k, v)
        elif kind == "AlternateSubst":
            for k, v in st.alternates.items():
                if v:
                    out.setdefault(k, v[0])
        else:
            return None
    return out


def glyphs_read(lookup):
    """Every glyph name a lookup mentions as something to match (coverage,
    classes, context, ligature components). Outputs are included too, which
    only makes the check below more cautious."""
    seen = set()

    def walk(o, depth=0):
        if depth > 12 or o is None:
            return
        if isinstance(o, str):
            seen.add(o)
        elif isinstance(o, (list, tuple)):
            for x in o:
                walk(x, depth + 1)
        elif isinstance(o, dict):
            for k, v in o.items():
                walk(k, depth + 1)
                walk(v, depth + 1)
        elif hasattr(o, "__dict__"):
            for k, v in vars(o).items():
                if k in ("Format", "LookupType", "LookupFlag"):
                    continue
                walk(v, depth + 1)

    for st in subtables(lookup):
        walk(st)
    return seen


def glyphs_in(st):
    """glyphs_read for one subtable."""
    class One:
        SubTable = [st]
    return glyphs_read(One)


CHAIN_COVERAGE = ("BacktrackCoverage", "LookAheadCoverage")
CHAIN_CLASSES = ("BacktrackClassDef", "LookAheadClassDef")


def only_context(lookup, g):
    """True when every subtable that mentions glyph g uses it as backtrack or
    lookahead of a chaining context (format 2 or 3), never as a glyph the rule
    substitutes or matches first; those can be extended (mirror) with the
    alternate. Any other use returns False."""
    for st in subtables(lookup):
        if g not in glyphs_in(st):
            continue
        if type(st).__name__ != "ChainContextSubst" or st.Format not in (2, 3):
            return False
        if st.Format == 3:
            if any(g in c.glyphs for c in st.InputCoverage):
                return False
        else:
            if g in st.Coverage.glyphs:
                return False
            icd = st.InputClassDef
            if icd is not None and icd.classDefs.get(g, 0):
                return False
    return True


def mirror(font, lookup, pairs):
    """Wherever a glyph of pairs ({glyph: alternate}) is context of lookup, make
    the alternate context too, in the same class."""
    order = font.getReverseGlyphMap()
    for st in subtables(lookup):
        if st.Format == 3:
            for name in CHAIN_COVERAGE:
                for cov in getattr(st, name):
                    add = [pairs[g] for g in cov.glyphs if g in pairs and pairs[g] not in cov.glyphs]
                    if add:
                        cov.glyphs = sorted(cov.glyphs + add, key=order.__getitem__)
        else:
            for name in CHAIN_CLASSES:
                cd = getattr(st, name)
                if cd is None:
                    continue
                for g, alt in pairs.items():
                    if cd.classDefs.get(g, 0):
                        cd.classDefs[alt] = cd.classDefs[g]


def plan(font, tags):
    """-> (swap {glyph: glyph}, skipped {glyph: why}, complex [lookup index],
    contexts {lookup index: {glyph: alternate}} to extend with mirror())."""
    gsub = font["GSUB"].table
    lookups = gsub.LookupList.Lookup
    chosen = sorted(set().union(*(lookups_of(gsub, t) for t in tags)))
    maps = {i: simple_map(lookups[i]) for i in chosen}
    complex_ = [i for i, m in maps.items() if m is None]

    cmap = font.getBestCmap()
    encoded = set(cmap.values())
    # what each always-on lookup outside the baked set reads
    readers = {}
    for tag in ALWAYS_ON:
        if tag not in all_features(gsub):
            continue
        for i in lookups_of(gsub, tag) - set(chosen):
            readers.setdefault(i, (tag, glyphs_read(lookups[i])))
    for i in complex_:
        readers[i] = ("a contextual lookup of the baked features", glyphs_read(lookups[i]))

    swap, skipped, contexts = {}, {}, {}
    for g in sorted(encoded):
        cur = g
        for i in chosen:
            m = maps[i]
            if m is not None and cur in m:
                cur = m[cur]
        if cur == g or cur in encoded:
            continue
        reading = {i: tag for i, (tag, read) in readers.items() if g in read}
        if reading and not all(only_context(lookups[i], g) for i in reading):
            skipped[g] = ", ".join(sorted(set(reading.values())))
            continue
        swap[g] = cur
        for i in reading:
            contexts.setdefault(i, {})[g] = cur
    return swap, skipped, complex_, contexts


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("fonts", nargs="+")
    ap.add_argument("--features", required=True, help="comma/space separated tags that are baked")
    ap.add_argument("--skip", action="append", default=[], metavar="TAG=REGEX[|WHY]",
                    help="same as make_features.py: leave TAG out of matching fonts")
    ap.add_argument("--dry-run", action="store_true", help="report only, write nothing")
    ap.add_argument("-o", "--outdir", help="output directory (default: in place)")
    a = ap.parse_args()

    tags = a.features.replace(",", " ").split()
    rules = [SkipRule(r) for r in a.skip]
    for path in a.fonts:
        short = os.path.basename(path)
        font = TTFont(path)
        if "GSUB" not in font or "cmap" not in font:
            print(f"  {short}: no GSUB/cmap, nothing to do")
            continue
        have = set(all_features(font["GSUB"].table))
        ident = identity(font, path)
        use = [t for t in tags if t in have
               and not any(r.tag == t and r.matches(ident) for r in rules)]
        if not use:
            print(f"  {short}: none of the baked features is in this font, cmap kept")
            continue
        swap, skipped, complex_, contexts = plan(font, use)
        name = font["name"].getDebugName(16) or font["name"].getDebugName(1)
        cmap = font.getBestCmap()
        chars = {g: [c for c, n in cmap.items() if n == g] for g in swap}
        if not a.dry_run:
            lookups = font["GSUB"].table.LookupList.Lookup
            for i, pairs in contexts.items():
                mirror(font, lookups[i], pairs)
            if swap:
                for t in font["cmap"].tables:
                    if not t.isUnicode() or t.format == 14:
                        continue
                    for code, g in list(t.cmap.items()):
                        if g in swap:
                            t.cmap[code] = swap[g]
            if swap or a.outdir:
                out = os.path.join(a.outdir, short) if a.outdir else path
                if a.outdir:
                    os.makedirs(a.outdir, exist_ok=True)
                font.save(out)
        shown = " ".join(chr(c) for g in sorted(swap) for c in chars[g][:1])
        print(f"  {short}: {name!r} {len(swap)} character(s) now encode their "
              f"{'/'.join(use)} form" + (f": {shown}" if swap else ""))
        if skipped:
            for g in sorted(skipped):
                ch = "".join(chr(c) for c in [c for c, n in cmap.items() if n == g][:1])
                print(f"    note: {ch or g} not re-encoded: {skipped[g]} still reads it")
        if complex_:
            print(f"    note: {len(complex_)} contextual lookup(s) of the baked features "
                  f"are not touched; what they produce stays unencoded")


if __name__ == "__main__":
    main()
