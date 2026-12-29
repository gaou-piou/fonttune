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

   Only broken records are touched. A font whose nameID 16 is a clean root of its
   nameID 1 (Raveo, Inter: "Raveo Nerd Font Propo" over "Raveo Nerd Font Propo
   Medium" / "Italic", with 17 = "Medium Italic") has a real typographic family
   and keeps it; copying 1/2 over it would split a family of 84 styles into 84.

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

Usage: fix_names.py [--suffix SUFFIX] FONT [FONT...]
"""
import argparse
import re
import sys

from fontTools.ttLib import TTFont

# Long text records: a Mac-Roman copy of one of these is what overflows the table
LONG_IDS = (10, 13, 14)
# Records that carry the family name and have to follow a rename
FAMILY_IDS = (1, 3, 4, 6, 16, 21, 25)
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


def _intact_family(rec, src):
    """A typographic family record that FontForge did not mangle: the same text as the
    RIBBI family (Apple), or a clean root of it ("Raveo Nerd Font Propo" under "Raveo
    Nerd Font Propo Medium": most families keep their weight and width names in nameID 1
    and 17). The "sage.fill" garbage is neither."""
    want, have = rec.toUnicode().casefold(), src.toUnicode().casefold()
    if _garbage(want, have) or not want.strip() or not have.strip():
        return False
    return want == have or have.startswith(want)


def repair_typographic_ids(name):
    """Repair only the records that are broken: a family record (16/21) that is not a
    clean root of nameID 1 takes 1 and its style record 2; a style record (17/22) with
    garbage in it is taken from 2 on its own. A real typographic family (nameID 16 a
    clean root of 1) is left as it is: overwriting it with 1/2 would collapse a family
    of many styles into one RIBBI family per style."""
    fixed = []
    by_key = {}
    for rec in name.names:
        by_key.setdefault((rec.platformID, rec.platEncID, rec.langID), {})[rec.nameID] = rec
    win = by_key.get((3, 1, 0x409), {})
    for key, ids in by_key.items():
        for fam_id, sub_id in ((16, 17), (21, 22)):
            fam, src = ids.get(fam_id), ids.get(1)
            fam_broken = fam is not None and src is not None and not _intact_family(fam, src)
            wf, ws = win.get(fam_id), win.get(1)
            if fam_broken and key != (3, 1, 0x409) and wf is not None and ws is not None \
                    and _intact_family(wf, ws) and not _garbage(fam.toUnicode(), src.toUnicode()):
                # the Windows records are sound and this platform's differ only in spelling
                # (Nerd Fonts writes "GeistMono NF" in one and "GeistMono Nerd Font" in the
                # other): not FontForge's garbage, so leave it
                fam_broken = False
            for want, source in ((fam_id, 1), (sub_id, 2)):
                rec, srec = ids.get(want), ids.get(source)
                if rec is None or srec is None or rec.string == srec.string:
                    continue
                if fam_broken or _garbage(rec.toUnicode(), srec.toUnicode()):
                    fixed.append((want, key, rec.toUnicode()[:40]))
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


PS_IDS = (3, 6, 25)  # unique ID, PostScript name, variations PostScript prefix: no spaces


def replace_family(text, spaced, nospace, postscript):
    """Replace the family in one string in a single pass, so a replacement is
    never matched again (base 'Inter' -> 'Inter Alt' must not become 'InterAlt Alt').
    When both spellings are the same string, PostScript-like names get the one
    without spaces and the others the spaced one."""
    pairs = [spaced, nospace] if postscript else [nospace, spaced]
    table = dict(pairs)
    pat = re.compile("|".join(re.escape(k) for k in sorted(table, key=len, reverse=True)))
    return pat.sub(lambda m: table[m.group()], text)


def rename_family(font, base, new):
    """Rename the family base to new everywhere it stands for the family: the name
    table (with the PostScript names of a variable font's instances) and the CFF
    table, which has its own copy."""
    spaced = (base, new)
    nospace = (base.replace(" ", ""), new.replace(" ", ""))
    instances = {i.postscriptNameID for i in font["fvar"].instances} - {0xFFFF} \
        if "fvar" in font else set()
    for rec in font["name"].names:
        if rec.nameID not in FAMILY_IDS and rec.nameID not in instances:
            continue
        old = rec.toUnicode()
        text = replace_family(old, spaced, nospace, rec.nameID in PS_IDS or rec.nameID in instances)
        if text != old:
            rec.string = text.encode(rec.getEncoding(), errors="replace")

    if "CFF " not in font:          # CFF2 carries no names
        return
    cff = font["CFF "].cff

    def renamed(text, postscript):
        out = replace_family(text, spaced, nospace, postscript)
        return out.encode("latin-1", errors="replace").decode("latin-1")    # all CFF can hold
    cff.fontNames = [renamed(n, True) for n in cff.fontNames]
    for top in cff.topDictIndex:
        for key, postscript in (("FamilyName", False), ("FullName", False)):
            if key in top.rawDict or key in vars(top):
                setattr(top, key, renamed(getattr(top, key), postscript))
        for sub in getattr(top, "FDArray", []):     # CID-keyed: each FontDict is named too
            if "FontName" in sub.rawDict or "FontName" in vars(sub):
                sub.FontName = renamed(sub.FontName, True)


def suffix_family(font, suffix):
    """Append suffix to the family name, everywhere it stands for the family."""
    if suffix.split()[-1].lower() in PANGO_STYLE_WORDS:
        sys.exit(f"fix_names.py: pango reads the last word of '{suffix}' as a "
                 f"style and drops it from the family name; pick another suffix")
    name = font["name"]
    base = name.getDebugName(16) or name.getDebugName(1)
    if not base:
        sys.exit("fix_names.py: no family name in the font")
    rename_family(font, base, base + suffix)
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
