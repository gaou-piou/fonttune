"""Teach a GSUB lookup to treat one glyph (an alternate) as it treats another.

feature_cmap.py points a character at its alternate. Every lookup that reads the
character's old glyph has to do the same for the alternate, or text stops
shaping as before: a ligature falls apart, small caps skip the letter. edits()
works out what one lookup lacks.

"The same" means the same text in the end, not the same rule. A font often has
its own rules for the alternate (f j -> f_j next to f j.ss03 -> f_j.ss03, one
context for proportional digits and one for tabular ones): those are kept when
both paths meet again, and only what is missing is added. A feature the user has
to ask for keeps its own rule for the alternate even when it leads elsewhere.
"""
from itertools import combinations

from fontTools.ttLib.tables import otTables


class Refused(Exception):
    """The lookup cannot be made to treat the two alike without changing other text."""


def subtables(lookup):
    for st in lookup.SubTable:
        yield getattr(st, "ExtSubTable", st)


def objects(o, depth=0):
    """o and everything below it: the records, lists, dicts and glyph names of a table."""
    if depth > 12 or o is None:
        return
    yield o
    if isinstance(o, (list, tuple)):
        children = o
    elif isinstance(o, dict):
        children = [*o.keys(), *o.values()]
    elif hasattr(o, "__dict__"):
        children = [v for k, v in vars(o).items() if k not in ("Format", "LookupType", "LookupFlag")]
    else:
        return
    for child in children:
        yield from objects(child, depth + 1)


def glyphs_read(lookup):
    """Every glyph name a lookup mentions, as input or as output."""
    return {o for st in subtables(lookup) for o in objects(st) if isinstance(o, str)}


def called_by(lookup):
    """Indices of the lookups a contextual lookup applies where its rules match."""
    return {o.LookupListIndex for st in subtables(lookup) for o in objects(st)
            if type(o).__name__ == "SubstLookupRecord"}


def reaches(lookups, index, glyph, order):
    """Can a contextual lookup apply lookup index where glyph stands? True unless
    every rule calling it shows otherwise. A lookup that reads more than one glyph
    may meet glyph further on, so it always can."""
    if not {type(st).__name__ for st in subtables(lookups[index])} <= \
            {"SingleSubst", "MultipleSubst", "AlternateSubst"}:
        return True
    for lookup in lookups:
        if index not in called_by(lookup):
            continue
        for st in subtables(lookup):
            parts = _spelled_out(st) if st.Format == 1 else [st]
            for part in parts:
                for rule in [_format3(part, order)] if part.Format == 3 else _format2(part, order):
                    back, inputs, _ = rule.shape
                    for n, (at, called) in enumerate(rule.actions):
                        # an earlier action may have changed what stands there
                        if called == index and (n or at >= inputs or glyph in rule.sets[back + at]):
                            return True
    return False


def produced(lookups):
    """Glyphs some substitution gives as output: they can reach a lookup whatever the cmap says."""
    out = set()
    for lookup in lookups:
        for st in subtables(lookup):
            for name in ("mapping", "alternates"):
                for v in getattr(st, name, {}).values():
                    out.update([v] if isinstance(v, str) else v)
            for ligs in getattr(st, "ligatures", {}).values():
                out.update(lig.LigGlyph for lig in ligs)
            out.update(getattr(st, "Substitute", []))
    return out


def _tuple(glyphs):
    return (glyphs,) if isinstance(glyphs, str) else tuple(glyphs)


def _alike(old, new, same):
    """Do two outputs end up as the same text? same(glyph, glyph) decides per glyph."""
    old, new = _tuple(old), _tuple(new)
    return len(old) == len(new) and all(a == b or same(a, b) for a, b in zip(old, new))


def _one_to_one(lookup, attr, src, dst, same, frozen, keep_own):
    """Single, multiple and alternate substitution: the first subtable with a glyph wins."""
    def first(g):
        return next((getattr(st, attr) for st in subtables(lookup) if g in getattr(st, attr)), None)

    of_src, of_dst = first(src), first(dst)
    if of_src is None and of_dst is None:     # the pair goes on as it came
        return []
    if keep_own and of_dst is not None:
        return []
    old = of_src[src] if of_src is not None else src
    new = of_dst[dst] if of_dst is not None else dst
    if frozen and attr == "alternates":     # baking a feature takes the first alternate
        old, new = _tuple(old)[:1], _tuple(new)[:1]
    if _alike(old, new, same):
        return []
    if of_src is None or of_dst is not None or frozen:
        raise Refused
    return [lambda: of_src.__setitem__(dst, of_src[src])]


def _ligatures(lookup, src, dst, same, src_arrives, frozen, keep_own):
    """Ligatures spelled with src are spelled with dst too. src itself stays only
    when some substitution can still produce it; otherwise it is dead and is
    rewritten in place, so that several re-encoded letters do not multiply the
    ligatures."""
    entries = [(st, first, lig) for st in subtables(lookup)
               for first, ligs in st.ligatures.items() for lig in ligs]
    have = {}
    for _, first, lig in entries:
        have.setdefault((first, *lig.Component), lig.LigGlyph)
    for seq, out in have.items():
        if dst in seq and not keep_own:
            old = tuple(src if g == dst else g for g in seq)
            if old not in have or not _alike(have[old], out, same):
                raise Refused
    todo = []
    for st, first, lig in entries:
        seq = (first, *lig.Component)
        at = [i for i, g in enumerate(seq) if g == src]
        if not at:
            continue
        picks = ([p for n in range(1, len(at) + 1) for p in combinations(at, n)]
                 if src_arrives else [tuple(at)])
        for pick in picks:
            new = tuple(dst if i in pick else g for i, g in enumerate(seq))
            if new in have:
                if not keep_own and not _alike(lig.LigGlyph, have[new], same):
                    raise Refused
                continue
            if frozen:
                raise Refused
            have[new] = lig.LigGlyph
            todo.append(lambda st=st, first=first, lig=lig, new=new:
                        _spell(st, first, lig, new, src_arrives))
    return todo


def _spell(st, first, lig, new, keep):
    """Add the ligature lig of first, spelled new; without keep, move lig there.
    Running it twice does nothing the second time."""
    if keep:
        if any((new[0], *x.Component) == new for x in st.ligatures.get(new[0], [])):
            return
        entry = otTables.Ligature()
        entry.LigGlyph = lig.LigGlyph
    elif new[0] == first:
        lig.Component, lig.CompCount = list(new[1:]), len(new)
        return
    elif lig not in st.ligatures.get(first, []):
        return
    else:
        entry = lig
        st.ligatures[first].remove(lig)
        if not st.ligatures[first]:
            del st.ligatures[first]
    entry.Component, entry.CompCount = list(new[1:]), len(new)
    into = st.ligatures.setdefault(new[0], [])
    # a shaper takes the first ligature that matches: longest first
    at = next((i for i, x in enumerate(into) if len(x.Component) < len(entry.Component)), len(into))
    into.insert(at, entry)


# ── contexts ────────────────────────────────────────────────────────────────

class _Rule:
    """One (chaining) context rule as sets of glyphs: backtrack, input, lookahead.
    add[k](g) puts g in position k; None where the table cannot express that."""

    def __init__(self, shape, sets, add, actions):
        self.shape, self.sets, self.add, self.actions = shape, sets, add, actions


def _actions(records):
    return tuple((r.SequenceIndex, r.LookupListIndex) for r in records)


def _add_to_coverage(coverage, glyph, order):
    if glyph not in coverage.glyphs:
        coverage.glyphs = sorted([*coverage.glyphs, glyph], key=order.__getitem__)


def _format3(st, order):
    chain = type(st).__name__ == "ChainContextSubst"
    parts = ([st.BacktrackCoverage, st.InputCoverage, st.LookAheadCoverage] if chain
             else [[], st.Coverage, []])
    covs = [c for part in parts for c in part]
    return _Rule(tuple(map(len, parts)), [set(c.glyphs) for c in covs],
                 [lambda g, c=c: _add_to_coverage(c, g, order) for c in covs],
                 _actions(st.SubstLookupRecord))


def _format2(st, order):
    """Class based rules. Adding a glyph to a position means giving it the class
    of the others there, which only a glyph of class 0 can take."""
    chain = type(st).__name__ == "ChainContextSubst"
    defs = ((st.BacktrackClassDef, st.InputClassDef, st.LookAheadClassDef) if chain
            else (None, st.ClassDef, None))
    sets_by_class = {}

    def members(cd, k):
        if (id(cd), k) not in sets_by_class:
            classes = cd.classDefs if cd is not None else {}
            sets_by_class[id(cd), k] = (
                {g for g, c in classes.items() if c == k} if k
                else set(order) - {g for g, c in classes.items() if c})
        return sets_by_class[id(cd), k]

    def adder(cd, k, coverage=None):
        def add(g):
            if cd is not None and k and not cd.classDefs.get(g, 0):
                cd.classDefs[g] = k
            if coverage is not None:
                _add_to_coverage(coverage, g, order)

        def can(g):
            return (cd.classDefs.get(g, 0) if cd is not None else 0) in (0, k)
        return add, can

    prefix = "ChainSubClass" if chain else "SubClass"
    rules = []
    for first, group in enumerate(getattr(st, f"{prefix}Set")):
        for rule in getattr(group, f"{prefix}Rule") if group else []:
            back = list(rule.Backtrack) if chain else []
            rest = list(rule.Input if chain else rule.Class)
            ahead = list(rule.LookAhead) if chain else []
            spots = ([(defs[0], k) for k in back] + [(defs[1], k) for k in (first, *rest)]
                     + [(defs[2], k) for k in ahead])
            sets, add = [], []
            for n, (cd, k) in enumerate(spots):
                head = n == len(back)
                sets.append(members(cd, k) & set(st.Coverage.glyphs) if head else members(cd, k))
                add.append(adder(cd, k, st.Coverage if head else None))
            rules.append(_Rule((len(back), 1 + len(rest), len(ahead)), sets, add,
                               _actions(rule.SubstLookupRecord)))
    return rules


def _spelled_out(st):
    """A format 1 (chaining) context, rules written glyph by glyph, as the format
    3 subtables that do the same, in rule order."""
    def coverage(glyph):
        c = otTables.Coverage()
        c.glyphs = [glyph]
        return c

    chain = type(st).__name__ == "ChainContextSubst"
    prefix = "ChainSub" if chain else "Sub"
    out = []
    for first, rules in zip(st.Coverage.glyphs, getattr(st, f"{prefix}RuleSet")):
        for rule in getattr(rules, f"{prefix}Rule") if rules else []:
            new = type(st)()
            new.Format = 3
            inputs = [coverage(g) for g in (first, *rule.Input)]
            if chain:
                new.BacktrackCoverage = [coverage(g) for g in rule.Backtrack]
                new.InputCoverage = inputs
                new.LookAheadCoverage = [coverage(g) for g in rule.LookAhead]
                new.BacktrackGlyphCount = len(new.BacktrackCoverage)
                new.InputGlyphCount = len(inputs)
                new.LookAheadGlyphCount = len(new.LookAheadCoverage)
            else:
                new.Coverage = inputs
                new.GlyphCount = len(inputs)
            new.SubstLookupRecord = rule.SubstLookupRecord
            new.SubstCount = len(rule.SubstLookupRecord)
            out.append(new)
    return out


def _wrapped(like, st):
    """st inside an extension subtable when like is one."""
    if not hasattr(like, "ExtSubTable"):
        return st
    ext = otTables.ExtensionSubst()
    ext.Format, ext.ExtensionLookupType, ext.ExtSubTable = 1, like.ExtensionLookupType, st
    return ext


def _spell_out(lookup, glyphs):
    """Rewrite in place the format 1 subtables that mention one of glyphs. The
    lookup does the same afterwards, so this is safe even if nothing follows."""
    out, changed = [], False
    for raw in lookup.SubTable:
        st = getattr(raw, "ExtSubTable", raw)
        if st.Format == 1 and glyphs & {o for o in objects(st) if isinstance(o, str)}:
            out += [_wrapped(raw, part) for part in _spelled_out(st)]
            changed = True
        else:
            out.append(raw)
    if changed:
        lookup.SubTable, lookup.SubTableCount = out, len(out)


def _parallel(rule, k, glyph, rules):
    """Is there a rule doing the same with glyph at position k, wherever rule matches?"""
    return any(
        other.shape == rule.shape and other.actions == rule.actions and glyph in other.sets[k]
        and all(rule.sets[j] <= other.sets[j] for j in range(len(rule.sets)) if j != k)
        for other in rules)


def _comes_back(rule, k, src, dst, same, nested):
    """A rule for dst alone is harmless when all it does is turn dst back into
    what src would be anyway."""
    position = k - rule.shape[0]
    if not rule.actions or not 0 <= position < rule.shape[1]:
        return False
    glyph = dst
    for at, index in rule.actions:
        if at != position:
            return False
        glyph = nested(index, glyph)
        if glyph is None:
            return False
    return _alike(src, glyph, same)


def _contexts(rules, src, dst, same, nested, frozen, keep_own):
    todo = []
    for rule in rules:
        for k, glyphs in enumerate(rule.sets):
            has_src, has_dst = src in glyphs, dst in glyphs
            if has_src == has_dst or _parallel(rule, k, dst if has_src else src, rules):
                continue
            if has_dst:
                if keep_own or _comes_back(rule, k, src, dst, same, nested):
                    continue
                raise Refused
            add = rule.add[k]
            if isinstance(add, tuple):
                add, can = add
                if not can(dst):
                    raise Refused
            if frozen:
                raise Refused
            todo.append(lambda add=add: add(dst))
    return todo


def _reverse(st, src, dst, order, same, frozen, keep_own):
    subs = dict(zip(st.Coverage.glyphs, st.Substitute))
    todo = []
    for cov in [*st.BacktrackCoverage, *st.LookAheadCoverage]:
        if (src in cov.glyphs) == (dst in cov.glyphs):
            continue
        if dst in cov.glyphs:
            if keep_own:
                continue
            raise Refused
        if frozen:
            raise Refused
        todo.append(lambda cov=cov: _add_to_coverage(cov, dst, order))
    if (src not in subs and dst not in subs) or (keep_own and dst in subs) \
            or _alike(subs.get(src, src), subs.get(dst, dst), same):
        return todo
    if src not in subs or dst in subs or frozen:
        raise Refused

    def add():
        subs[dst] = subs[src]
        st.Coverage.glyphs = sorted(subs, key=order.__getitem__)
        st.Substitute = [subs[g] for g in st.Coverage.glyphs]
        st.GlyphCount = len(st.Substitute)
    return [*todo, add]


def edits(lookup, src, dst, *, order, same, nested, src_arrives=False, frozen=False,
          keep_own=False):
    """-> the changes (callables) that make lookup treat dst as it treats src;
    Refused when that would change what other text shapes to.

    order         font.getReverseGlyphMap()
    same(a, b)    do the glyphs a and b end up as the same text after this lookup?
    nested(i, g)  what single substitution lookup i makes of g (None: not a single one)
    src_arrives   some substitution can still produce src
    frozen        one of the baked substitutions: checked, never changed
    keep_own      an optional feature: a rule the font has for dst stands as it is,
                  only what is missing is added
    """
    kinds = {type(st).__name__ for st in subtables(lookup)}
    if kinds <= {"SingleSubst", "MultipleSubst"}:
        return _one_to_one(lookup, "mapping", src, dst, same, frozen, keep_own)
    if kinds == {"AlternateSubst"}:
        return _one_to_one(lookup, "alternates", src, dst, same, frozen, keep_own)
    if kinds == {"LigatureSubst"}:
        return _ligatures(lookup, src, dst, same, src_arrives, frozen, keep_own)
    if kinds == {"ReverseChainSingleSubst"}:
        return [t for st in subtables(lookup)
                for t in _reverse(st, src, dst, order, same, frozen, keep_own)]
    if not kinds <= {"ContextSubst", "ChainContextSubst"}:
        raise Refused

    _spell_out(lookup, {src, dst})
    rules = []
    for st in subtables(lookup):
        if st.Format == 3:
            rules.append(_format3(st, order))
        elif st.Format == 2:
            rules += _format2(st, order)
    return _contexts(rules, src, dst, same, nested, frozen, keep_own)
