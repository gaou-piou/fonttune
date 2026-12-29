"""fix_weights: without nameID 17 the weight word may be in nameID 1."""
import sys
from pathlib import Path

import pytest
from fontTools.fontBuilder import FontBuilder

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from fonttune.steps.fix_weights import target  # noqa: E402


def font(family, style, weight, vendor="TEST", typo_family=None):
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef"])
    fb.setupCharacterMap({})
    names = {"familyName": family, "styleName": style}
    if typo_family:
        names["typographicFamily"] = typo_family
    fb.setupHorizontalMetrics({".notdef": (500, 0)})
    fb.setupHorizontalHeader()
    fb.setupNameTable(names, mac=False)
    fb.setupOS2(usWeightClass=weight, achVendID=vendor)
    return fb.font


@pytest.mark.parametrize("family, style, weight, vendor, want", [
    ("Roboto Black", "Regular", 900, "TEST", 900),
    ("Roboto Black", "Italic", 900, "TEST", 900),
    ("SF Mono Heavy", "Regular", 900, "APPL", 800),          # the documented case
    ("Foo Extra Bold", "Regular", 750, "TEST", 800),
    ("Foo Semi-Bold", "Italic", 650, "TEST", 600),
    ("Foo Light Condensed", "Regular", 250, "TEST", 300),
    ("Foo Thin", "Regular", 250, "APPL", 200),
    # a single face that declares itself regular stays so, whatever its name says
    ("Archivo Black", "Regular", 400, "TEST", 400),
    # no weight word: the RIBBI style decides, as before
    ("Foo", "Regular", 500, "TEST", 400),
    ("Foo Condensed", "Bold", 600, "TEST", 700),
    # the bold that is style-linked to a light or heavy family: nothing says how heavy
    ("Foo Light", "Bold", 600, "TEST", 600),
    ("Foo Black", "Bold Italic", 950, "TEST", 950),
])
def test_weight_word_in_the_family_name(family, style, weight, vendor, want):
    got = target(font(family, style, weight, vendor))
    assert (got[2] if got else weight) == want
