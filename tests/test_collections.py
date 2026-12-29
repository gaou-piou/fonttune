"""Font collections: hintconf, the questions and the reports read them face by face."""
from fontTools.ttLib import TTCollection, TTFont
from fontTools.ttLib.tables.DefaultTable import DefaultTable

from test_cli import run
from test_outlines import make_font


def collection(path, *fonts):
    c = TTCollection()
    c.fonts = [TTFont(f) for f in fonts]
    c.save(str(path))
    return path


def two_faces(tmp_path):
    return collection(tmp_path / "c.ttc", make_font(tmp_path / "a.ttf", "truetype", "Alpha"),
                      make_font(tmp_path / "b.ttf", "truetype", "Beta"))


def test_hintconf_names_every_face_of_a_collection(tmp_path):
    ttc = two_faces(tmp_path)
    r = run("hintconf", "--style", "none", str(ttc))
    assert r.returncode == 0, r.stderr
    assert "<string>Alpha</string>" in r.stdout and "<string>Beta</string>" in r.stdout


def test_hintconf_medium_takes_the_hinted_faces_of_a_collection(tmp_path):
    a = make_font(tmp_path / "a.ttf", "truetype", "Alpha")
    f = TTFont(a)
    for tag in ("fpgm", "prep"):
        f[tag] = DefaultTable(tag)
        f[tag].data = b"\xb0\x00"
    f.save(tmp_path / "h.ttf")
    ttc = collection(tmp_path / "c.ttc", tmp_path / "h.ttf", make_font(tmp_path / "b.ttf", "truetype", "Beta"))
    r = run("hintconf", str(ttc))
    assert r.returncode == 0, r.stderr
    assert "Alpha" in r.stdout and "<string>Beta" not in r.stdout and "c.ttc#1" in r.stderr


def test_reports_run_on_a_build_of_collections_only(tmp_path):
    ttc = two_faces(tmp_path)
    r = run("run", "--no-config", "--no-ask", "--check", "basic", "--darken", "3", "--xheight",
            "-o", str(tmp_path / "out"), str(ttc))
    assert r.returncode == 0, r.stderr
    assert "c.ttc#0" in r.stdout and "c.ttc#1" in r.stdout
    assert "Traceback" not in r.stdout + r.stderr
    assert "fonttune darken: skipped" in r.stdout and "fonttune xheight: skipped" in r.stdout


def test_a_collection_does_not_hide_the_other_fonts_from_the_questions(tmp_path, monkeypatch):
    from fonttune import cli
    seen = []
    from fonttune.steps import expose_alts
    real = expose_alts.plan
    monkeypatch.setattr(expose_alts, "plan", lambda fonts: seen.append(len(fonts)) or real(fonts))
    fx = cli.facts([str(two_faces(tmp_path)), str(make_font(tmp_path / "s.otf", "cff"))])
    assert seen == [1] and fx["cff"] and not fx["truetype"]
