"""When HarfBuzz runs a GSUB lookup, which depends on the script of the text.

The default shaper (Latin, Greek, Cyrillic, Hebrew, Thai, CJK, ...) applies every
lookup in index order; only rvrn goes first. The Arabic, Indic, USE, Khmer and
Myanmar shapers apply their shaping features (ccmp and locl among them) in stages
of their own, all BEFORE calt, whatever the lookup indices say. The tables below
were measured with HarfBuzz: a feature is listed when its lookup, placed after a
calt lookup, still runs first.

A model is (shaper, script tags): None is the default shaper, which sees every
lookup; another shaper sees the lookups its script tags register.
"""
from fontTools import unicodedata

LAST = 100  # the stage of calt, and so of whatever is baked into it
DEFAULT = (None, ())

# added before the shaper's own features, so they share its first stage
_FIRST = dict.fromkeys(("ltra", "ltrm", "rtla", "rtlm", "frac", "numr", "dnom", "rand"), 0)


def _stages(*groups):
    return {**_FIRST, **{tag: n for n, group in enumerate(groups, 1) for tag in group.split()}}


STAGES = {
    "arabic": _stages("stch", "ccmp locl", "isol", "fina", "fin2", "fin3", "medi", "med2",
                      "init", "rlig"),
    "syriac": _stages("stch", "ccmp locl", "isol", "fina", "fin2", "fin3", "medi", "med2", "init"),
    "indic": _stages("ccmp locl", "nukt", "akhn", "rphf", "rkrf", "pref", "blwf", "abvf", "half",
                     "pstf", "vatu", "cjct"),
    "use": _stages("ccmp locl nukt akhn", "rphf", "pref", "rkrf abvf blwf half pstf vatu cjct",
                   "isol init medi fina"),
    "khmer": _stages("ccmp locl pref blwf abvf pstf cfar"),
    "myanmar": _stages("ccmp locl", "rphf", "pref", "blwf", "pstf"),
}

_INDIC = set("Beng Deva Gujr Guru Knda Mlym Orya Taml Telu".split())
_USE = set("""Adlm Ahom Bali Batk Berf Bhks Brah Bugi Buhd Cakm Cham Chrs Cpmn Diak Dogr Dupl Egyp
    Elym Gara Gong Gonm Gran Gukh Hano Hmng Hmnp Java Jurc Kali Kawi Khar Khoj Kits Krai Kthi Lana
    Lepc Limb Mahj Maka Mand Mani Marc Medf Modi Mong Mtei Mult Nagm Nand Newa Nkoo Onao Ougr Phag
    Phlp Plrd Rjng Rohg Saur Shrd Sidd Sidt Sind Sinh Sogd Sogo Soyo Sund Sunu Sylo Tagb Takr Tale
    Tavt Tayo Tfng Tglg Tibt Tirh Tnsa Todr Tols Toto Tutg Vith Wcho Yezi Zanb""".split())


def _model(script, have):
    """The model for text of an ISO 15924 script in a font with the script tags `have`."""
    tags = list(unicodedata.ot_tags_from_script(script))
    if script in _INDIC:    # the version 3 tags, shaped by USE
        tags = [t[:-1] + "3" for t in tags if t.endswith("2")] + tags
    chosen = next((t for t in tags if t in have), None)
    records = (chosen,) if chosen else tuple(t for t in ("DFLT", "dflt", "latn") if t in have)[:1]
    if script == "Arab":    # the Arabic shaper also takes a font that only has DFLT
        return ("arabic", records)
    if chosen is None:
        return DEFAULT
    if script == "Syrc":
        return ("syriac", records)
    if script in _INDIC:
        return ("use" if chosen.endswith("3") else "indic", records)
    if script == "Khmr":
        return ("khmer", records)
    if script == "Mymr":
        return ("myanmar", records) if chosen == "mym2" else DEFAULT
    return ("use", records) if script in _USE else DEFAULT


def script_tags(chars, have):
    """The script tags of `have` whose language systems can shape text containing
    one of chars: all of them for a character every script shares."""
    out = set()
    for c in chars:
        scripts = unicodedata.script_extension(c)
        if scripts <= {"Zyyy", "Zinh", "Zzzz"}:
            return set(have)
        for script in scripts:
            tags = list(unicodedata.ot_tags_from_script(script))
            if script in _INDIC:
                tags += [t[:-1] + "3" for t in tags if t.endswith("2")]
            used = [t for t in tags if t in have]
            out.update(used or [t for t in ("DFLT", "dflt", "latn") if t in have][:1])
    return out


def models(chars, have, arabic):
    """The models text containing one of chars can be shaped by. have: the font's
    script tags; arabic: it encodes Arabic letters."""
    out = set()
    for c in chars:
        scripts = unicodedata.script_extension(c)
        if scripts <= {"Zyyy", "Zinh", "Zzzz"}:     # takes the script of the text around it
            out.add(DEFAULT)
            scripts = {unicodedata.ot_tag_to_script(t[:-1] + "2" if t.endswith("3") else t)
                       for t in have} - {None}
            if arabic:
                scripts.add("Arab")
        out.update(_model(s, have) for s in scripts)
    return sorted(out, key=repr)
