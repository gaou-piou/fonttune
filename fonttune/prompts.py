"""Interactive questions. Every prompt is tagged with the config key it sets,
so the menu text can be tied back to flags, profiles and config.toml."""
import sys
import textwrap

from .system import auto_ppem, auto_pt, font_pt, hintstyle


def _read(prompt):
    try:
        return input(prompt).strip()
    except EOFError:
        sys.exit("\nfonttune: no input (stdin closed); pass flags or --profile instead")


WIDTH = 78


def _header(key, title, suffix=""):
    """Print '[key] first line', then each further paragraph of title (separated
    by a blank line) wrapped and indented: the explanation under the question."""
    head, *paras = title.split("\n\n")
    print(f"\n[{key}] {head}{suffix}")
    for p in paras:
        print(textwrap.fill(p, WIDTH, initial_indent="    ", subsequent_indent="    "))


def choice(key, title, options, default):
    """options: list of (value, description). Returns the chosen value."""
    _header(key, title)
    for i, (v, d) in enumerate(options, 1):
        mark = " (default)" if v == default else ""
        print(textwrap.fill(f"{i}) {v or '-'}: {d}{mark}", WIDTH,
                            initial_indent="  ", subsequent_indent="       "))
    while True:
        a = _read("> ")
        if not a:
            return default
        if a.isdigit() and 1 <= int(a) <= len(options):
            return options[int(a) - 1][0]
        if a in [v for v, _ in options]:
            return a
        print("  pick a number or a name from the list")


def yesno(key, title, default):
    _header(key, title, f" [{'Y/n' if default else 'y/N'}]")
    while True:
        a = _read("> ").lower()
        if not a:
            return default
        if a in ("y", "yes"):
            return True
        if a in ("n", "no"):
            return False


def number(key, title):
    while True:
        a = _read(f"[{key}] {title}: ")
        try:
            if float(a) > 0:
                return a
        except ValueError:
            pass
        print("  type a positive number")


def _units(u, upm):
    return f"{round(u):+d} units/glyph ({u / upm * 100:+.2f}% of the em)"


def _usage_text(usage):
    """The 'usage' trak option, with what it would bake for each family now."""
    text = ("remove it and add, per family, the spacing it asks for at the size GNOME "
            "uses that family: the interface, document or monospace font (x text "
            "scaling); a family that is none of them gets the interface size. Right for "
            "e.g. a document font set larger than the interface. Follows the desktop "
            "setting at build time; change those sizes later and rebuild")
    if usage:
        now = "; ".join(f"{fam} at {pt:g} pt ({why}): {_units(u, upm)}"
                        for fam, pt, why, u, upm, _ in usage[:4] if u is not None)
        text += f". Now: {now}" + (f" and {len(usage) - 4} more families" if len(usage) > 4 else "")
    return text


def _table_text(usage):
    """One family's table, so the sizes in the options mean something."""
    for fam, _, _, _, upm, samples in usage:
        vals = [f"{x:g} pt {round(u):+d}" for x, u in samples if u is not None]
        if vals:
            return (f"\n\n{fam}'s table asks for {', '.join(vals)} units/glyph ({upm} units "
                    f"per em): one value baked in is right at its size and drifts away from "
                    f"Apple's spacing above and below it.")
    return ""


def _nohint_option(measured):
    """The short 'nohint' entry of the hint question."""
    text = ("no hinting at all: the package ships an opt-in fontconfig rule (hintnone for "
            "these families only), the outlines are drawn as designed, as on macOS")
    if measured:
        name, ppem, dx, dr = measured
        text += (f". Hintslight changes {name} at {ppem:.4g} ppem now by x-height "
                 f"{dx * 100:+.1f}%, lowercase/capitals {dr * 100:+.1f}%; this keeps 0%")
    return text


def _nohint_text(measured):
    """The nohint question, with the Regular's x-height change measured now."""
    now = ""
    if measured:
        name, ppem, dx, dr = measured
        now = (f" Measured on {name} at the size GNOME uses it ({ppem:.4g} ppem now): x-height "
               f"{dx * 100:+.1f}%, lowercase against capitals {dr * 100:+.1f}% under "
               f"hintslight; 0% unhinted.")
    return (
        "Draw these families without hinting (hintnone), the way macOS draws them?"
        "\n\nUnder hintslight (GNOME's default, GTK4's built-in choice) FreeType's autofitter "
        "moves every outline up or down to whole pixels: the x-height is rounded, so the "
        "lowercase grows or shrinks against the capitals by a different amount at each "
        "size, and stems come out darker." + now +
        " Unhinted, the outlines are drawn exactly as designed and only anti-aliased: on SF "
        "Pro at 12-18 px the mean difference from the design fell from 0.133 to 0.040 "
        "(gray levels) and the extra ink from 3.8% to 0%; Inter and Iosevka measured "
        "alike. The cost is slightly softer horizontal edges (edge contrast 0.582 -> "
        "0.574 on SF Pro), most visible on low-DPI screens."
        "\n\nThe fonts are not changed. The package ships "
        "conf.avail/81-<package>-nohint.conf (`fonttune hintconf --style none`), which sets "
        "hintnone for these families only, off until you link it into /etc/fonts/conf.d/. "
        "It wins over GTK4's built-in hintslight; Chromium and Firefox read it too. Stem "
        "darkening (darken) no longer reaches TrueType families (CFF ones are still "
        "darkened), and hint (ttfautohint) is pointless with it.")


def ask_config(cfg, facts, skip=()):
    """facts: what the input fonts allow ({'trak', 'gridable', 'hintable', 'variable'}: bool).
    skip: keys already decided by flags or environment; they are not asked."""
    cfg = dict(cfg)
    ask = lambda k: k not in skip  # noqa: E731
    skipped = lambda k, why: print(f"\n[{k}] skipped: {why}")  # noqa: E731
    cff = facts.get("cff", True)               # fonts that otf2ttf would convert
    some_truetype = facts.get("truetype", not cff)
    convert_text = ""
    if not cff and ask("otf2ttf"):
        skipped("otf2ttf", "variable CFF2 outlines cannot be converted to TrueType"
                if facts.get("cff2vf") else "the fonts are already TrueType")
    elif ask("otf2ttf"):
        cfg["otf2ttf"] = yesno("otf2ttf", (
            "Convert the CFF (PostScript) outlines to TrueType?"
            "\n\nThe cubic curves are re-drawn as quadratic ones (at most 1 font unit off, "
            "invisible). What changes is how Linux renders them: under hintslight FreeType "
            "sends CFF fonts through Adobe's CFF hinter and TrueType fonts through its light "
            "autohinter, the one most of the desktop's fonts already use, so converted fonts "
            "match the rest of the UI in weight and sharpness."
            "\n\nThe hint and pixel_grid steps need TrueType: choosing a hint preset turns "
            "the conversion on, choosing a pixel grid asks for it again. Cost: slightly bigger "
            "files."), cfg["otf2ttf"])
    if not facts.get("overlaps", 0) and ask("overlaps"):
        skipped("overlaps", "no static TrueType font has glyphs flagged as overlapping")
        cfg["overlaps"] = False
    elif ask("overlaps"):
        cfg["overlaps"] = yesno("overlaps", (
            f"Merge the overlapping contours of {facts.get('overlaps')} font(s) and clear the flag?"
            "\n\nGlyphs flagged OVERLAP_SIMPLE/COMPOUND are drawn by FreeType with 4x4 "
            "oversampling, which changes 30-42% of the pixels at 13-20 px (Adwaita Sans, same "
            "outlines, flag only). Fonts cut with fontTools' instancer or exported from some "
            "editors flag every glyph. This merges the contours of the flagged glyphs with "
            "skia-pathops and clears the flag; the shapes do not change (about 0.4% ink)."
            "\n\nVariable fonts are left alone (their gvar deltas need the unmerged contours), "
            "and so are fonts with bytecode unless the hint step re-hints them."), cfg["overlaps"])
    if not facts.get("weights", True) and ask("weights"):
        skipped("weights", "variable fonts take their weight from the wght axis"
                if facts.get("variable") else "every usWeightClass already matches its style name")
        cfg["weights"] = False
    elif ask("weights"):
        cfg["weights"] = yesno("weights", (
            "Fix the weight numbers (OS/2 usWeightClass)?"
            "\n\nSome styles carry the wrong number: Apple's New York ships Bold and "
            "Semibold both as 600 and Heavy and Black both as 800, so fontconfig cannot tell "
            "them apart and a plain 'bold' request (700) gets Black. This rewrites only the "
            "number to the standard scale (Bold 700, Black 900); outlines and names are "
            "untouched. Safe: say yes unless you want the shipped numbers."), cfg["weights"])
    if not facts["trak"] and ask("trak"):
        skipped("trak", "no Apple trak table in these fonts")
    if facts["trak"] and ask("trak"):
        opts = [("", "leave the table. GTK and Chromium apply Apple's size-dependent "
                     "spacing (looser small text, as on macOS), but Firefox applies it about "
                     "5x too strongly: body text there gets ~20% wider and looks spaced out"),
                ("strip", "remove it. Every program shows the plain design widths and agrees "
                          "within 1%, but text is ~10% tighter than GTK showed it; small text "
                          "can look cramped"),
                ("stat", "keep it and add a STAT table, so HarfBuzz (GTK, Chromium) applies "
                         "it per size like macOS (+4% at 9 pt, -4% at 17 pt); Firefox still "
                         "over-applies it"),
                ("auto", f"remove it and add the spacing it asks for at the GNOME interface "
                         f"font size ({auto_pt():g} pt now) to every glyph. Same in every "
                         f"program and right at the size you read most; headings come out a "
                         f"little looser than Apple would set them. Follows the desktop "
                         f"setting at build time"),
                ("usage", _usage_text(facts.get("trak_usage", []))),
                ("custom", "like auto, but you type the point size")]
        cur = cfg["trak"] or ""
        if cur not in [v for v, _ in opts]:
            opts.insert(3, (cur, f"like auto, but at {cur} pt (the current setting)"))
        cfg["trak"] = choice("trak", (
            "Apple tracking (trak) table: what to do with Apple's letter-spacing?"
            "\n\nApple fonts carry a table of extra letter-spacing per point size (looser "
            "when small, tighter when large). macOS applies it; on Linux every program "
            "treats it differently, so the same text has a different width in GTK, Chromium "
            "and Firefox. A tool that rewrites the font afterwards (FontForge, so Nerd Fonts "
            "patching) drops the table: only a baked choice (strip, auto, usage, a size) "
            "survives that." + _table_text(facts.get("trak_usage", []))), opts, cur)
        if cfg["trak"] == "custom":
            cfg["trak"] = number("trak", "point size")
    if facts.get("variable") and ask("pixel_grid"):
        print("\n[pixel_grid] skipped: needs static fonts and the input is variable "
              "(choose the static variant to get the pixel grid)")
        cfg["pixel_grid"] = ""  # a profile default would only hide even_spacing
    # hint, once decided, converts CFF fonts too
    converts = cfg["otf2ttf"] or (bool(cfg["hint"]) and not ask("hint"))
    if cfg["even_spacing"] and "even_spacing" in skip and ask("pixel_grid"):
        print("\n[pixel_grid] skipped: even_spacing is set and the two exclude each other")
    elif facts["gridable"] and ask("pixel_grid") and cff and not (some_truetype or converts) \
            and not ask("otf2ttf"):
        skipped("pixel_grid", "needs TrueType fonts, and otf2ttf is off")
        cfg["pixel_grid"] = ""
    elif facts["gridable"] and ask("pixel_grid"):
        cur = str(cfg["pixel_grid"] or "off")
        g = choice("pixel_grid", (
            "Put letter widths and kerning on whole pixels at one size?"
            "\n\nNormally each letter starts at a fraction of a pixel, so the same stem "
            "renders as one dark column in one letter and two grey ones in the next, and a "
            "word looks unevenly weighted. This rounds every advance width and kerning value "
            "to whole pixels at the chosen size (ppem = pixels per em), so identical letters "
            "render identically. Exact at that size and its multiples (200% display scaling "
            "keeps it), unchanged-looking elsewhere."
            "\n\nCost: each gap moves up to half a pixel from the design, and kerns smaller "
            "than half a pixel disappear. Choosing a size skips even_spacing (the two "
            "exclude each other)."), [
            ("off", "no, keep the design's fractional spacing"),
            ("auto", f"the size GNOME renders interface text at, taken from the font setting "
                     f"and text scaling at build time ({auto_ppem():g} ppem now)"),
            ("16", "16 ppem (12 pt at 96 dpi)"), ("14", "14 ppem (10.5 pt)"),
            ("13", "13 ppem (10 pt)"),
            ("custom", "type a size in ppem")], cur)
        cfg["pixel_grid"] = {"off": ""}.get(g, g)
        if g == "custom":
            cfg["pixel_grid"] = number("pixel_grid", "ppem")
        if cfg["pixel_grid"] and cff and not converts and ask("otf2ttf"):
            cfg["otf2ttf"] = yesno("otf2ttf", (
                "The pixel grid needs TrueType outlines: convert the CFF fonts (otf2ttf)?"
                "\n\nWith no, the CFF fonts get no pixel grid."), True)
            if not cfg["otf2ttf"] and not some_truetype:
                skipped("pixel_grid", "needs TrueType fonts, and otf2ttf is off")
                cfg["pixel_grid"] = ""

    def no_grid():
        """Drop a grid no font can take, before it decides anything else."""
        if cfg["pixel_grid"] and cff and not (some_truetype or cfg["otf2ttf"] or cfg["hint"]):
            skipped("pixel_grid", "needs TrueType fonts, and otf2ttf is off")
            cfg["pixel_grid"] = ""

    if not ask("hint"):
        no_grid()
    if facts.get("mono") and ask("even_spacing"):
        skipped("even_spacing", "monospace fonts: kerning between pairs would break the columns")
        cfg["even_spacing"] = ""
    elif cfg["pixel_grid"] and ask("even_spacing"):
        print("\n[even_spacing] skipped: the pixel grid is on and would round its small kerns "
              "to zero (answer 'no' to pixel_grid to get even spacing)")
        cfg["even_spacing"] = ""
    elif ask("even_spacing"):
        cfg["even_spacing"] = choice("even_spacing", (
            "Even out the spacing between letter pairs?"
            "\n\nMeasures the white area between every pair of lowercase (and of capital) "
            "letters and adds kerning that moves each pair towards the typical gap, so words "
            "read with an even rhythm (e.g. 'rn', 'ry', Greek pairs that Latin-first fonts "
            "never kerned). The strength is calibrated on the pairs the designer kerned by "
            "hand; pairs the font already kerns are left alone, accented letters follow their "
            "base letter, and no correction exceeds about 1 pixel at body size."
            "\n\nMost useful on fonts with sparse kerning; on a well-kerned font the change "
            "is small."), [
            ("", "no, keep the font's own spacing"), ("all", "Latin, Greek and Cyrillic"),
            ("latin", "Latin only"), ("greek", "Greek only")], cfg["even_spacing"] or "")
    offer = ask("nohint")          # hintnone is an answer to "how to hint", so it is offered there
    hint_asked = False
    if cfg["nohint"] and not offer and ask("hint"):
        skipped("hint", "nohint is set: these families are drawn unhinted, the bytecode would "
                "never run")
        cfg["hint"] = ""
    elif facts.get("variable") and not facts.get("hintable", True) and ask("hint"):
        skipped("hint", "ttfautohint hints a variable font only at its default instance and "
                "distorts the other weights once bytecode is on (choose the static variant)")
        cfg["hint"] = ""
    elif facts.get("hintable", facts["gridable"]) and ask("hint"):
        hint_asked = True
        hs = hintstyle()
        weak = hs in ("slight", "none")
        if weak:
            print(f"  note: the desktop uses hint style '{hs}': FreeType then ignores the "
                  "ttfautohint bytecode and the hints make no difference.")
        cur = "nohint" if offer and cfg["nohint"] else cfg["hint"] or ("" if weak else "balanced")
        opts = [
            ("", "no hints in the fonts; the desktop's hint style applies (with hintslight: "
                 "FreeType's autohinter)" + (" (recommended with this hint style)" if weak else "")),
            ("balanced", "strokes rounded to whole pixels where that keeps their ratio, "
                         "hinted from 8 to 50 px, x-height rounded up below 14 px for "
                         "legibility (ttfautohint's defaults)"),
            ("sharp", "every stroke forced to a whole pixel, from 6 px: most contrast, most "
                      "distortion; for low-DPI screens"),
            ("natural", "strokes keep their design thickness and the x-height is not bumped: "
                        "only the heights are aligned. Least distortion, softer"),
            ("light", "like natural but only from 12 px up; smaller text is left unhinted. "
                      "For HiDPI screens")]
        if offer:
            opts.append(("nohint", _nohint_option(facts.get("slight_xheight"))))
        h = choice("hint", (
            "How should these families be hinted?"
            "\n\nHints snap heights (baseline, x-height, cap height) and horizontal strokes "
            "to whole pixels: sharper, darker text at small sizes, at the price of slightly "
            "changed proportions. ttfautohint's hints (balanced ... light) run only at "
            "hintmedium/hintfull; at hintslight (the GNOME default) FreeType uses its own "
            "autohinter and they do nothing. `fonttune hintconf` writes a fontconfig file that "
            "switches just these families to hintmedium (the Chromium browsers and Electron "
            "apps it lists by program name excluded)."
            "\n\nOnly the y direction is hinted on Linux, so the presets differ in how hard "
            "horizontal strokes are snapped and from which size."
            + ("\n\nnohint goes the other way: no hinting at all for these families, the "
               "outlines exactly as designed (as macOS draws them). Details below if you pick it."
               if offer else "")), opts, cur)
        if h == "nohint":
            print(textwrap.fill(_nohint_text(facts.get("slight_xheight")).split("\n\n", 1)[1]
                                .replace("\n\n", " "), WIDTH, initial_indent="    ",
                                subsequent_indent="    "))
        cfg["hint"] = "" if h == "nohint" else h
        if offer:
            cfg["nohint"] = h == "nohint"
    if offer and not hint_asked and cfg["hint"]:
        skipped("nohint", f"hint is '{cfg['hint']}': its bytecode needs hinting on")
        cfg["nohint"] = False
    elif offer and not hint_asked:   # variable or unhintable fonts: hintnone is still possible
        cfg["nohint"] = yesno("nohint", _nohint_text(facts.get("slight_xheight")),
                              bool(cfg["nohint"]))
    if cff and cfg["hint"] and not cfg["otf2ttf"] and ask("otf2ttf"):
        print("\n[otf2ttf] on: hint needs TrueType outlines")
        cfg["otf2ttf"] = True
    no_grid()
    truetype = not cff or cfg["otf2ttf"] or cfg["hint"]
    if not facts.get("freetype", True) and ask("bake_darkening"):
        skipped("bake_darkening", "measuring needs python-freetype-py (install it and ask again)")
        cfg["bake_darkening"] = ""
    elif ask("bake_darkening"):
        cur = str(cfg["bake_darkening"] or "")
        opts = [("", "no: where stem darkening is on, GTK and Firefox look bolder than Chromium"),
                ("auto", f"yes, at the GNOME interface size ({auto_ppem():g} px now)"),
                ("none", "only switch darkening off: every program as thin as Chromium"),
                ("custom", "yes, at a size you type in px")]
        if cur not in [v for v, _ in opts]:
            opts.insert(3, (cur, f"yes, at {cur} px (the current setting)"))
        cfg["bake_darkening"] = choice("bake_darkening", (
            "Draw FreeType's stem darkening into the outlines, so every program shows the same "
            "weight?"
            "\n\nGTK and Firefox can thicken thin stems (FREETYPE_PROPERTIES). Chromium and "
            "Electron never do, so the same font looks thinner there. This widens the vertical "
            "stems by what FreeType adds at one size and keeps it from adding it again: a CFF "
            "font declares a huge stem width and gets a lower BlueScale; a TrueType font is "
            "rescaled to 16000 units per em, which FreeType 2.15 barely darkens (a later FreeType "
            "may). Heights and spacing stay. At large sizes text comes out bolder than now, where "
            "darkening fades out."), opts, cur)
        if cfg["bake_darkening"] == "custom":
            cfg["bake_darkening"] = number("bake_darkening", "size in px")
    if cfg["bake_darkening"] and not truetype and ask("bake_all_sizes"):
        cfg["bake_all_sizes"] = yesno("bake_all_sizes", (
            "Keep the same letter heights with and without darkening at every size from 11 to 32 px, "
            "not only at the baked size?"
            "\n\nWithout it some other sizes (headings, mostly) can have x-height or capitals one "
            "pixel taller in one kind of program. With it the step takes the hinting value that leaves "
            "the fewest such sizes and lists what is left. The price: from 24 px up round letters "
            "(o, e) can stand a pixel above flat ones, in every program, which is the designer's "
            "overshoot that the font otherwise hides there."), cfg["bake_all_sizes"])
    if ask("alts"):
        alts = facts.get("alts", [])
        if alts:
            cfg["alts"] = yesno("alts", (
                f"Make {len(alts)} hidden alternate letters selectable?"
                f"\n\nThese alternates ({' '.join(alts[:12])}{' ...' if len(alts) > 12 else ''}) "
                "are reachable only through 'aalt', a glyph-picker bucket that no program turns "
                "on for text (and that would swap all of them at once). This gives each "
                "character its own cvXX feature. Nothing changes on screen until you turn one "
                "on: fontfeatures in fonts.conf (GTK), font-feature-settings in CSS, or the "
                "features step below (every program)."), True)
        else:
            skipped("alts", "no alternates hidden in aalt")
            cfg["alts"] = False
    if ask("features"):
        f = choice("features", (
            "Make OpenType features (stylistic sets, alternate letters) permanent?"
            "\n\nfontconfig's fontfeatures reach only GTK; Chromium, Electron, Qt, terminals "
            "and LibreOffice ignore them. This copies the chosen features into 'calt', which "
            "every program applies, so e.g. a single-storey a shows up everywhere. "
            "Afterwards a single feature can no longer be switched off on its own (only all "
            "of calt). Features that are wrong for running text (aalt, frac, ordn) are "
            "refused."), [
            ("", "none, leave the fonts as shipped"),
            ("fonts.conf", "the fontfeatures your ~/.config/fontconfig/fonts.conf turns on "
                           "for these families"),
            ("custom", "type the tags yourself")],
            cfg["features"] if cfg["features"] == "fonts.conf" else "")
        if f == "custom":
            f = _read("[features] tags, comma separated (e.g. ss06,cv07,case): ").replace(" ", ",")
        cfg["features"] = f
    if cfg["features"] and ask("feature_suffix"):
        cfg["feature_suffix"] = choice("feature_suffix", (
            "Give the fonts with baked features a new family name?"
            "\n\nWith a suffix the package installs e.g. 'Inter Alt': it can sit next to an "
            "untouched copy of the font, and you pick per program which look you get. Without "
            "it the fonts keep their name and the new forms appear everywhere the family is "
            "used."), [
            ("", "no, keep the family name"), (" Alt", "yes, add the suffix ' Alt'")],
            cfg["feature_suffix"])
    if ask("gasp"):
        cfg["gasp"] = choice("gasp", (
            "gasp table: per-size rendering hints for the rasteriser"
            "\n\nIt tells a renderer at which sizes to grid-fit and to anti-alias. Under "
            "hintslight (and with no hinting) FreeType ignores it. FreeType 2.15 passes its "
            "symmetric-smoothing bit to the bytecode, so with hintmedium/hintfull 'sized' and "
            "'gridfit' (which lack it) change ttfautohint's result up to about 20 px, "
            "unless the 2nd and 3rd stem-mode letters match (natural nnn, sharp sss); "
            "'smooth' matches what ttfautohint writes. Otherwise it is for Windows and font "
            "validators (fontbakery wants it present)."), [
            ("keep", "leave it as the font (or ttfautohint) wrote it"),
            ("smooth", "smooth and grid-fit at every size: the value Google Fonts uses"),
            ("sized", "Microsoft's old size-based scheme: no anti-aliasing from 9 to 16 px"),
            ("gridfit", "grid-fit and grayscale at every size")], cfg["gasp"])
    ask_reports(cfg, facts, ask, skipped)
    return cfg


def ask_reports(cfg, facts, ask, skipped):
    """The reports printed after the steps (fonttune/report.py): they read the
    built fonts and change nothing."""
    if ask("check"):
        opts = [("", "no check"),
                ("basic", "fonttune's own checks: a second or two, no extra packages")]
        if facts.get("fontbakery"):
            opts.append(("fontbakery", "fonttune's checks, then fontbakery check-universal: "
                                       "hundreds of checks of names, metrics and tables, many "
                                       "of them about web or Google Fonts rules; takes minutes"))
        # cheap and changes nothing, so offered by default (like hint's 'balanced')
        cur = cfg["check"] if cfg["check"] in [v for v, _ in opts][1:] else "basic"
        cfg["check"] = choice("check", (
            "Check the built fonts for the rendering problems fonttune has measured?"
            "\n\nAfter the steps every output font is read and these are reported:"
            "\n\noverlap: glyphs flagged as overlapping (OVERLAP_SIMPLE). fontTools' instancer sets "
            "the flag on every glyph, and FreeType then draws each glyph with 4x4 oversampling: on "
            "Adwaita Sans the flag alone changes 30-42% of the pixels at 13-20 px."
            "\n\nvf-hints: bytecode in a variable font. The hints fit the default instance "
            "only; under hintmedium/hintfull the other weights distort (Inter at wght 100: 64% "
            "more ink at 13 px)."
            "\n\ngasp: a ttfautohint font whose gasp table lacks symmetric smoothing at some "
            "sizes. FreeType 2.15 hands that bit to the bytecode, so under hintmedium/hintfull "
            "the strokes come out differently there (Noto Sans: depending on the ranges, pixels "
            "move anywhere from 8 to 48 px)."
            "\n\nnames: an empty family name."
            "\n\nOnly a report: no font is changed and the build never stops on it."
            + ("" if facts.get("fontbakery") else
               " (fontbakery is not installed, so only fonttune's checks are offered.)")),
            opts, cur)
    if not facts.get("freetype", True):
        for k in ("xheight", "darken"):
            if ask(k):
                skipped(k, "measuring needs python-freetype-py (install it and ask again)")
                cfg[k] = False if k == "xheight" else ""
        return
    hs = hintstyle()
    if ask("xheight"):
        mode = ("the font's bytecode (hint is on and the desktop uses hint style "
                f"'{hs}')" if cfg["hint"] and hs in ("medium", "full") else
                "FreeType's autofitter (hintslight)")
        cfg["xheight"] = yesno("xheight", (
            "List the interface sizes at which the Regular keeps its x-height?"
            "\n\nHinting rounds the height of the lowercase to whole pixels and the capitals "
            "on their own, so at each size the lowercase grows or shrinks by a different "
            "amount, also against the capitals. Under hintslight (GTK4's default, Chromium) "
            "the autofitter rounds up from .375 px: Adwaita Sans gets 3.0% taller lowercase "
            "at 12 pt and 3.9% shorter at 10 pt."
            f"\n\nAfter the steps the Regular is measured with {mode} at 9 to 14 pt in half "
            f"points, at your text scaling, and the sizes where the x-height and its ratio to "
            f"the capitals stay within 1.5% are marked clean (the interface font is "
            f"{auto_pt():g} pt now). Pick one of those for the GNOME interface font. Only a "
            f"report: nothing is changed."), bool(cfg["xheight"]))
    if ask("darken"):
        if hs not in ("slight", ""):
            print(f"  note: the desktop uses hint style '{hs}': stem darkening reaches TrueType "
                  "fonts only under hintslight. A curve fitted to a CFF Regular also changes "
                  "CFF fonts under every hint style; until you switch, nothing else changes.")
        if cfg.get("nohint"):
            print("  note: nohint is on: with its snippet enabled these families are unhinted "
                  "and the curve does not reach the TrueType ones (CFF ones are still "
                  "darkened if the Regular is CFF); the report measures the Regular as hintslight draws it.")
        cur = str(cfg["darken"] or "")
        opts = [("", "no"),
                ("2.5", "+2.5% ink at the interface size: a light lift that keeps the design's "
                        "weight"),
                ("5", "+5%: clearly darker, for thin fonts or low-contrast screens"),
                ("custom", "type the ink gain in percent (above 0, at most 20)")]
        if cur not in [v for v, _ in opts]:
            opts.insert(3, (cur, f"+{cur}% (the current setting)"))
        d = choice("darken", (
            "Fit a stem-darkening curve to the Regular and print the setting for it?"
            "\n\nFreeType can thicken thin stems (stem darkening), in TrueType fonts only "
            "under hintslight and in CFF fonts under every hint style, by an "
            "amount read off one global curve. With a TrueType Regular the curve leaves "
            "CFF fonts alone (darkening costs them x-height at many sizes; `fonttune darken "
            "--cff` turns it on); with a CFF Regular the report lists the sizes that change. The stock curve adds about 9% ink to a "
            "regular interface font at 16 px, more than most fonts need, and it is all or "
            "nothing."
            f"\n\nAfter the steps the stem of 'o' in the Regular is measured on the system "
            f"FreeType and a curve is fitted that adds the chosen ink at the interface size "
            f"({auto_ppem():g} ppem now) and fades to nothing at twice that size, so HiDPI "
            f"text is left alone. It prints a FREETYPE_PROPERTIES line for "
            f"~/.config/environment.d/; nothing is written. The setting is global: every "
            f"font the curve covers gets it. Chromium applies it to neither "
            f"kind."), opts, cur)
        if d == "custom":
            while True:
                d = number("darken", "ink gain in percent")
                if float(d) <= 20:
                    break
                print("  at most 20")
        cfg["darken"] = d


def ask_opsz(lo, hi, default):
    """The optical size to cut statics at: 'auto' or a number (a PKGBUILD clamps it)."""
    pt = font_pt()
    cut = min(max(pt, lo), hi)
    opts = [("auto", f"the GNOME interface font size, read when the package builds ({pt:g} pt now"
                     + (f", cut at {cut:g}" if cut != pt else "") + "). A clean chroot or a "
                     "desktop without GNOME's settings reads GNOME's default, 11"),
            (f"{default:g}", "the font's default optical size: the design the variable font "
                             "has when no size is applied to it"),
            ("custom", f"type a size in points ({lo:g} to {hi:g})")]
    v = choice("opsz", (
        "Optical size (opsz) to cut the static fonts at?"
        "\n\nThe variable font redraws its letters for the size they are read at: small "
        "optical sizes get wider letters, looser spacing and sturdier thin strokes, large "
        "ones tighter and finer. A static font keeps the one optical size it was cut at, "
        "whatever size it is used at."
        "\n\nPango (1.56.2 and later) sets opsz to the point size when it draws a variable "
        "font, so statics cut at the GNOME interface size look like the variable font does in "
        "the interface: Roboto Flex at 12 pt cut at opsz 14 instead of 12 has 2.3% less ink "
        "and is 1.2% narrower. text-scaling-factor does not count: GTK scales through the "
        "resolution and Pango keeps the point size. The value used is recorded in "
        "/usr/share/doc/<package>/STATIC_OPSZ."), opts, "auto")
    if v == "custom":
        while True:
            v = number("opsz", "optical size in points")
            if lo <= float(v) <= hi:
                break
            print(f"  between {lo:g} and {hi:g}")
    return v


def ask_main(argv=None):
    """`fonttune ask opsz VF --out FILE`: a question a PKGBUILD asks before the
    pipeline (statics are cut before `fonttune run`). The questions go to the
    terminal and the answer to FILE."""
    import argparse
    from pathlib import Path

    from fontTools.ttLib import TTFont
    ap = argparse.ArgumentParser(prog="fonttune ask", description=ask_main.__doc__)
    ap.add_argument("what", choices=("opsz",))
    ap.add_argument("font", help="the variable font the statics are cut from")
    ap.add_argument("--out", required=True, help="file the answer is written to")
    a = ap.parse_args(argv)
    try:
        with TTFont(a.font, lazy=True, fontNumber=0) as t:
            axes = {x.axisTag: x for x in t["fvar"].axes} if "fvar" in t else {}
    except Exception as e:  # noqa: BLE001 - fontTools raises many types on broken fonts
        ap.error(f"cannot read {a.font} ({type(e).__name__})")
    if "opsz" not in axes:
        ap.error(f"{a.font} has no opsz axis")
    ax = axes["opsz"]
    Path(a.out).write_text(f"{ask_opsz(ax.minValue, ax.maxValue, ax.defaultValue)}\n")
    return 0


def confirm(text):
    """Show the summary and wait for continue (default) or abort."""
    print(text)
    print("Press Enter to continue with the tuning, or type n to abort.")
    return _read("> ").lower() not in ("n", "no", "q", "abort")
