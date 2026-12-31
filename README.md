# fonttune

One pipeline of font-tuning steps for the `*-hinted` packages (not on the AUR;
PKGBUILDs fetch it as a git source on `main`).

    fonttune steps
    fonttune run --profile clean --pixel-grid 16 -o out/ fonts/*.ttf
    fonttune run --dry-run ...        # print the plan only

Inputs are copied to `-o` first; steps edit the copies. A `fonttune.json` in
the output records the version and the steps applied.

What a font is (TrueType, CFF, CFF2, a collection) is read from its tables, never from its
suffix. No two inputs may end up in the same output file, `-o` may not be a directory where an
input would be overwritten (use `--in-place`), and with `--in-place` the conversion of `X.otf`
stops if an `X.ttf` is already there. All of this is checked before anything is written.

`otf2ttf` converts CFF and static CFF2 outlines; `X.otf` becomes `X.ttf` (a TrueType font that
is named `.otf` is only renamed). A variable CFF2 font cannot be converted: it is left as it
is, with a line, and `hint` and `pixel_grid` skip it.

Collections (`.ttc`, `.otc`) are copied unchanged: no step edits them. `check` and `hintconf`
read them face by face; `xheight` and `darken` measure a single font and say so when there is
none.

Order: weights, trak, otf2ttf, overlaps, alts, feature_cmap, bake_darkening, even_spacing | pixel_grid, hint, features, gasp.

`weights` sets OS/2 usWeightClass of static fonts to the standard scale by their subfamily
name (nameID 17 or 2; without 17, also a weight word ending nameID 1, as in "Roboto Black").

`overlaps` (`--overlaps`, on in the `clean` profile) merges the contours of the glyphs a static
TrueType font flags as overlapping (OVERLAP_SIMPLE/COMPOUND) with skia-pathops and clears the
flags: FreeType draws flagged glyphs with 4x4 oversampling, which moves 30-42% of the pixels at
13-20 px (what `check` reports as `overlap`). Only the flagged glyphs are touched, and a font with
none is not rewritten. Left alone, with a line saying why: variable fonts (their gvar deltas need
the unmerged contours; cut statics with `fonttune statics`), CFF fonts (run otf2ttf: it never sets
the flag) and fonts with bytecode (merging strips the instructions of the glyphs it changes),
unless the `hint` step runs in the same plan and re-hints them. A glyph pathops cannot merge keeps
its font unchanged; without `python-skia-pathops` the step is skipped. Measured on Google Sans and
Roboto Flex statics: ink -0.4%, the flag alone was the rest of the pixel change.

`feature_cmap` runs whenever `features` bakes something (`--no-feature-cmap`,
`FONTTUNE_FEATURE_CMAP=false` turn it off). A feature baked into `calt` makes every renderer draw
the alternate, but the alternate glyph (a.alt, alpha.ss01) is reached only through GSUB, and the
autohinter finds a glyph's script through the cmap: an unencoded glyph is not snapped to the blue
zones. FreeType 2.15 built with HarfBuzz follows GSUB for some of them; Chromium's and Electron's
FreeType does not (Google Sans with ss08 baked, at 16 px: every `a` 1 px shorter than `r` and `n`
in Chrome, right in GTK). So a measurement with the system FreeType does not show it. The step
follows each encoded character through the single (type 1) and alternate (type 3) substitutions of
the baked tags (and rvrn, which always runs), in lookup order, and points the cmap at the glyph it
ends on. It runs before even_spacing/hint, so kerning classes and ttfautohint see the alternates
too. A Private Use code (Inter's alternates) does not count as encoded.

Other lookups that read the character (a ligature such as fi or the hidden logo ligatures of
Google Sans, smcp, tnum, a calt context) only ever see the alternate afterwards, so they are
taught to treat it as they treated the old glyph (`steps/gsub_alike.py`): text shaped with the
default features comes out as before, optional features get the missing entries and keep the
rules the font already has for the alternate (Syne's tnum gives tabular figures again instead of
being undone by the baked ss04). "Treat as before" follows the order HarfBuzz really uses: Arabic,
Indic, USE, Khmer and Myanmar text goes through ccmp, locl and the shaping features (joining
forms, conjuncts) before calt, whatever the lookup order, so those learn the alternate too
(`steps/shapers.py`). A re-encoded combining mark joins the mark filtering sets and the attachment
class of the mark it replaces, so lookups that skip other marks still see it. A character that text of two such scripts would need different rules for
(a shared digit, say) keeps its cmap entry, and the log says so. So does a character that some
script's text would not get the baked form for: a language system without the carrier
(`--feature-target`, calt) takes only the tags it registers itself, and a character every script
shares is in that text too (Google Sans with ss01-ss09: arab registers none of them, so the
asterisk and the arrows stay as they are). Turning calt off no longer brings the old form back. Left alone,
with the reason printed: contextual substitutions of the baked tags, and a character that a
feature of ordinary text cannot treat the same way in both forms. `--feature-skip` applies to it
as to `features`. Features that stay optional (CSS, fontfeatures) cannot be fixed this way: their
alternates are still unhinted when switched on.

In CFF fonts the cmap is not enough: their hinter reads the stem hints stored in each glyph.
Where the hints of a re-encoded alternate miss its height (Manrope 5.000 `a.ss01`: the `a` up to
1.3 px taller than the `o`), the step re-hints that glyph with fontforge (`steps/cff_hints.py`);
a zone that most of the font's own letters leave unhinted does not count as missed. Outlines,
widths and glyphs that reach their zones stay as they are; a re-hinted glyph keeps the designer's
stems that have an edge in a zone and both edges on its outline. Without fontforge it says so and keeps the hints. CID-keyed
and CFF2 (variable) fonts are not re-hinted.

`features` copies the lookups of the listed tags into `calt`, for every script and language that
registers them (one that had no `calt` gets one). A font without a tag, or without GSUB, is left as
it is for that tag; a tag no font of the set has fails the build. Features that are wrong for all
text (aalt, ordn, salt, dlig, hlig, hist, frac, numr, dnom) are refused. `--feature-family` and
`--feature-suffix` rename the CFF table and the variable instances' PostScript names too.
The font records the suffix it was given (a name record), so a second build over the same files
does not append it again; a stock name that happens to end like the suffix still gets it.
Names that abbreviate the family ("IBM Plex Sans Cond ExtLt", PostScript "Adwaita-Mono") are
renamed as well: a suffix is appended to them, `--feature-family` builds them from the new
family and the style, and PostScript names are always built that way (at most 63 characters).
After font-patcher only name records that show corruption (empty, control characters, CJK
where the RIBBI name is ASCII) are repaired; a typographic family that differs from nameID 1
is kept.

`alts` (`--alts`, on in the `clean` profile) is for fonts that draw alternate letters
but reach them only through `aalt` (Google Sans: single-storey a, J with a bar,
slashed zero, ...), which no renderer applies to text. It adds one `cvXX` per
character, off by default, so fontconfig `fontfeatures`, CSS or `features=fonts.conf`
can turn on just the ones wanted. It runs before `feature_cmap` and `features`, so the same run can
also bake the `cvXX` it adds (`--features cv01`, or one that fonts.conf turns on). Accented letters go with their base letter,
ligatures with the component that has the alternate (f_t with t); the build prints
the table (`fonttune/steps/expose_alts.py --list FONT...` shows it without changing
anything). The lookups run last, so case/liga forms get their own alternate
(zero.cap -> zero.alt.cap) and tabular or fraction figures are left alone.

`even_spacing` (`--even-spacing latin,greek,cyrillic|all`) adds one kern lookup that every script
and language system applies. The designer's kerning stays: a glyph pair the font already kerns,
accented forms included, gets no correction. A negative correction stops where the full outlines
of the two glyphs (accents, crossbars, descenders; every master of a variable font) come within
10 units/1000 em, so a pair that was clear stays clear; the amount itself is measured at the
default instance. Each glyph is taken at the master where it reaches furthest, and the log counts
the corrections that had no room (a variable font with very tight masters loses most tightening).
A font that kerns through the legacy `kern` table has those pairs copied into
GPOS, because shapers stop reading the table once GPOS has a kern feature (the table stays for
programs that read only it). Right-to-left pairs are not copied: right-to-left scripts without a
GPOS kern feature get none added and go on reading the table. A font whose kerning cannot be
copied (`kerx`, an unreadable, minimum or cross-stream subtable) is left as it is, and the log
says why.

`pixel_grid` rounds advances and kerning (GPOS and the legacy `kern` table) to whole pixels at
one ppem, in static TrueType fonts (CFF fonts need `otf2ttf` or `hint` in the same run;
`configure` asks before it turns the conversion on). Glyphs that connect through their advance edge (box and block
elements, Arabic, Syriac, N'Ko and other cursive scripts, Devanagari, Bengali, Gurmukhi and
relatives, with their GSUB forms) are only rounded down, by less than a pixel, so joins never open.
It and a baked `trak` drop `hdmx` and `LTSH`, which would still give the old widths.

`hint` runs ttfautohint (presets balanced, sharp, natural, light; `--hint-mode/-min/-max/-limit/-xheight/-xsnap` override) and adds otf2ttf, at its place in the order, when it gets CFF fonts. A font with no glyph ttfautohint can read stem widths from (symbol and icon fonts, scripts it does not know) is hinted with `--symbol`, with a line saying so: its symbols keep their drawn shape. The default x-height snapping exceptions are `10, 12` (ttfautohint's own default is none): at those sizes the x-height is not rounded to whole pixels, which keeps it closer to the design and, with the balanced preset, merges fewer i/j dots and diaereses; at 11 and 13 px excepting them merged more, so they are not (5-12% fewer merged glyphs over 10-13 px than with the earlier `10-13`; measured in `steps/hint.py`). `--hint-xsnap 10-13` gives the earlier default, `none` ttfautohint's. Values ttfautohint would reject (a limit below the range maximum, an x-height of 1 to 5, a malformed snapping list; a list starting with `-` is written `--hint-xsnap=-9,13`) stop `run` and `configure` before anything is written. FreeType runs the bytecode only at hintmedium/hintfull, so under hintslight it changes nothing; `configure` reads the desktop hint style and preselects `no` there. `fonttune hintconf -o 80-x.conf FONT...` writes the fontconfig snippet that enables bytecode hinting for those families; `--style none` writes the `nohint` one instead. Chromium and Electron would round every advance to whole pixels under it, so the rule skips the browsers and apps it lists by executable name (Chrome, Edge, Brave, Vivaldi, Thorium, Opera, electron, VS Code, Discord, Slack, Spotify, Obsidian, ...; see `fonttune/hintconf.py`). fontconfig has nothing else to tell them by: an Electron app that is not listed gets the rule, `--exclude PROGRAM` (repeatable) adds it.

`nohint` (`--nohint`, `FONTTUNE_NOHINT=true`) leaves the fonts alone and has the package
ship `conf.avail/81-<package>-nohint.conf`, written by `fonttune hintconf --style none
FONT...`: `hintstyle=hintnone` for every built family, variable ones included, off until
linked into `/etc/fonts/conf.d/`. The outlines are then drawn as designed and only
anti-aliased, as on macOS. Measured with Pango/cairo at 12-18 px (mean gray difference
from the unhinted design / extra ink), hintslight against hintnone: SF Pro 0.133 / +3.8%
against 0.040 / 0%, Inter 0.102 against 0.039, Iosevka 0.135 against 0.035. The rule wins
over the hint style a program asks cairo for (GTK4's built-in hintslight: identical
bitmaps to hintnone once it is on); Chromium and Firefox read it too. It excludes `hint`,
and stem darkening no longer reaches those families if they are TrueType (CFF ones are
still darkened). It is the `nohint` answer of the `hint`
question (a question of its own for variable fonts, where hint is not asked) and shows the
Regular's x-height change at the interface size under hintslight.

`fonttune configure --save-to FILE FONT...` asks the questions, prints a summary of the choices with what to set up in the system and browsers, waits for Enter (n aborts), and writes the settings;
`fonttune run --config FILE --in-place [--only|--skip steps] FONT...` applies them.
`FONTTUNE_<KEY>` environment variables (e.g. `FONTTUNE_OTF2TTF=true`) answer a question
without asking. `trak` is empty, `strip`, `stat`, `auto` (bake at the GNOME interface font size, read when it runs), `usage` or a point size to bake.
Empty and `stat` only keep the table (and add `STAT`): a tool that rewrites the font
afterwards drops it. FontForge does, so after Nerd Fonts patching a package that ran `weights,trak`
first ships no tracking unless it copies `trak` (with the name records its tracks refer to) from
the unpatched font back (for `stat`, then runs `--only trak` to add `STAT`). `strip`, `auto`, `usage` and a size are in
the advances and survive.
`usage` bakes each family at the size GNOME uses it: `font-name`, `document-font-name` or
`monospace-font-name` (x text-scaling-factor, in that order when a family is in two), also
for families that extend a set one (`SF Pro Text` under `SF Pro`); others get the
interface size. With `document-font-name 'SF Pro 14'` SF Pro gets Apple's 14 pt value,
-22 units/glyph (-1.07% of the em), instead of the interface size's +12. The build log
prints the size and source per family. Variable fonts are baked too: HVAR deltas add to
the hmtx advance, so one constant moves every instance alike.
`pixel_grid` and `even_spacing` are mutually exclusive.

The last three questions pick reports that run after the steps on the built
fonts and change nothing: `check` (empty, `basic` or `fontbakery`; default
`basic`), `xheight` (true/false: the clean UI sizes of each family's font
closest to Regular, measured the way this desktop hints; above 8 families, only
the families GNOME uses) and `darken` (empty or the ink gain in percent, above 0
and at most 20: prints the `FREETYPE_PROPERTIES` line for it, fitted on a font
without darkening baked in, skipped when all have it). Flags `--check`, `--xheight`, `--darken`; env `FONTTUNE_CHECK`,
`FONTTUNE_XHEIGHT`, `FONTTUNE_DARKEN`. A failing report is printed and skipped,
never stops the build. xheight and darken need python-freetype-py; without it
`configure` skips them and says why.

Repository: `git@github.com:gaou-piou/fonttune.git`
(PKGBUILDs build with the latest `main` and do not depend on a fonttune version, so a
change to the command line or to a step must keep existing PKGBUILDs working).

Local testing from a PKGBUILD: `FONTTUNE_DEV=true makepkg -f` (also 1/yes/on). The
`*-hinted` PKGBUILD then copies a local fonttune working tree, uncommitted edits included,
into `$srcdir/fonttune-local` and builds with it: the tree in `FONTTUNE_DEV_DIR`, else the
one set with `bin/fonttune dev set [path]` (default: this tree; saved in
`~/.config/fonttune/dev`, `fonttune dev unset` forgets it, `fonttune dev` shows it), else the
`fonttune` directory next to the package's directory. With none of them it says so and
builds with the git source: a missing tree never stops the build. The build log says
`==> fonttune: LOCAL tree` and the package's `FONTTUNE_REV` reads `local:<commit>[-dirty]`.
Without `FONTTUNE_DEV` (or false; AUR helpers) the PKGBUILDs always use the git source,
whatever is set. `FONTTUNE_REPO`/`FONTTUNE_REF` still pick the git source.

Tests: `python -m pytest tests`.

## The same weight everywhere: `bake_darkening`

GTK and Firefox can thicken thin stems (FreeType's stem darkening); Chromium and Electron never
do, so one font looks thinner there. `--bake-darkening auto` (the GNOME interface size) or a size
in px draws that extra weight into the outlines, per font (CFF: per FontDict), by the amount
FreeType itself adds; `none` only switches darkening off, so every program draws as thin as
Chromium. Stems are widened sideways only, on the outline's own points: no edge moves further than
half of the added width (no spikes at sharp joins), shapes drawn the other way round get bolder
too, and separate shapes (dot and accent) keep at least half of the gap between them. In CFF fonts:

- the vertical stems get wider; heights, advance widths and horizontal hints stay;
- the font declares a huge `StdVW`, so FreeType stops darkening its vertical stems. It still
  darkens horizontal ones, whatever a font says, so the widening is centred between the two
  kinds of program;
- `BlueScale` is lowered where Chromium's whole-pixel size (15 for 14.67) would otherwise make
  the x-height one pixel taller than elsewhere.

Each `BlueScale` value is tried on FreeType, and round letters stay level with flat ones below
24 px. Only the baked size is matched, so some other sizes can differ by a pixel.
`--bake-all-sizes` takes the value that leaves the fewest sizes from 11 to 32 px different (none
for Manrope); round letters can stand a pixel above flat ones from 24 px up, in every
program. The step lists the sizes left. A darkening curve whose `y4` is above 0 cannot be
switched off by a font: the step then leaves the fonts alone.

TrueType fonts are darkened by FreeType's autohinter, which no table can stop. FreeType 2.15
computes the amount in pixels and applies it in font units, so its strength is 64 x ppem /
unitsPerEm of what was meant: at 14.67 px about half at 2000 units per em, next to nothing at
16000. So a TrueType font is rescaled to 16000 units per em (less if a glyph would not fit its
16-bit coordinates) and its stems are widened; a FreeType that corrects this would darken it
again. Rescaling drops TrueType instructions, so a font that has them is changed only when the
hint step follows. Do not enable the package's hinting snippet (`hintconf`) for such a font:
programs that obey it and programs that do not would draw it differently. A variable TrueType
font can only have darkening switched off (`none`), and only without hints (a `prep` that merely
sets dropout control is not one). A font is rescaled only when every table in it
is one that is rescaled, holds no font units, or is dropped: one with `kerx`, `ankr`, `SVG `,
`sbix`, Graphite, an unreadable `kern` subtable or a table fonttune does not know is left as it
is, and the line names the table. One very wide glyph (a logo) can keep the units per em well below 16000: FreeType
then still darkens the font, and the build log says by about how much.

Subpixel or grayscale antialiasing and the pixel size remain the program's choice. Darkening fades
out at large sizes and the drawn weight does not, so headings come out bolder than before. CFF2
fonts and collections (`.ttc`) are left as they are. It measures through python-freetype-py. Where stem darkening is off (FreeType's default), baking makes the text bolder
in every program. `darken` refuses a font with the weight already drawn in, and the step does not
bake it twice: a baked TrueType font says so in its version string (`fonttune: darkening baked`),
whatever units per em it ended up with.

## Stem darkening: `darken`

`fonttune darken [--ppem 16] [--zero-at 32] [--ink 2.5] FONT [FONT...]`
prints a `FREETYPE_PROPERTIES` line with a darkening curve fitted to the
first font: the text gains `--ink` percent of ink at `--ppem` (default: the
GNOME interface size) and nothing from `--zero-at` (default twice that, the
HiDPI screen) up. FreeType's stock curve adds about 9% at 16 px. The gain
moves in steps of about 1% (FreeType rounds the amount to 1/64 px), so the
closest step wins. It shows the gain at a few sizes for every font given and
any dotted letter (`i`, `ä`, `ΐ`) whose dot merges into the body. It reaches
TrueType fonts only under hintslight (cairo/GTK3, GTK4 with hinting on) and
CFF fonts under every hint style; Chromium applies neither. Every font the
curve covers on the system gets the same curve.

CFF fonts are covered only by a curve fitted to a CFF font, or with `--cff`;
otherwise the line keeps their darkening off (FreeType's default). With CFF
darkening on, whatever the amount, FreeType's CFF hinter stops rounding small
x-heights and capitals up, so CFF text loses a whole pixel of height at many
sizes, also at and above `--zero-at`. Measured on the 203 CFF fonts installed
here (FreeType 2.15, 9 to 48 px), an all-zero curve changes the x-height of 194
of them, at between 6 and 127 fonts per size up to 40 px. A curve fitted to a
TrueType interface font adds up to 5% median ink to them, yet 22 to 97 of them
lose ink at a given size from 9 to 29 px. When CFF darkening is on, the report
lists for every CFF font given the sizes where its x-height or capitals move;
`bake_darkening` adds the weight without that. Nothing is
written: put the line in `~/.config/environment.d/` yourself. The
measurements use the system FreeType (`fonttune/ftrender.py`); freetype-py
wheels bundle an older one.

## UI size and x-height: `xheight`

`fonttune xheight [--pt 9,10,11] [--mode slight|full] FONT [FONT...]` lists,
for each size, the exact x-height in pixels, the x-height after hinting, and
how much the lowercase changes against the capitals. Under hintslight the
autofitter rounds the x-height to whole pixels and scales the lowercase with
it, so the change depends on the size: Adwaita Sans is +3.0% at 12 pt, -0.2%
at 11 pt and +7.5% at 11.5 pt. Sizes where the x-height and the
lowercase/capital ratio both stay within `--tolerance` (1.5%) are listed as
clean; pick the UI font size from them. `<- now` marks the size GNOME uses the font's family at (interface, document or monospace font, as for `trak = "usage"`; others: the interface size). When that size is not clean, the sizes around it are also tried every 0.1 pt (GNOME takes fractions such as `Inter 11.2`), and the nearest clean one within 0.5 pt is named. When there is none (Inter and Adwaita Sans at 11 pt: x/H -3.2%, clean only from 12.2 pt), it says which size within 0.5 pt comes closest (the two changes added together are smallest; on a tie, the size in use), then the nearest clean size (searched up to 3 pt away, or as far as the nearest listed one), and `nohint`: unhinted, the x-height stays exact at every size. Further sizes are in the table only: 1 pt at 11 pt is 9% larger or smaller text. Variable fonts with an `opsz` axis
are measured at opsz = the size in points, as Pango draws them. `--mode full`
reads what hintmedium/hintfull run: a TrueType font's own bytecode (one without
it is skipped there, FreeType autohints it anyway) or, for CFF fonts, FreeType's
CFF hinter, which draws them under every hint style. Exit status 1 when no font
could be measured, 2 on bad options or unreadable files.

## Checking built fonts: `check`

`fonttune check [--fontbakery] FONT [FONT...]` looks for what measurably
changes rendering on this desktop:

- `overlap`: glyphs flagged OVERLAP_SIMPLE/COMPOUND. FreeType renders them
  with 4x4 oversampling; on Adwaita Sans the flag alone changes 30-42% of
  the pixels at 13-20 px (fontTools' instancer sets it on every glyph unless
  told to remove the overlaps, as `statics` does).
- `vf-hints`: a variable font with bytecode. The hints fit the default
  instance; under hintmedium/full the other weights distort.
- `gasp`: a ttfautohint font whose gasp leaves symmetric smoothing off in
  any range. Under hintmedium/full FreeType 2.15 runs its bytecode
  differently (Noto Sans: 0x3 at every size moves pixels up to 20 px; 0x3
  only from 21 ppem, or 0x7, moves them up to 48 px too), except when the
  2nd and 3rd stem-mode letters match (natural/light nnn, sharp sss). ttfautohint is
  recognised by its bytecode, so fonts hinted without a version string (the `hint` step
  writes none) are checked too, and the stem mode is read back from it. Other hinters were not measured, so
  their fonts are not flagged.
- `names`: no family name.

Collections (`.ttc`) are checked font by font. Exit status 1 when anything
is found, 2 when a file cannot be read. `--fontbakery` also runs
`fontbakery check-universal` (not a dependency: `pip install fontbakery`).

## Variable fonts: `statics` and `fit-weight`

`fonttune statics -o OUT --family NAME [--suffix S] [--weights "300 400 700"]
[--axis TAG=VALUE ...] [--regular-wght N|auto] [--no-scale] VF.ttf...`
cuts static instances (fontTools instancer) and writes RIBBI names, OS/2 and
italic metadata. TrueType variable fonts give `.ttf` statics; CFF2 ones give static CFF fonts
named `.otf` (add `--otf2ttf`, or `--hint`, in the `run` that follows for TrueType), with their
overlaps merged and their hinting kept (blue zones, stem widths and stem hints). A source with
several FontDicts (Source Serif 4) gives CID-keyed statics: CFF has no other form for them, so
their glyph names become `cid00001`, ... and `alts`, which tells alternates by their `.alt`
names, finds none in them (run it on the variable font before cutting). Pin other axes with `--axis` (`opsz=14`, `slnt=-10`,
`FLAR=100`; a non-zero `slnt` or `ital` makes the cut an italic); `opsz=auto` is the GNOME interface size in points (without
text-scaling-factor, which GTK applies through the resolution), the value
Pango 1.56.2+ gives a variable font's opsz (measured on Pango 1.58: a 12 pt
layout renders pixel for pixel as opsz=12, at 96 and 120 dpi; Roboto Flex at opsz 14 instead has 2.3% less
ink and is 1.2% narrower). Pins outside an axis range are clamped. `--suffix`
adds a width/voice to the family. `fonttune ask opsz VF.ttf --out FILE` asks
for the opsz pin with these numbers (auto, the font default or a size in the
axis range) and writes the answer to FILE; the static PKGBUILDs ask it on a
terminal when `STATIC_OPSZ` is unset. With
`--regular-wght auto` the Regular is cut at the weight whose horizontal bars
land on whole pixels at 16 ppem, measured at the `--axis` pins that are being
cut (`fonttune fit-weight [--axis TAG=VALUE ...] FONT.ttf` shows the
table), and the lighter weights are re-spaced to match (those below Regular
from the axis minimum, at least 100). A number given instead of `auto` must be
103-697: nearer to Thin or Bold, neighbouring weights would be cut at the same
wght. A requested weight outside the axis is
skipped, and `statics` says so. Run `fonttune run` on
the output afterwards.
