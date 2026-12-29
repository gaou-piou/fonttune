#!/usr/bin/env python3
"""Repair the name table of a Nerd Fonts-patched font, and optionally rename.

Two things break when font-patcher runs an Apple font through FontForge, and
both are visible from fontconfig:

1. Garbage typographic family. nameID 1/2/3/4/6 stay correct
   ("SFPro Nerd Font Propo Text", "Regular", "SFProNFP-Text") but FontForge
   writes some of its own internal strings into nameID 16 and 17:

       nameID 16, platform 3: '最攀਀ऀ攀砀挀氀愀洀愀琀椀漀渀洀愀爀欀⸀洀'  (UTF-16 of "sage.fill\\n")
       nameID 16, platform 1: 's\\x00s\\x00a\\x00g\\x00e\\x00.\\x00f\\x00i\\x00l\\x00l\\x00\\n'

   fontconfig prefers nameID 16 over nameID 1, so a patched SF Pro advertises
   that string as its family:

       fc-scan --format '%{family}' ... -> 最攀਀ऀ...,SFPro Nerd Font Propo Text

   Every Apple font has nameID 16 == nameID 1 and nameID 17 == nameID 2 (checked
   on all 78 installed faces; only SF Mono has no nameID 16), so the repair is
   exact: copy the bytes of 1 and 2 into 16 and 17, and likewise 21/22, for each
   platform/encoding/language that has a broken record.

   Only records that show corruption are touched: empty, control characters,
   U+FFFD, or no ASCII letter at all next to an ASCII nameID 1/2. A typographic
   family that merely differs from nameID 1 is real and stays, whether nameID 1
   is under it ("Raveo Nerd Font Propo" / "Raveo Nerd Font Propo Medium") or
   abbreviates it ("IBM Plex Sans Condensed" / "IBM Plex Sans Cond ExtLt",
   "GeistMono Nerd Font" / "GeistMono NF Black"); copying 1/2 over it would split
   one family into one per weight.

   This also silently broke the 80-$pkgname.conf shipped with a patched build:
   the family list is read out of the fonts, so it listed the "sage.fill" name
   and never matched a real font (bytecode hinting was never enabled).

2. An oversized name table. Apple stores the licence (nameID 13) once, as
   UTF-16: 60 084 bytes, i.e. a 62 KB name table, just inside the format's
   64 KB string-storage limit. FontForge adds a second, Mac-Roman copy of the
   same text (30 042 bytes), which pushes the storage to 92 KB - past the
   limit, so the offsets no longer fit in the format's uint16 fields and
   fontTools refuses to write the table back at all:

       ValueError: Value 91040 does not fit in format H for offset

   That would make any later step that saves the font impossible, baking
   included. The Mac copy is a duplicate of a string that is also present as
   UTF-16, so it is dropped - and only when the table really does not compile,
   so fonts that are fine are left byte-for-byte alone.

With --suffix, every font also gets that suffix appended to its family, so a
build installs next to the stock fonts instead of replacing them
("SF Pro Text" -> "SF Pro Text Alt", PostScript "SFProTextAlt-Regular"). This
package does that here rather than with make_features.py --family because one
build ships up to thirteen families, one suffix each, and because the rename
must happen even for a family that carries none of the baked features (SF Mono
has no ss06/cv07/case, but must still not collide with the stock instal).
Names that abbreviate the family get the suffix too (rename_family).

Usage: fix_names.py [--suffix SUFFIX] FONT [FONT...]
"""
import argparse
import re
import sys

from fontTools.ttLib import TTFont

# Long text records: a Mac-Roman copy of one of these is what overflows the table
LONG_IDS = (10, 13, 14)
# Records that carry the family name and have to follow a rename
FAMILY_IDS = (1, 3, 4, 6, 16, 18, 21, 25)
# pango strips these from the end of a family name and reads them as a style,
# so a suffix like " Bold" would silently turn into a Bold face instead of a
# family called "... Bold".
PANGO_STYLE_WORDS = {
    "thin", "hairline", "light", "book", "regular", "normal", "medium",
    "bold", "heavy", "black", "italic", "oblique", "condensed", "expanded",
    "roman", "semi-light", "ultra-light", "extra-light", "demi-light",
    "semi-bold", "demi-bold", "ultra-bold", "extra-bold", "ultra-heavy",
    "ultra-black", "extra-black", "small-caps", "all-small-caps",
}


def compiles(name_table, font):
    try:
        name_table.compile(font)
        return True, len(name_table.compile(font))
    except Exception as exc:                      # struct.error / ValueError
        return False, str(exc)


def _garbage(text, ref=""):
    """Control characters, or (when the record it should resemble is plain ASCII) text with
    no ASCII letter in it at all: the ASCII bytes of "sage.fill" read as UTF-16 give CJK."""
    if any(ord(ch) < 32 or ch == "\ufffd" for ch in text):
        return True
    return (ref.isascii() and bool(ref.strip()) and not text.isascii()
            and not any(ch.isascii() and ch.isalnum() for ch in text))


def repair_typographic_ids(name):
    """Repair only the records that show they are broken: a family record (16/21) that
    is empty or garbage takes nameID 1 and its style record 2; a style record (17/22)
    with garbage in it is taken from 2 on its own. Everything else is left as it is:
    a typographic family need not be spelled like nameID 1, which abbreviates it in
    many fonts ("IBM Plex Sans Cond ExtLt" under "IBM Plex Sans Condensed"), and
    overwriting it with 1/2 would split the family into one family per weight."""
    fixed = []
    by_key = {}
    for rec in name.names:
        by_key.setdefault((rec.platformID, rec.platEncID, rec.langID), {})[rec.nameID] = rec

    def text(rec):
        return rec.toUnicode(errors="replace")      # undecodable bytes show as U+FFFD

    for key, ids in by_key.items():
        for fam_id, sub_id in ((16, 17), (21, 22)):
            fam, src = ids.get(fam_id), ids.get(1)
            fam_broken = fam is not None and src is not None \
                and (not text(fam).strip() or _garbage(text(fam), text(src)))
            for want, source in ((fam_id, 1), (sub_id, 2)):
                rec, srec = ids.get(want), ids.get(source)
                if rec is None or srec is None or rec.string == srec.string:
                    continue
                if fam_broken or _garbage(text(rec), text(srec)):
                    fixed.append((want, key, text(rec)[:40]))
                    rec.string = srec.string
    return fixed


def drop_duplicate_mac_records(name):
    """Remove platform-1 copies of long records that also exist as UTF-16."""
    unicode_text = {r.nameID: r.toUnicode() for r in name.names
                    if r.platformID == 3 and r.nameID in LONG_IDS}
    keep, dropped = [], []
    for rec in name.names:
        if (rec.platformID == 1 and rec.nameID in LONG_IDS
                and rec.nameID in unicode_text
                and rec.toUnicode() == unicode_text[rec.nameID]):
            dropped.append((rec.nameID, len(rec.string)))
            continue
        keep.append(rec)
    name.names = keep
    return dropped


PS_MAX = 63          # length of a PostScript name (nameID 6)
STYLE_LINKS = {"regular", "italic", "bold", "oblique"}       # what nameID 2 may hold


def ps_chars(text):
    """text reduced to what a PostScript name may hold: printable ASCII, no spaces."""
    return "".join(c for c in text if "!" <= c <= "~" and c not in "[](){}<>/%")


def ps_fit(family, tail):
    """A PostScript name ending in tail; what is too long is cut off the family."""
    return family[:max(PS_MAX - len(tail), 0)] + tail


def rename_family(font, base, new):
    """Rename the family base to new everywhere it stands for the family: the name
    table (with the PostScript names of a variable font's instances) and the CFF
    table, which has its own copy.

    Text that spells the family out has it replaced. Fonts also abbreviate it
    ("IBM Plex Sans Cond ExtLt" under "IBM Plex Sans Condensed", PostScript
    "Adwaita-Mono" for "Adwaita Mono"), and that must not keep the old name: when new
    is base plus a suffix the suffix is appended, otherwise the name is built from new
    and the style. PostScript names are always built from new and the style."""
    if base == new:
        return
    name = font["name"]
    nobase, nonew = base.replace(" ", ""), ps_chars(new)
    suffix = new[len(base):] if new.startswith(base) else None
    old = {(r.nameID, r.platformID, r.platEncID, r.langID): r.toUnicode(errors="replace")
           for r in name.names}

    def spelled(text):
        return base in text or nobase in text

    def replace(text, postscript, extra=()):
        """Replace the family in one pass, so a replacement is never matched again
        (base 'Inter' -> 'Inter Alt' must not become 'InterAlt Alt'). When both
        spellings are the same string, PostScript-like text gets the one without
        spaces and the rest the spaced one."""
        pairs = [(base, new), (nobase, nonew)]
        table = dict(pairs if postscript else pairs[::-1])
        table.update(extra)
        pat = re.compile("|".join(re.escape(k) for k in sorted(table, key=len, reverse=True) if k))
        return pat.sub(lambda m: table[m.group()], text)

    def near(nid, key):
        """The record of the same platform and language, else the English one."""
        return old.get((nid, *key)) or name.getDebugName(nid)

    def style(key):
        return near(17, key) or near(2, key) or "Regular"

    def ps_built(style_name):
        return ps_fit(nonew, "-" + (ps_chars(style_name) or "Regular"))

    def ps_renamed(text, style_name):
        if not spelled(text):
            return ps_built(style_name)
        out = replace(text, True)
        if len(out) <= PS_MAX:
            return out
        head, dash, tail = out.partition("-")
        if suffix is not None and head.endswith(ps_chars(suffix)):
            return ps_fit(head[:-len(ps_chars(suffix))], ps_chars(suffix) + dash + tail)
        return ps_fit(head, dash + tail)

    def family_renamed(text, key):
        if spelled(text):
            return replace(text, False)
        if suffix is not None:
            return text + suffix
        # the RIBBI family is the family plus whatever nameID 2 cannot say
        extra = [w for w in style(key).split() if w.lower() not in STYLE_LINKS]
        return " ".join([new, *extra])

    def full_renamed(text, key):
        if spelled(text):
            return replace(text, False)
        legacy = old.get((1, *key))
        if legacy and text.startswith(legacy):
            return family_renamed(legacy, key) + text[len(legacy):]
        return text + suffix if suffix is not None else f"{new} {style(key)}"

    # one PostScript name for all platforms: nameID 6 must agree between them
    old_ps = name.getDebugName(6)
    new_ps = ps_renamed(old_ps, style((3, 1, 0x409))) if old_ps else None
    ps_pair = {old_ps: new_ps} if old_ps else {}
    instances = {i.postscriptNameID: name.getDebugName(i.subfamilyNameID) or "Regular"
                 for i in font["fvar"].instances} if "fvar" in font else {}
    for nid in (0xFFFF, 6):
        instances.pop(nid, None)

    for rec in name.names:
        nid, key = rec.nameID, (rec.platformID, rec.platEncID, rec.langID)
        if nid not in FAMILY_IDS and nid not in instances:
            continue
        was = old[(nid, *key)]
        if nid in instances:
            text = ps_renamed(was, instances[nid])
        elif nid == 6:
            text = ps_renamed(was, style((3, 1, 0x409)))
        elif nid == 25:
            text = replace(was, True) if spelled(was) else nonew
        elif nid == 3:
            text = replace(was, True, ps_pair)
            if text == was:
                text = f"{was};{new_ps or nonew}"
        elif nid in (4, 18):
            text = full_renamed(was, key)
        else:
            text = family_renamed(was, key)
        if text != was:
            rec.string = text.encode(rec.getEncoding(), errors="replace")

    if "CFF " not in font:          # CFF2 carries no names
        return
    cff = font["CFF "].cff

    def latin(text):                # all CFF can hold
        return text.encode("latin-1", errors="replace").decode("latin-1")

    def cff_ps(text):
        if text in ps_pair:
            return new_ps
        if spelled(text):
            return replace(text, True, ps_pair)
        return ps_built(style((3, 1, 0x409)))

    cff.fontNames = [latin(cff_ps(n)) for n in cff.fontNames]
    english = (3, 1, 0x409)
    for top in cff.topDictIndex:
        for field, renamed in (("FamilyName", family_renamed), ("FullName", full_renamed)):
            if field in top.rawDict or field in vars(top):
                setattr(top, field, latin(renamed(getattr(top, field), english)))
        for sub in getattr(top, "FDArray", []):     # CID-keyed: each FontDict is named too
            if "FontName" in sub.rawDict or "FontName" in vars(sub):
                was = sub.FontName
                sub.FontName = latin(replace(was, True, ps_pair) if spelled(was)
                                     else was + ps_chars(suffix or new))


# the name record that says which suffix the family already got
SUFFIX_MARK = "fonttune feature_suffix:"


def suffix_family(font, suffix):
    """Append suffix to the family name, everywhere it stands for the family.

    -> the family name before, or None when this suffix was appended already (a second
    build over the same files): the font carries a record of it. A name that merely ends
    like the suffix has no record and gets it."""
    if suffix.split()[-1].lower() in PANGO_STYLE_WORDS:
        sys.exit(f"fix_names.py: pango reads the last word of '{suffix}' as a "
                 f"style and drops it from the family name; pick another suffix")
    name = font["name"]
    base = name.getDebugName(16) or name.getDebugName(1)
    if not base:
        sys.exit("fix_names.py: no family name in the font")
    marks = [r for r in name.names if r.toUnicode(errors="replace").startswith(SUFFIX_MARK)]
    if base.endswith(suffix) and any(r.toUnicode() == SUFFIX_MARK + suffix for r in marks):
        return None
    rename_family(font, base, base + suffix)
    name.names = [r for r in name.names if r not in marks]
    name.addName(SUFFIX_MARK + suffix, platforms=((3, 1, 0x409),))
    return base


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("fonts", nargs="+")
    ap.add_argument("--suffix", default="",
                    help="append this to every family name (e.g. ' Alt')")
    a = ap.parse_args()

    if a.suffix and not a.suffix.strip():
        sys.exit("fix_names.py: --suffix is empty")
    for path in a.fonts:
        font = TTFont(path)
        name = font["name"]
        ok, info = compiles(name, font)
        fixed = repair_typographic_ids(name)
        dropped = []
        if not ok:
            dropped = drop_duplicate_mac_records(name)
            ok, info = compiles(name, font)
        renamed = suffix_family(font, a.suffix) if a.suffix else None
        short = path.split("/")[-1]
        if a.suffix and renamed is None:
            print(f"  {short}: already has the suffix '{a.suffix}', not appended again")
        if not (fixed or dropped or renamed):
            print(f"  {short}: name table intact, nothing to do")
            continue
        if not ok:
            sys.exit(f"fix_names.py: {short}: name table still does not compile "
                     f"({info}); refusing to write a broken font")
        font.save(path)
        bits = []
        if fixed:
            bits.append(f"repaired {len(fixed)} mangled record(s)")
        if dropped:
            bits.append(f"dropped {len(dropped)} duplicate Mac licence record(s)")
        if renamed:
            bits.append(f"'{renamed}' -> '{renamed}{a.suffix}'")
        print(f"  {short}: " + ", ".join(bits)
              + f"  [name table now {compiles(font['name'], font)[1]} bytes]")


if __name__ == "__main__":
    main()
