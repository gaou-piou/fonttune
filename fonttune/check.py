"""Check built fonts for the problems fonttune has measured on this desktop.

Every check is tied to a measurement (README, `fonttune xheight`/`darken`):
  overlap   glyphs flagged OVERLAP_SIMPLE/COMPOUND: FreeType renders them with
            4x4 oversampling (Adwaita Sans, same outlines, flag only: 30-42% of
            the pixels change at 13-20 px, +0.5% ink)
  vf-hints  a variable font with hinting functions (fpgm): the hints fit the default instance
            and distort the others under hintmedium/full (Inter wght 100: +64% ink)
  gasp      a ttfautohint font whose gasp lacks symmetric smoothing in some
            range: under hintmedium/full FreeType 2.15 runs its bytecode
            differently (Noto Sans: 0x3 everywhere moves pixels up to 20 px,
            0x3 from 21 ppem only or 0x7 at every size tested up to 48 px;
            not when the 2nd and 3rd stem-mode letters match, e.g. nnn/sss,
            read back from the bytecode; other hinters were not measured)
  names     the typographic family (nameID 16, else 1) is empty

--fontbakery also runs `fontbakery check-universal` when it is installed
(pip install fontbakery). Font collections (.ttc) are checked font by font.
Exit status: 0 clean, 1 warnings, 2 usage errors or unreadable files.
"""
import argparse
import os
import shutil
import subprocess
import sys

from fontTools.ttLib import TTFont

from .outlines import faces

OVERLAP_SIMPLE = 0x40       # glyf flag on the first point
OVERLAP_COMPOUND = 0x0400   # component flag
SYMMETRIC_SMOOTHING = 0x0008


def overlap_glyphs(font):
    """Glyphs FreeType oversamples: flagged ones, and composites of flagged parts
    (the flag travels with the component's points into the composite)."""
    if "glyf" not in font:
        return []
    glyf = font["glyf"]
    order = font.getGlyphOrder()
    flagged = set()
    for name in order:
        g = glyf[name]
        if g.isComposite():
            if any(c.flags & OVERLAP_COMPOUND for c in g.components):
                flagged.add(name)
        elif g.numberOfContours > 0 and g.flags[0] & OVERLAP_SIMPLE:
            flagged.add(name)
    grew = True
    while grew:
        grew = False
        for name in order:
            g = glyf[name]
            if name not in flagged and g.isComposite() and \
                    any(c.glyphName in flagged for c in g.components):
                flagged.add(name)
                grew = True
    return [n for n in order if n in flagged]


def gasp_small_ranges(gasp):
    """-> ["0-8 ppem", "17+ ppem", ...]: ranges whose behaviour lacks symmetric smoothing."""
    out, low = [], 0
    for ppem, v in sorted(gasp.gaspRange.items()):
        if not v & SYMMETRIC_SMOOTHING:
            out.append(f"{low}+ ppem" if ppem == 0xFFFF else f"{low}-{ppem} ppem")
        low = ppem + 1
    return out


def family(name):
    for i in (16, 1):
        v = name.getDebugName(i)
        if v and v.strip():
            return v
    return None


# how the function program ttfautohint writes begins (1.8, every option set); --no-info, which the
# hint step passes, leaves no other trace of it
TTFAUTOHINT_FPGM = bytes.fromhex("b0002c20b000555845592020")
STEM_MODES = {-100: "n", 0: "q", 100: "s"}


def ttfautohinted(font):
    if "fpgm" not in font:
        return False
    if font["fpgm"].program.getBytecode()[:len(TTFAUTOHINT_FPGM)] == TTFAUTOHINT_FPGM:
        return True
    return "name" in font and "ttfautohint" in (font["name"].getDebugName(5) or "")


def stem_modes(font):
    """ttfautohint's --stem-width-mode, read back from the control value program, or None.

    It stores -100, 0 or 100 (n, q, s) into one control value: for grayscale, then GDI ClearType,
    then DirectWrite ClearType (that one in two branches)."""
    if "prep" not in font:
        return None
    asm = [line.split("/*")[0].strip() for line in font["prep"].program.getAssembly()]
    stored = {}
    for i, op in enumerate(asm):
        if not (op.startswith(("PUSHB", "PUSHW", "NPUSH"))):
            continue
        args = []
        for line in asm[i + 1:]:
            if not line.lstrip("-").isdigit():
                break
            args.append(int(line))
        end = i + 1 + len(args)
        if len(args) == 2 and end < len(asm) and asm[end].startswith("WCVTP") and args[1] in STEM_MODES:
            stored.setdefault(args[0], []).append(STEM_MODES[args[1]])
    found = ["".join(v[:3]) for v in stored.values() if len(v) == 4 and v[2] == v[3]]
    return found[0] if len(found) == 1 else None


def check(path, number=0):
    """-> list of (check, message) warnings for one font (number: index in a .ttc)."""
    with TTFont(path, fontNumber=number) as f:
        return check_font(f)


def check_font(f):
    warn = []
    flagged = overlap_glyphs(f)
    if flagged:
        fix = ("merge the overlaps in the source" if "fvar" in f else
               "run the overlaps step (--overlaps) or cut statics with overlaps removed "
               "(fontTools instancer OverlapMode.REMOVE, fonttune statics)")
        warn.append(("overlap", f"{len(flagged)} glyphs flagged as overlapping ({', '.join(flagged[:3])}"
                                f"{', ...' if len(flagged) > 3 else ''}): FreeType oversamples them; {fix}"))
    if "fvar" in f and "fpgm" in f:
        warn.append(("vf-hints", "variable font with bytecode: the other instances distort under "
                                 "hintmedium/full; fonttune does not hint VFs (strip: ttfautohint --dehint)"))
    if "gasp" in f and ttfautohinted(f):
        bad = gasp_small_ranges(f["gasp"])
        modes = stem_modes(f)
        if bad and not (modes and modes[1] == modes[2]):
            warn.append(("gasp", f"gasp leaves symmetric smoothing off ({', '.join(bad)}): under "
                                 "hintmedium/full FreeType 2.15 runs ttfautohint's bytecode "
                                 f"differently with the stem mode {modes or '(unknown)'} "
                                 "(fonttune gasp=smooth)"))
    if "name" not in f or not family(f["name"]):
        warn.append(("names", "no family name (nameID 16 or 1)"))
    return warn


def main(argv=None):
    ap = argparse.ArgumentParser(prog="fonttune check", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("fonts", nargs="+")
    ap.add_argument("--fontbakery", action="store_true", help="also run fontbakery check-universal")
    a = ap.parse_args(argv)
    missing = [p for p in a.fonts if not os.path.isfile(p)]
    if missing:
        ap.error(f"not a font file: {', '.join(missing)}")
    fb = shutil.which("fontbakery") if a.fontbakery else None
    if a.fontbakery and not fb:
        ap.error("--fontbakery: fontbakery is not installed (pip install fontbakery)")
    status = 0
    for p in a.fonts:
        try:
            items = faces(p)
        except Exception as e:  # noqa: BLE001 - fontTools raises many types on broken fonts
            items, status = [], 2
            print(f"{os.path.basename(p)}: cannot read ({type(e).__name__}: {e})")
        for label, n in items:
            try:
                warn = check(p, n)
            except Exception as e:  # noqa: BLE001
                print(f"{label}: cannot read ({type(e).__name__}: {e})")
                status = 2
                continue
            print(f"{label}: {'ok' if not warn else f'{len(warn)} warning(s)'}")
            for c, msg in warn:
                print(f"  [{c}] {msg}")
            status = max(status, int(bool(warn)))
    if fb:
        sys.stdout.flush()
        r = subprocess.run([fb, "check-universal", *a.fonts], stdin=subprocess.DEVNULL)
        if r.returncode:
            status = max(status, 1)
    return status


if __name__ == "__main__":
    sys.exit(main())
