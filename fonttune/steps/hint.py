#!/usr/bin/env python3
"""ttfautohint one TrueType font in place, with a named preset.

Usage:  hint.py PRESET FONT.ttf [--mode nqs] [--min N] [--max N] [--limit N]
                [--xheight N] [--xsnap STR]

Only the THIRD letter of the stem-width mode matters on Linux: FreeType's v40
interpreter reports itself to the bytecode as DirectWrite ClearType.
FreeType runs the bytecode only at hintmedium/hintfull; under hintslight it
uses its own autohinter and ignores these hints (see `fonttune hintconf`).
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile

#            mode  min max xheight
PRESETS = {
    "balanced": ("qsq", 8, 50, 14),   # upstream defaults
    "sharp":    ("sss", 6, 50, 14),   # max contrast, low DPI
    "natural":  ("nnn", 8, 50, 0),    # least distortion
    "light":    ("nnn", 12, 50, 0),   # HiDPI: < 12 px left alone
}
NO_STANDARD_CHAR = "No glyph for a standard character"
# Sizes where the x-height is not rounded to whole pixels (ttfautohint -X). Measured on 104 UI
# fonts, full hinting, FreeType 2.15 (merged i/j dots, diaereses and punctuation at 10/11/12/13 px;
# balanced preset):
#   10-13   176 252 203 196   x-height off 3-5%
#   none    223 208 219 173   x-height off 5-12%
#   10, 12  176 208 203 173   x-height off 3-5% at 10 and 12, 5-6% at 11 and 13
# Summed over 10-13 px, "10, 12" merges 5-12% fewer than "10-13" on these, on another 97 (other
# weights, italics) and with sharp and natural. No fixed choice suits every font (with sharp, 12 px
# alone merges fewer without its exception): --xsnap sets another.
XSNAP_DEFAULT = "10, 12"


def parser():
    ap = argparse.ArgumentParser()
    ap.add_argument("preset", choices=sorted(PRESETS))
    ap.add_argument("font")
    ap.add_argument("--mode")
    ap.add_argument("--min", type=int)
    ap.add_argument("--max", type=int)
    ap.add_argument("--limit", type=int, help="default: same as --max")
    ap.add_argument("--xheight", type=int)
    ap.add_argument("--xsnap", help="x-height snapping exceptions, '' for none")
    return ap


def command(a, exe):
    """The ttfautohint command (without the files) for parsed arguments; ValueError if the
    preset and the overrides do not go together."""
    mode, lo, hi, xh = PRESETS[a.preset]
    mode = a.mode or mode
    lo = lo if a.min is None else a.min
    hi = hi if a.max is None else a.max
    xh = xh if a.xheight is None else a.xheight
    lim = hi if a.limit is None else a.limit
    xsnap = XSNAP_DEFAULT if a.xsnap is None else a.xsnap
    if not re.fullmatch(r"[nqs]{3}", mode):
        raise ValueError(f"mode {mode!r} must be 3 letters from n q s")
    if lo > hi:
        raise ValueError(f"range min {lo} > max {hi}")
    # PUA glyphs (SF Symbols / Nerd icons): scale them, do not hint as Latin.
    return [exe, f"--hinting-range-min={lo}", f"--hinting-range-max={hi}",
            f"--hinting-limit={lim}", f"--increase-x-height={xh}",
            f"--x-height-snapping-exceptions={xsnap}", f"--stem-width-mode={mode}",
            "--fallback-script=none", "--fallback-scaling", "--ignore-restrictions",
            "--no-info"]


def problem(argv):
    """Why ttfautohint would refuse these arguments of this script, or None. It checks its
    options before it reads a font, so it is asked with an empty input."""
    a = parser().parse_args(argv)
    exe = shutil.which("ttfautohint")
    try:
        cmd = command(a, exe or "ttfautohint")
    except ValueError as e:
        return str(e)
    if not exe:
        return None                         # the step itself says it is missing

    def said(c):
        return subprocess.run(c, input=b"", capture_output=True).stderr.decode(errors="replace")
    answer = said(cmd)
    # accepted options: the same complaint about the empty font as without any
    return None if answer == said([exe]) else " ".join(answer.split())


def main():
    a = parser().parse_args()

    exe = shutil.which("ttfautohint")
    if not exe:
        sys.exit("hint: ttfautohint not found (pacman -S ttfautohint)")
    try:
        cmd = command(a, exe)
    except ValueError as e:
        sys.exit(f"hint: {e}")
    # cvar deltas point into the cvt that ttfautohint rewrites: drop them
    from fontTools.ttLib import TTFont
    f = TTFont(a.font)
    if "cvar" in f:
        del f["cvar"]
        f.save(a.font)
    f.close()
    fd, tmp = tempfile.mkstemp(suffix=".ttf", dir=os.path.dirname(os.path.abspath(a.font)))
    os.close(fd)
    try:
        r = subprocess.run([*cmd, a.font, tmp], stderr=subprocess.PIPE, text=True, errors="replace")
        if r.returncode and NO_STANDARD_CHAR in r.stderr:
            # symbol and icon fonts, scripts ttfautohint does not know: nothing to read the
            # stem widths from. --symbol takes default widths instead.
            print(f"hint: {os.path.basename(a.font)}: no standard character for ttfautohint (symbols, "
                  "or a script it does not cover): hinted with --symbol (default stem widths)",
                  file=sys.stderr)
            r = subprocess.run([*cmd, "--symbol", a.font, tmp], stderr=subprocess.PIPE, text=True,
                               errors="replace")
        if r.returncode:
            sys.exit(f"hint: {os.path.basename(a.font)}: ttfautohint failed: {r.stderr.strip()}")
        sys.stderr.write(r.stderr)
        os.replace(tmp, a.font)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


if __name__ == "__main__":
    main()
