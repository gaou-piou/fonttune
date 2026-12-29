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
order as HarfBuzz would apply them. The other lookups are taken in the order of
the shaper of the character's script (shapers.py). Where the character ends up on a glyph no
character reaches, the cmap entry is pointed at that glyph. The text shapes
to the same glyphs as before (the substitution found nothing left to do) and
the autohinter now sees an ordinary letter.

Only features that are on for ALL text are worth this: it is the same decision
as baking them, so it follows the `features` step and takes the same tags.

CFF fonts
---------
The autohinter works from the cmap; the CFF hinter reads the stem hints stored in
each glyph. There the alternates whose hints miss the letter's height are also
re-hinted with fontforge (cff_hints.py).

Lookups that read the character
-------------------------------
Another lookup may read the character's old glyph: a ligature (fi, or the
hidden logo ligatures of Google Sans, which alone kept its `a` unencoded), an
optional feature (smcp), the context of a calt rule. Once the cmap points at
the alternate that lookup only ever sees the alternate, so it is taught to treat
the alternate as it treated the old glyph (gsub_alike.py). Text shaped with the
default features comes out as before; optional features (smcp, tnum, ...) get
the missing entries and keep the rules the font already has for the alternate.
Turning calt off no longer brings the old form back: the cmap has the new one.

What it leaves alone
--------------------
  * contextual and multiple/ligature substitutions of the baked features: they
    depend on the neighbours, so no single glyph answers "what is this
    character now";
  * a character some lookup cannot treat the same way in both forms (a ligature
    spelled with the alternate only, or giving another glyph in the end):
    encoding it would change the text. These are listed with the features of
    that lookup (optional features never count);
  * a character in text the bake does not reach: a language system without the
    carrier feature (--target) gets only the baked tags it registers itself, and
    a space, digit or arrow is shared by every script of the font;
  * glyphs that are already encoded (a Private Use code, as Inter gives its
    alternates, does not count: the autohinter knows no script for it).

Usage
-----
    feature_cmap.py --features ss01,ss02,cv07 FONT...
    feature_cmap.py --features ss01 --dry-run FONT...
    feature_cmap.py --features ss03 --skip 'ss03=SF ?Mono|un-slashes the zero' FONT...

The font is edited in place, or written to -o OUTDIR under the same name.
"""
import argparse
import os
import re
import sys
from pathlib import Path

from fontTools import unicodedata
from fontTools.ttLib import TTFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cff_hints  # noqa: E402
from gsub_alike import Refused, called_by, edits, produced, reaches, subtables  # noqa: E402
from make_features import SkipRule, all_features, identity, lookups_of  # noqa: E402
from shapers import DEFAULT, LAST, STAGES, models, script_tags  # noqa: E402

# Features no shaper applies unless asked. Everything else (calt, liga, ccmp,
# locl, the script shaping features) reaches ordinary text, which must not change.
OPTIONAL = re.compile(r"aalt|salt|ss\d\d|cv\d\d|smcp|c2sc|pcap|c2pc|unic|titl|onum|lnum|pnum|tnum|"
                      r"zero|case|sups|subs|sinf|ordn|swsh|cswh|dlig|hlig|hist|nalt|ornm|afrc")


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


def runs(gsub, model=DEFAULT):
    """-> ({lookup index: {(stage, index) it runs at}}, {lookup index: {feature
    tags}}) for every lookup the model (shapers.py) reaches, directly or through a
    contextual lookup. rvrn has its own stage before all others."""
    shaper, scripts = model
    records = gsub.FeatureList.FeatureRecord
    if shaper is None:
        wanted = range(len(records))
    else:
        systems = [ls for sr in gsub.ScriptList.ScriptRecord if sr.ScriptTag in scripts
                   for ls in (sr.Script.DefaultLangSys,
                              *(lr.LangSys for lr in sr.Script.LangSysRecord or [])) if ls]
        wanted = {i for ls in systems for i in (*ls.FeatureIndex, getattr(ls, "ReqFeatureIndex", 0xFFFF))
                  if i not in (0xFFFF, None)}
    features = [(records[i].FeatureTag, records[i].Feature) for i in wanted]
    variations = getattr(gsub, "FeatureVariations", None)
    for rec in variations.FeatureVariationRecord if variations else []:
        features += [(records[s.FeatureIndex].FeatureTag, s.Feature)
                     for s in rec.FeatureTableSubstitution.SubstitutionRecord
                     if s.FeatureIndex in wanted]
    stages = STAGES.get(shaper, {})
    when, tags = {}, {}
    for tag, feature in features:
        for i in feature.LookupListIndex:
            when.setdefault(i, set()).add((-1 if tag == "rvrn" else stages.get(tag, LAST), i))
            tags.setdefault(i, set()).add(tag)
    todo = list(when)
    while todo:
        i = todo.pop()
        for j in called_by(gsub.LookupList.Lookup[i]):
            if when[i] - when.get(j, set()) or tags[i] - tags.get(j, set()):
                when.setdefault(j, set()).update(when[i])
                tags.setdefault(j, set()).update(tags[i])
                todo.append(j)
    return when, tags


def language_systems(gsub):
    """{script tag: [{feature indices} of each of its language systems]}"""
    out = {}
    for sr in gsub.ScriptList.ScriptRecord:
        langs = [sr.Script.DefaultLangSys, *(lr.LangSys for lr in sr.Script.LangSysRecord or [])]
        out[sr.ScriptTag] = [{*ls.FeatureIndex, getattr(ls, "ReqFeatureIndex", 0xFFFF)} - {0xFFFF, None}
                             if ls else set() for ls in langs]
    return out


def private_use(code):
    return 0xE000 <= code <= 0xF8FF or code >= 0xF0000


def unicode_maps(font):
    return [t for t in font["cmap"].tables if t.isUnicode() and t.format != 14]


def mark_classes(font):
    """-> keep(old, new): put the mark new in the mark filtering sets and the
    attachment class of old, so that lookups which skip other marks still see it.
    Raises Refused, changing nothing, when new is of another attachment class."""
    gdef = font["GDEF"].table if "GDEF" in font else None
    sets = getattr(gdef, "MarkGlyphSetsDef", None)
    attach = getattr(gdef, "MarkAttachClassDef", None)
    classes = attach.classDefs if attach else {}
    by_class = any(lookup.LookupFlag & 0xFF00 for tag in ("GSUB", "GPOS")
                   if tag in font and font[tag].table.LookupList
                   for lookup in font[tag].table.LookupList.Lookup)
    order = font.getReverseGlyphMap()

    def check(old, new):
        if by_class and classes.get(new, 0) not in (0, classes.get(old, 0)):
            raise Refused("GDEF (mark attachment class)")

    def keep(old, new):
        if classes.get(old):
            classes[new] = classes[old]
        for coverage in sets.Coverage if sets else []:
            if old in coverage.glyphs and new not in coverage.glyphs:
                coverage.glyphs = sorted([*coverage.glyphs, new], key=order.__getitem__)
    return check, keep


def plan(font, tags, target="calt"):
    """-> (swap {glyph: glyph}, skipped {glyph: why}, complex [lookup index]).
    Teaches the lookups that read a swapped glyph about its alternate, in font."""
    gsub = font["GSUB"].table
    lookups = gsub.LookupList.Lookup
    chosen = sorted(set().union(*(lookups_of(gsub, t) for t in tags)))
    # rvrn runs before everything, on all text: a single substitution there is as
    # certain as a baked one (not under FeatureVariations, where it is conditional)
    first = [] if getattr(gsub, "FeatureVariations", None) else \
        sorted(lookups_of(gsub, "rvrn") - set(chosen))
    maps = {i: simple_map(lookups[i]) for i in [*first, *chosen]}
    complex_ = [i for i in chosen if maps[i] is None]
    steps = [((-1, i), i) for i in first] + [((LAST, i), i) for i in chosen]
    start, end = (-2, 0), (LAST + 1, 0)

    def baked(g, after, before):
        """g once the certain substitutions between two positions have run."""
        for position, i in steps:
            if after < position < before and maps[i] is not None:
                g = maps[i].get(g, g)
        return g

    def nested(index, g):
        single = simple_map(lookups[index])
        return None if single is None else single.get(g, g)

    order = font.getReverseGlyphMap()
    outputs = produced(lookups)
    for t in font["cmap"].tables:       # variation sequences name their glyph directly
        if t.format == 14:
            outputs.update(g for pairs in t.uvsDict.values() for _, g in pairs if g)
    classes = font["GDEF"].table.GlyphClassDef if "GDEF" in font else None
    marks = {g for g, c in classes.classDefs.items() if c == 3} if classes else set()
    systems = language_systems(gsub)
    have = set(systems)
    records = gsub.FeatureList.FeatureRecord
    # make_features bakes into every target record; a font without one gets it everywhere
    carried = any(r.FeatureTag == target for r in records)

    def unbaked(g, cur, chars):
        """The scripts whose text would not turn g into cur once the tags are baked:
        a language system without the target gets only the tags it registers itself."""
        if not carried:
            return []
        out = []
        for script in sorted(script_tags(chars, have)):
            for here in systems[script]:
                if any(records[i].FeatureTag == target for i in here):
                    continue
                own = set().union(*(records[i].Feature.LookupListIndex for i in here
                                    if records[i].FeatureTag in tags))
                x = g
                for i in [*first, *chosen]:
                    if (i in own or i in first) and maps[i] is not None:
                        x = maps[i].get(x, x)
                if x != cur:
                    out.append(script.strip())
                    break
        return out

    arabic = any(unicodedata.script(chr(c)) == "Arab" for c in font.getBestCmap())
    reached = {}                        # model -> runs(gsub, model)
    variations = getattr(gsub, "FeatureVariations", None)
    listed = {i for feature in (
        *(r.Feature for r in gsub.FeatureList.FeatureRecord),
        *(s.Feature for v in (variations.FeatureVariationRecord if variations else [])
          for s in v.FeatureTableSubstitution.SubstitutionRecord))
        for i in feature.LookupListIndex}

    def sees(i, g):
        """Can lookup i ever be applied to g?"""
        return i in listed or reaches(lookups, i, g, order)

    def follow(g, shaping, old, new, after, todo, seen):
        """Make the lookups after position `after` give, in the model `shaping`,
        the same text for the old glyph as for the new one; collect the changes in
        todo, or raise Refused with the features in the way. g: the character's
        glyph; shaping: every model its text can be shaped by."""
        model, others = shaping[0], shaping[1:]
        if (model, old, new, after) in seen:
            return
        seen.add((model, old, new, after))
        when, used_by = reached[model]
        for i in sorted(when):
            for position in sorted(p for p in when[i] if p > after):
                a, b = baked(old, after, position), baked(new, after, position)
                if a == b:
                    continue

                def same(x, y, position=position):
                    if baked(x, position, end) != baked(y, position, end):
                        return False
                    follow(g, shaping, x, y, position, todo, seen)
                    return True

                optional = all(OPTIONAL.fullmatch(tag) for tag in used_by[i])
                try:
                    found = edits(lookups[i], a, b, order=order, same=same, nested=nested,
                                  src_arrives=a in outputs, frozen=maps.get(i) is not None,
                                  keep_own=optional)
                    if found and not optional and sees(i, b):
                        # a rule for b would also reach the character b already stands
                        # for, or this one where its text holds b without the rule
                        if b in coded or any(baked(g, start, p) == b for m in (model, *others)
                                             for p in reached[m][0].get(i, ())):
                            raise Refused
                    todo.extend(found)
                except Refused as e:
                    if optional:    # it gets no entry for the alternate; no default text goes there
                        continue
                    raise Refused(*(e.args or sorted(used_by[i]))) from None

    # a Private Use code gives a glyph no script, so it does not make it hinted
    encoded = {g for c, g in font.getBestCmap().items() if not private_use(c)}
    coded = set(font.getBestCmap().values())
    swap, skipped = {}, {}
    check_marks, keep_marks = mark_classes(font)
    for g in sorted(encoded):
        cur = baked(g, start, end)
        if cur == g or cur in encoded:
            continue
        todo = []
        try:
            if (g in marks) != (cur in marks):
                raise Refused("GDEF (one of the two is a mark)")
            check_marks(g, cur)
            chars = [chr(c) for c, n in font.getBestCmap().items() if n == g and not private_use(c)]
            where = unbaked(g, cur, chars)
            if where:
                raise Refused(f"{'/'.join(where)} text (the baked features do not reach it)")
            shaping = models(chars, have, arabic)
            for model in shaping:
                if model not in reached:
                    reached[model] = runs(gsub, model)
            seen = set()
            for k, model in enumerate(shaping):
                follow(g, [model, *shaping[:k], *shaping[k + 1:]], g, cur, start, todo, seen)
        except Refused as e:
            if cur not in coded:    # with a Private Use code it stays as it was, unreported
                skipped[g] = ", ".join(e.args)
            continue
        for edit in todo:
            edit()
        keep_marks(g, cur)
        swap[g] = cur
    return swap, skipped, complex_


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("fonts", nargs="+")
    ap.add_argument("--features", required=True, help="comma/space separated tags that are baked")
    ap.add_argument("--skip", action="append", default=[], metavar="TAG=REGEX[|WHY]",
                    help="same as make_features.py: leave TAG out of matching fonts")
    ap.add_argument("--target", default="calt",
                    help="same as make_features.py: the carrier feature (default: calt)")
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
        swap, skipped, complex_ = plan(font, use, a.target)
        name = font["name"].getDebugName(16) or font["name"].getDebugName(1)
        cmap = font.getBestCmap()
        chars = {g: [c for c, n in cmap.items() if n == g] for g in swap}
        hinted, kept = [], {}
        if not a.dry_run:
            if swap:
                for t in unicode_maps(font):
                    for code, g in list(t.cmap.items()):
                        if g in swap:
                            t.cmap[code] = swap[g]
                hinted, kept = cff_hints.fix(path, font, sorted(set(swap.values())))
            if swap or a.outdir:
                out = os.path.join(a.outdir, short) if a.outdir else path
                if a.outdir:
                    os.makedirs(a.outdir, exist_ok=True)
                font.save(out)
        shown = " ".join(chr(c) for g in sorted(swap) for c in chars[g][:1])
        print(f"  {short}: {name!r} {len(swap)} character(s) now encode their "
              f"{'/'.join(use)} form" + (f": {shown}" if swap else ""))
        if hinted:
            print(f"    re-hinted: {' '.join(hinted)} (their CFF hints missed the letter's height)")
        for why in sorted(set(kept.values())):
            names = " ".join(g for g in kept if kept[g] == why)
            print(f"    note: {names} keep(s) CFF hints that miss the letter's height: {why}")
        if skipped:
            reasons = {}
            for g in sorted(skipped):
                ch = next((chr(c) for c, n in cmap.items() if n == g), g)
                reasons.setdefault(skipped[g], []).append(ch)
            for why, chars in reasons.items():
                print(f"    note: {' '.join(chars)} not re-encoded: {why} would shape differently; "
                      "the alternate stays unaligned where the autohinter cannot follow GSUB")
        if complex_:
            print(f"    note: {len(complex_)} contextual lookup(s) of the baked features "
                  f"are not touched; what they produce stays unencoded")


if __name__ == "__main__":
    main()
