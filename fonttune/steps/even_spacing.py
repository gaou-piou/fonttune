#!/usr/bin/env python3
"""Even out the optical spacing of letter pairs with a GPOS kern lookup.

A font can have sidebearings that look right glyph by glyph but give uneven gaps
between pairs. For every pair of lowercase letters (and of uppercase letters) of the
chosen scripts this measures the area between the outlines inside a zone (x-height /
cap height), clamps each side's profile at a depth so open shapes (ς, λ, c, ε) are not
over-credited, and adds a kern lookup moving each pair towards the median gap.
Accented letters share the correction of their base letter (class kerning), and the
font's own kerning is kept: a glyph pair it already kerns is left alone. A negative
correction is limited by the full-height outlines of the two glyphs it applies to (at
every master of a variable font, each glyph at the master where it reaches furthest),
so no pair that was clear comes closer than 10 units/1000 em. Legacy 'kern' table
kerning is copied into GPOS where the new feature would otherwise hide it from
shapers; right-to-left scripts that read the table keep reading it.

  even_spacing.py [--script latin,greek,cyrillic|all] [--ppem 16] [--report PAIRS]
                  [--stats] -o OUTDIR FONT...

Calibration: depth and strength are fitted per font to the pairs the designer kerned
by hand (the metric should ask for roughly those kerns); --max/--min follow the target
size (1 px / 0.1 px). Any of --depth --strength --max --min overrides its fit.
"""
import argparse, itertools, math, operator, os, statistics, unicodedata
from fontTools import unicodedata as ftunicode
from fontTools.ttLib import TTFont, newTable
from fontTools.pens.basePen import BasePen
from fontTools.otlLib.builder import (buildPairPosClassesSubtable, buildPairPosGlyphsSubtable,
                                     buildValue)
from fontTools.ttLib.tables import otTables as ot

SCRIPTS = ("latin", "greek", "cyrillic")
TAGS = {"latin": "latn", "greek": "grek", "cyrillic": "cyrl"}
CLEARANCE = 0.01        # of the em: what a correction must leave between two outlines


def base_letters(cmap, script):
    """{base codepoint: [member codepoints]} for lowercase and uppercase letters."""
    out = {"lower": {}, "upper": {}}
    for cp in cmap:
        ch = chr(cp)
        cat = unicodedata.category(ch)
        if cat not in ("Ll", "Lu"): continue
        try:
            if not unicodedata.name(ch).startswith(script.upper()): continue
        except ValueError: continue
        d = unicodedata.normalize("NFD", ch)
        if unicodedata.decomposition(ch).startswith("<"): continue   # ligatures etc
        b = ord(d[0])
        # beyond Latin Extended-B only accented forms join, under their base letter:
        # phonetic and small-capital letters would shift the median as bases
        if script == "latin" and cp > 0x24F and (b == cp or b > 0x24F): continue
        if b not in cmap or unicodedata.category(chr(b)) != cat: continue
        out["lower" if cat == "Ll" else "upper"].setdefault(b, []).append(cp)
    for k in out:   # base letter first, only keep groups whose base is itself a letter
        out[k] = {b: m for b, m in out[k].items() if b in m}
    return out


class Flat(BasePen):
    def __init__(self, gs):
        super().__init__(gs); self.segs = []; self.cur = self.start = None
    def _moveTo(self, p): self.cur = self.start = p
    def _lineTo(self, p): self.segs.append((self.cur, p)); self.cur = p
    def _curveToOne(self, a, b, c):
        p0 = self.cur
        for i in range(1, 9):
            t = i / 8; u = 1 - t
            self._lineTo((u**3*p0[0] + 3*u*u*t*a[0] + 3*u*t*t*b[0] + t**3*c[0],
                          u**3*p0[1] + 3*u*u*t*a[1] + 3*u*t*t*b[1] + t**3*c[1]))
    def _qCurveToOne(self, a, c):
        p0 = self.cur
        for i in range(1, 9):
            t = i / 8; u = 1 - t
            self._lineTo((u*u*p0[0] + 2*u*t*a[0] + t*t*c[0], u*u*p0[1] + 2*u*t*a[1] + t*t*c[1]))
    def _closePath(self):
        if self.cur != self.start: self._lineTo(self.start)
    _endPath = _closePath


def profile(gs, name, adv, top, rows=40):
    pen = Flat(gs); gs[name].draw(pen)
    L, R = [], []
    step = top / rows
    for i in range(rows):
        y = (i + .5) * step; xs = []
        for (x0, y0), (x1, y1) in pen.segs:
            if (y0 <= y < y1) or (y1 <= y < y0):
                xs.append(x0 + (y - y0) * (x1 - x0) / (y1 - y0))
        L.append(min(xs) if xs else None); R.append(adv - max(xs) if xs else None)
    return L, R


def clamp(P, depth):
    vals = [v for v in P if v is not None]
    if not vals: return None
    lim = min(vals) + depth
    return [min(lim, v) if v is not None else lim for v in P]


def pairpos_reader(gpos, lookups):
    """k(left, right) -> (XAdvance, varies) that these GPOS lookups give the pair, as
    a shaper applies them: the first subtable of a lookup that covers the pair wins,
    and the lookups add up. `varies`: the value has variation deltas."""
    tables = []
    for i in sorted(lookups):
        subs = []
        for st in gpos.LookupList.Lookup[i].SubTable:
            st = getattr(st, "ExtSubTable", st)
            if st.__class__.__name__ != "PairPos": continue
            subs.append((st, {g: n for n, g in enumerate(st.Coverage.glyphs)}, {}))
        if subs: tables.append(subs)

    def k(a, b):
        total, varies = 0, False
        for subs in tables:
            for st, cov, sets in subs:
                n = cov.get(a)
                if n is None: continue
                if st.Format == 1:
                    if n not in sets:
                        sets[n] = {}
                        for r in st.PairSet[n].PairValueRecord: sets[n].setdefault(r.SecondGlyph, r.Value1)
                    if b not in sets[n]: continue
                    v = sets[n][b]
                else:
                    v = st.Class1Record[st.ClassDef1.classDefs.get(a, 0)].Class2Record[
                        st.ClassDef2.classDefs.get(b, 0)].Value1
                if v is not None:
                    total += getattr(v, "XAdvance", 0) or 0
                    varies |= getattr(getattr(v, "XAdvDevice", None), "DeltaFormat", 0) == 0x8000
                break
        return total, varies
    return k


def langsystems(script):
    """Every LangSys of a GPOS Script, the default one first."""
    return [ls for ls in [script.DefaultLangSys, *(r.LangSys for r in script.LangSysRecord)] if ls]


def kern_indices(gpos, ls):
    """The kern lookups a language system switches on."""
    recs = gpos.FeatureList.FeatureRecord
    used = [*ls.FeatureIndex, *([ls.ReqFeatureIndex] if ls.ReqFeatureIndex != 0xFFFF else [])]
    return {i for n in used if recs[n].FeatureTag == "kern" for i in recs[n].Feature.LookupListIndex}


def has_kern_feature(gpos, ls):
    recs = gpos.FeatureList.FeatureRecord
    used = [*ls.FeatureIndex, *([ls.ReqFeatureIndex] if ls.ReqFeatureIndex != 0xFFFF else [])]
    return any(recs[n].FeatureTag == "kern" for n in used)


def script_systems(gpos, tag):
    """The language systems a shaper may use for text of script `tag`; None stands
    for a missing default one."""
    if gpos is None or gpos.ScriptList is None or gpos.FeatureList is None: return []
    recs = {r.ScriptTag: r.Script for r in gpos.ScriptList.ScriptRecord}
    sc = next((recs[t] for t in (tag, "DFLT", "dflt", "latn") if t in recs), None)
    return [sc.DefaultLangSys, *(r.LangSys for r in sc.LangSysRecord)] if sc else []


class Unconvertible(Exception):
    pass


def legacy_pairs(f):
    """{(left, right): value} of the 'kern' table as HarfBuzz applies it to
    horizontal text; Unconvertible when it cannot be read in full."""
    if "kerx" in f: raise Unconvertible("kerx table")
    out = {}
    if "kern" not in f: return out
    apple = f["kern"].version == 1.0 if hasattr(f["kern"], "version") else False
    if not hasattr(f["kern"], "kernTables"): raise Unconvertible("unreadable kern table")
    for st in f["kern"].kernTables:
        if not hasattr(st, "kernTable"): raise Unconvertible("kern subtable that cannot be read")
        c = st.coverage
        if apple:
            if c & 0x80: continue                       # vertical
            if c & 0x60: raise Unconvertible("cross-stream or variation kern subtable")
        else:
            if not c & 1: continue                      # vertical
            if c & 6: raise Unconvertible("minimum or cross-stream kern subtable")
        for pair, v in st.kernTable.items():
            out[pair] = v if not apple and c & 8 else out.get(pair, 0) + v
    return {p: v for p, v in out.items() if v}


def closure(f, codepoints):
    """Glyphs text of these characters can be shaped into (cmap, then GSUB)."""
    from fontTools import subset
    cmap = f.getBestCmap()
    s = subset.Subsetter()
    s.glyphs = {cmap[c] for c in codepoints if c in cmap}
    if "GSUB" in f and s.glyphs: f["GSUB"].closure_glyphs(s)
    return s.glyphs


def existing_kerning(f, scripts):
    """(kern(left, right) -> (value, varies) for the pairs of `scripts`,
    legacy pairs to copy into GPOS)."""
    gpos = f["GPOS"].table if "GPOS" in f else None
    hidden = gpos is None or gpos.ScriptList is None or not gpos.ScriptList.ScriptRecord or any(
        r.Script.DefaultLangSys is None
        or any(not has_kern_feature(gpos, ls) for ls in langsystems(r.Script))
        for r in gpos.ScriptList.ScriptRecord)
    # a shaper reads 'kern' exactly where GPOS has no kern feature
    pairs = legacy_pairs(f) if hidden and ("kern" in f or "kerx" in f) else {}
    sources = []
    for script in scripts:
        for ls in script_systems(gpos, TAGS[script]) or [None]:
            src = frozenset(kern_indices(gpos, ls)) if ls and has_kern_feature(gpos, ls) else None
            if src not in sources: sources.append(src)
    readers = [(lambda a, b: (pairs.get((a, b), 0), False)) if src is None
               else pairpos_reader(gpos, src) for src in sources]

    def kern(a, b):
        value, varies = 0, False
        for read in readers:
            v, d = read(a, b)
            value = value or v
            varies |= d
        return value, varies
    return kern, pairs


def store_regions(f, store, indices=None):
    """{tag: (start, peak, end)} of the regions of an item variation store."""
    tags = [a.axisTag for a in f["fvar"].axes]
    regions = store.VarRegionList.Region
    return [{t: (a.StartCoord, a.PeakCoord, a.EndCoord)
             for t, a in zip(tags, regions[i].VarRegionAxis) if a.PeakCoord}
            for i in (range(len(regions)) if indices is None else indices)]


def glyph_regions(f, name):
    """The variation regions that can move the outline or the advance of a glyph."""
    regions = []
    if "gvar" in f:
        todo, seen = [name], set()
        while todo:
            g = todo.pop()
            if g in seen: continue
            seen.add(g)
            regions += [v.axes for v in f["gvar"].variations.get(g, [])]
            if f["glyf"][g].isComposite(): todo += [c.glyphName for c in f["glyf"][g].components]
    if "CFF2" in f:
        store = getattr(f["CFF2"].cff.topDictIndex[0], "VarStore", None)
        if store is not None: regions += store_regions(f, store.otVarStore)
    if "HVAR" in f:
        hvar = f["HVAR"].table
        m = hvar.AdvWidthMap
        idx = m.mapping[name] if m else f.getGlyphID(name)
        if idx != 0xFFFFFFFF:
            data = hvar.VarStore.VarData[idx >> 16]
            deltas = data.Item[idx & 0xFFFF]
            regions += store_regions(f, hvar.VarStore,
                                     [i for i, d in zip(data.VarRegionIndex, deltas) if d])
    return regions


def masters(f, name):
    """Normalized locations at which a glyph of a variable font can be at an
    extreme. Only the axes that move this glyph count: with few of them, every
    combination of the values its deltas use; with many (the product grows with
    each axis), the default and its own masters."""
    if "fvar" not in f: return [None]
    values, peaks = {}, {()}
    for axes in glyph_regions(f, name):
        for t, triple in axes.items(): values.setdefault(t, {0.0}).update(triple)
        peaks.add(tuple(sorted((t, v[1]) for t, v in axes.items())))
    if math.prod(len(v) for v in values.values()) <= 64:
        tags = sorted(values)
        return [dict(zip(tags, c)) for c in itertools.product(*(sorted(values[t]) for t in tags))]
    return [dict(p) for p in sorted(peaks)]


def extents(gs, name, band):
    """Full-height outline profile: (first band, left ink edges, right margins) in
    horizontal bands of `band` units; inf where a band has no ink."""
    pen = Flat(gs); gs[name].draw(pen)
    lo, hi = {}, {}
    for (x0, y0), (x1, y1) in pen.segs:
        bottom, top = sorted((y0, y1))
        first, last = math.floor(bottom / band), math.floor(top / band)
        for i in range(first, last + 1):
            if first == last or y0 == y1:        # the whole segment is in this band
                xs = (x0, x1)
            else:
                xs = [x0 + (y - y0) * (x1 - x0) / (y1 - y0)
                      for y in (max(bottom, i * band), min(top, (i + 1) * band))]
            lo[i] = min(lo.get(i, math.inf), *xs)
            hi[i] = max(hi.get(i, -math.inf), *xs)
    if not lo: return 0, [], [], math.inf, math.inf
    first, adv = min(lo), gs[name].width
    rows = range(first, max(lo) + 1)
    L = [lo.get(i, math.inf) for i in rows]
    R = [adv - hi[i] if i in hi else math.inf for i in rows]
    return first, L, R, min(L), min(R)


class Outlines:
    """How far two glyphs may move together before their outlines get too close."""
    def __init__(self, f):
        upm = f["head"].unitsPerEm
        self.band, self.clear = upm / 250, upm * CLEARANCE
        self.font, self.sets, self.cache = f, {}, {}

    def glyphset(self, location):
        key = None if location is None else tuple(sorted(location.items()))
        if key not in self.sets:
            self.sets[key] = (self.font.getGlyphSet() if location is None else
                              self.font.getGlyphSet(location=location, normalized=True))
        return self.sets[key]

    def get(self, name):
        """The extents of a glyph over all its masters: in every band the ink
        that reaches furthest to each side, whichever master it comes from."""
        if name not in self.cache:
            left, right = {}, {}
            for loc in masters(self.font, name):
                first, L, R, _, _ = extents(self.glyphset(loc), name, self.band)
                for i, (x, y) in enumerate(zip(L, R), first):
                    left[i] = min(left.get(i, math.inf), x)
                    right[i] = min(right.get(i, math.inf), y)
            rows = range(min(left), max(left) + 1) if left else range(0)
            L = [left.get(i, math.inf) for i in rows]
            R = [right.get(i, math.inf) for i in rows]
            self.cache[name] = (rows.start, L, R, min(L, default=math.inf), min(R, default=math.inf))
        return self.cache[name]

    def limit(self, left, right, d):
        """`d` (negative) raised so that at no master the pair ends up closer than
        the clearance; a pair already closer than that is not tightened."""
        a0, _, aR, _, amin = self.get(left)
        b0, bL, _, bmin, _ = self.get(right)
        if amin + bmin + d >= self.clear: return d
        start, end = max(a0, b0), min(a0 + len(aR), b0 + len(bL))
        if start >= end: return d
        dist = min(map(operator.add, aR[start - a0:end - a0], bL[start - b0:end - b0]))
        if dist + d >= self.clear: return d
        return math.ceil(min(0, self.clear - dist))


def raw_gaps(prof, depth, top, kern, cmap):
    """{(l, r): (gap without kern, existing kern)} for one script/case block."""
    cl = {}
    for b, (L, R) in prof.items():
        cl[b] = (clamp(L, depth * top), clamp(R, depth * top))
    out = {}
    for l in cl:
        if l == 0x3C2: continue              # final sigma: no right neighbour
        for r in cl:
            g = sum(x + y for x, y in zip(cl[l][1], cl[r][0])) / len(cl[l][1])
            out[l, r] = (g, kern(cmap[l], cmap[r])[0])
    return out


def calibrate(blocks, kern, cmap, a):
    """Fit depth and strength to the designer's own kerning.

    For the pairs the font already kerns (by hand, so intent), the correction the
    metric would ask for (median - gap) should line up with the kern value. The depth
    with the best correlation wins, the least-squares slope becomes the strength."""
    best = None
    for depth in (0.10, 0.14, 0.18, 0.22, 0.28, 0.35, 0.45):
        xs, ys = [], []
        for prof, top in blocks:
            g = raw_gaps(prof, depth, top, kern, cmap)
            med = statistics.median(v[0] for v in g.values())
            for v, k in g.values():
                if k: xs.append(med - v); ys.append(k)
        if len(xs) < 30: return None
        mx, my = statistics.fmean(xs), statistics.fmean(ys)
        sxx = sum((x - mx) ** 2 for x in xs); syy = sum((y - my) ** 2 for y in ys)
        sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
        if sxx == 0 or syy == 0: continue
        r = sxy / (sxx * syy) ** .5
        slope = sum(x * y for x, y in zip(xs, ys)) / sum(x * x for x in xs)
        if best is None or r > best[0]: best = (r, depth, slope, len(xs))
    return best


def new_lookup(gpos, subtables, flag=0):
    lk = ot.Lookup(); lk.LookupType = 2; lk.LookupFlag = flag
    lk.SubTable = subtables; lk.SubTableCount = len(subtables)
    gpos.LookupList.Lookup.append(lk); gpos.LookupList.LookupCount = len(gpos.LookupList.Lookup)
    return gpos.LookupList.LookupCount - 1


def ensure_tables(f):
    """The GPOS table, with script, feature and lookup lists and a DFLT script."""
    if "GPOS" not in f:
        f["GPOS"] = newTable("GPOS"); f["GPOS"].table = gpos = ot.GPOS()
        gpos.Version = 0x00010000
        gpos.ScriptList = gpos.FeatureList = gpos.LookupList = None
    gpos = f["GPOS"].table
    if gpos.ScriptList is None:
        gpos.ScriptList = ot.ScriptList(); gpos.ScriptList.ScriptRecord = []
    if gpos.FeatureList is None:
        gpos.FeatureList = ot.FeatureList(); gpos.FeatureList.FeatureRecord = []
    if gpos.LookupList is None:
        gpos.LookupList = ot.LookupList(); gpos.LookupList.Lookup = []
    gpos.LookupList.LookupCount = len(gpos.LookupList.Lookup)
    scripts = gpos.ScriptList.ScriptRecord
    by_tag = {r.ScriptTag: r.Script for r in scripts}
    if "DFLT" not in by_tag:
        # every script without a record of its own lands here: keep what it got
        # from the shaper's next fallback (dflt, then latn)
        old = next((by_tag[t].DefaultLangSys for t in ("dflt", "latn") if t in by_tag), None)
        sc = ot.Script(); sc.DefaultLangSys = empty_langsys(old); sc.LangSysRecord = []
        rec = ot.ScriptRecord(); rec.ScriptTag = "DFLT"; rec.Script = sc
        scripts.insert(0, rec)
    for r in scripts:
        if r.Script.DefaultLangSys is None: r.Script.DefaultLangSys = empty_langsys()
    gpos.ScriptList.ScriptCount = len(scripts)
    return gpos


def right_to_left(tag):
    """Whether an OpenType script tag is that of a right-to-left script."""
    return ftunicode.script_horizontal_direction(ftunicode.ot_tag_to_script(tag), "LTR") == "RTL"


def split_rtl(f, legacy):
    """(the legacy pairs to copy into GPOS, the right-to-left scripts that need the
    'kern' table for the rest). The table holds right-to-left pairs in the order
    shapers apply to it, so they are left there instead of being copied."""
    if not legacy: return legacy, []
    chars = [c for c in f.getBestCmap() if unicodedata.bidirectional(chr(c)) in ("R", "AL")]
    glyphs = closure(f, chars)
    ltr = {p: v for p, v in legacy.items() if not (p[0] in glyphs or p[1] in glyphs)}
    if len(ltr) == len(legacy): return legacy, []
    scripts = sorted({ftunicode.script(chr(c)) for c in chars})
    return ltr, [tags for tags in (ftunicode.ot_tags_from_script(s) for s in scripts)
                 if right_to_left(tags[0])]


def keep_table_scripts(gpos, scripts):
    """Give each script (its OpenType tags) without a record one that does what
    DFLT did, so that a kern feature added to DFLT does not reach it."""
    records = gpos.ScriptList.ScriptRecord
    by_tag = {r.ScriptTag: r.Script for r in records}
    for tags in scripts:
        if any(t in by_tag for t in tags): continue
        sc = ot.Script(); sc.LangSysRecord = []
        sc.DefaultLangSys = empty_langsys(by_tag["DFLT"].DefaultLangSys)
        rec = ot.ScriptRecord(); rec.ScriptTag = tags[-1]; rec.Script = sc
        records.append(rec)
    records.sort(key=lambda r: r.ScriptTag)
    gpos.ScriptList.ScriptCount = len(records)


def empty_langsys(copy=None):
    ls = ot.LangSys(); ls.LookupOrder = None
    ls.ReqFeatureIndex = copy.ReqFeatureIndex if copy else 0xFFFF
    ls.FeatureIndex = list(copy.FeatureIndex) if copy else []
    ls.FeatureCount = len(ls.FeatureIndex)
    return ls


def variation_substitutions(gpos):
    fv = getattr(gpos, "FeatureVariations", None)
    return [s for r in (fv.FeatureVariationRecord if fv else [])
            for s in r.FeatureTableSubstitution.SubstitutionRecord]


def add_kerning(f, subtables, legacy):
    """Add a kern lookup that every script and language system applies, plus the
    `legacy` pairs for those that had no GPOS kern feature (they read 'kern').
    Where the table has right-to-left pairs, a right-to-left system without a kern
    feature gets none: it goes on reading the table. Returns how many were copied."""
    gpos = ensure_tables(f)
    legacy, table_scripts = split_rtl(f, legacy)
    keep_table_scripts(gpos, table_scripts)
    old = []
    if legacy:
        values = {p: (buildValue({"XAdvance": v}), None) for p, v in legacy.items()}
        # IgnoreMarks, as shapers apply the 'kern' table
        old = [new_lookup(gpos, [buildPairPosGlyphsSubtable(values, f.getReverseGlyphMap())], 8)]
    mine = new_lookup(gpos, subtables)
    recs = gpos.FeatureList.FeatureRecord
    systems = [ls for r in gpos.ScriptList.ScriptRecord for ls in langsystems(r.Script)]
    without = [ls for r in gpos.ScriptList.ScriptRecord
               if not (table_scripts and right_to_left(r.ScriptTag))
               for ls in langsystems(r.Script) if not has_kern_feature(gpos, ls)]
    subs = variation_substitutions(gpos)
    kerns = [r.Feature for r in recs if r.FeatureTag == "kern"]
    kerns += [s.Feature for s in subs if recs[s.FeatureIndex].FeatureTag == "kern"]
    for feature in {id(x): x for x in kerns}.values():
        feature.LookupListIndex.append(mine); feature.LookupCount = len(feature.LookupListIndex)
    if without:
        feat = ot.Feature(); feat.FeatureParams = None
        feat.LookupListIndex = [*old, mine]; feat.LookupCount = len(feat.LookupListIndex)
        rec = ot.FeatureRecord(); rec.FeatureTag = "kern"; rec.Feature = feat
        # the feature list stays sorted by tag (the spec asks for it): insert, renumber
        pos = next((i for i, r in enumerate(recs) if r.FeatureTag > "kern"), len(recs))
        recs.insert(pos, rec)
        for ls in {id(x): x for x in systems}.values():
            ls.FeatureIndex = [i + (i >= pos) for i in ls.FeatureIndex]
            if ls.ReqFeatureIndex != 0xFFFF and ls.ReqFeatureIndex >= pos: ls.ReqFeatureIndex += 1
        for s in subs:
            s.FeatureIndex += s.FeatureIndex >= pos
        for ls in {id(x): x for x in without}.values():
            ls.FeatureIndex.append(pos)
        for ls in systems:
            ls.FeatureCount = len(ls.FeatureIndex)
    gpos.FeatureList.FeatureCount = len(recs)
    return len(legacy)


def process(path, a):
    f = TTFont(path); gs = f.getGlyphSet(); cmap = f.getBestCmap(); hmtx = f["hmtx"]
    upm = f["head"].unitsPerEm; os2 = f["OS/2"]
    if f["post"].isFixedPitch:
        print(f"==> even_spacing: {os.path.basename(path)}: monospaced, skipped"); return
    zone = {"lower": getattr(os2, "sxHeight", 0) or upm // 2,
            "upper": getattr(os2, "sCapHeight", 0) or int(upm * .7)}
    sc = upm / 1000
    scripts = SCRIPTS if a.script == "all" else a.script.split(",")
    try:
        kern, legacy = existing_kerning(f, scripts)
    except Unconvertible as e:
        print(f"==> even_spacing: {os.path.basename(path)}: skipped, its own kerning cannot be "
              f"moved to GPOS ({e}) and would be lost"); return
    blocks, members = [], []      # blocks: (profiles, zone height); members: base -> glyph set
    for script in scripts:
        for case, groups in base_letters(cmap, script).items():
            top = zone[case]; prof, mem = {}, {}
            for b, cps in groups.items():
                n = cmap[b]
                L, R = profile(gs, n, hmtx[n][0], top)
                if all(v is None for v in L): continue
                prof[b] = (L, R); mem[b] = tuple(sorted({cmap[c] for c in cps}))
            if len(prof) >= 3: blocks.append((prof, top)); members.append(mem)
    depth, strength = a.depth, a.strength
    if depth is None or strength is None:
        cal = calibrate(blocks, kern, cmap, a)
        if cal and cal[0] >= 0.25:
            r, d, sl, n = cal
            depth = d if depth is None else depth
            strength = min(1.0, max(0.4, sl)) if strength is None else strength
            print(f"  calibrated on {n} designer-kerned pairs: depth {depth}, strength {strength:.2f} (r={r:.2f})")
        else:
            depth = 0.22 if depth is None else depth
            strength = 0.8 if strength is None else strength
            print(f"  calibration inconclusive ({'no data' if not cal else 'r=%.2f' % cal[0]}); using depth {depth}, strength {strength}")
    # A class-kerning subtable needs disjoint classes per side, but one glyph can
    # serve several letters (Latin I / Cyrillic І, a shared ka.cyrl...): the first
    # letter to claim a glyph keeps it, per side.
    own = ({}, {}); memside = []
    for mem in members:
        ms = ({}, {})
        for b, gl in mem.items():
            for side in (0, 1):
                keep = tuple(g for g in gl if own[side].setdefault(g, (id(mem), b)) == (id(mem), b))
                if keep: ms[side][b] = keep
        memside.append(ms)
    pairs = {}; exceptions = {}; before, after = [], []
    outlines = Outlines(f); corrected = tightened = held = 0
    for (prof, top), mem, (ml, mr) in zip(blocks, members, memside):
        g = raw_gaps(prof, depth, top, kern, cmap)
        gap = {k: v[0] + v[1] for k, v in g.items()}
        kerned = {k for k, v in g.items() if v[1]}
        target = statistics.median(gap.values())
        for (l, r), gv in gap.items():
            d = max(-a.max * sc, min(a.max * sc, (target - gv) * strength))
            if abs(d) < a.min * sc or (l, r) in kerned: d = 0
            d = int(round(d)); shown = d
            if d and l in ml and r in mr:
                pairs[ml[l], mr[r]] = (buildValue({"XAdvance": d}), None)
                # the class value holds for every member pair; each one that is
                # kerned already or has less room gets an exception
                for g1 in ml[l]:
                    for g2 in mr[r]:
                        if any(kern(g1, g2)): v = 0
                        elif d < 0: v = outlines.limit(g1, g2, d)
                        else: v = d
                        if d < 0 and not any(kern(g1, g2)):
                            tightened += 1; held += v != d
                        if v != d: exceptions[g1, g2] = (buildValue({"XAdvance": v}), None)
                        corrected += bool(v)
                        if (g1, g2) == (cmap[l], cmap[r]): shown = v
            before.append(gv); after.append(gv + shown)
            if a.report and chr(l) + chr(r) in a.report:
                print(f"  {chr(l)}{chr(r)}: gap {gv:6.1f}  target {target:6.1f}  kern {shown:+6.1f}")
    if a.stats and before:
        print(f"  gap spread (std, units/1000): {statistics.pstdev(before)/sc:.1f} -> "
              f"{statistics.pstdev(after)/sc:.1f}   ({len(pairs)} class pairs)")
    if held:
        print(f"  {held} of {tightened} tightening corrections reduced or dropped: the outlines "
              f"leave no room{' at some master' if 'fvar' in f else ''}")
    if not a.out: return
    copied = 0
    if corrected:
        glyphs = f.getReverseGlyphMap()
        # one lookup: the first subtable that has the pair wins, so exceptions go first
        subtables = [buildPairPosGlyphsSubtable(exceptions, glyphs)] if exceptions else []
        copied = add_kerning(f, subtables + [buildPairPosClassesSubtable(pairs, glyphs)], legacy)
    os.makedirs(a.out, exist_ok=True)
    f.save(os.path.join(a.out, os.path.basename(path)))
    if copied:
        print(f"  copied {copied} pairs of the legacy kern table into GPOS")
    print(f"==> even_spacing: {os.path.basename(path)}: {len(pairs) if corrected else 0} class-pair corrections")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("fonts", nargs="+"); p.add_argument("-o", "--out")
    p.add_argument("--script", default="all", help="comma list of latin,greek,cyrillic, or all")
    p.add_argument("--ppem", type=float, default=16, help="target size; sets --max (~1px) and --min (~0.1px)")
    p.add_argument("--strength", type=float, default=None, help="default: fitted to the font's own kerning")
    p.add_argument("--depth", type=float, default=None, help="profile depth as fraction of the zone (default: fitted)")
    p.add_argument("--max", type=float, default=None, help="max |kern| in units/1000 em (default 1000/ppem)")
    p.add_argument("--min", type=float, default=None, help="skip corrections below this (default 100/ppem)")
    p.add_argument("--report", type=lambda v: v.split(","), help="comma list of pairs to print")
    p.add_argument("--stats", action="store_true")
    a = p.parse_args()
    a.max = 1000 / a.ppem if a.max is None else a.max
    a.min = 100 / a.ppem if a.min is None else a.min
    for fp in a.fonts: process(fp, a)
