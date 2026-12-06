"""names.txt "VALUE:" lines: text redacted exactly as typed, never split into words.
Synthetic data only."""

from __future__ import annotations

import pytest
from conftest import outputs, run

from redact_local import names
from redact_local.errors import SafeError
from redact_local.placeholders import Registry


def test_value_lines_are_parsed_with_forms_roles_and_keep(tmp_path):
    p = tmp_path / "names.txt"
    p.write_text(
        "VALUE: Fakerton Widget Works | FAKERTON WIDGET => EMPLOYER\n"
        "value: Credit score 712\n"
        "# VALUE: Total 712 miles\n"           # commented out: left in
        "VALUE: Example Part 6 => KEEP\n"
        "VALUE:\n"                             # nothing to redact: a bad line
        "Jane Example => CLIENT\n",
        encoding="utf-8")
    nf = names.parse(p)
    assert [(v.line_no, v.forms, v.role) for v in nf.values] == [
        (1, ["Fakerton Widget Works", "FAKERTON WIDGET"], "EMPLOYER"),
        (2, ["Credit score 712"], None),
    ]
    assert nf.values[0].placeholder_base == "EMPLOYER" and nf.values[1].placeholder_base is None
    assert "Example Part 6" in nf.keep
    assert nf.bad_lines == 1
    assert [e.canonical for e in nf.entries] == ["Jane Example"]


def test_a_value_line_cannot_take_a_built_in_placeholder(tmp_path):
    p = tmp_path / "names.txt"
    p.write_text("VALUE: Fakerton Widget Works => VALUE\n", encoding="utf-8")
    with pytest.raises(SafeError):
        names.parse(p)


def test_value_lines_redact_whole_forms_only(tmp_path):
    m = tmp_path / "Matter 041"
    m.mkdir()
    (m / "application.txt").write_text(
        "Employer: Fakerton Widget Works since 2019.\n"
        "Prior employer FAKERTON WIDGET WORKS.\n"
        "The Fakerton office and a widget order stay.\n"
        "Credit score 712 on file. CREDIT SCORE: 712 again.\n"
        "Odometer 712 miles at delivery.\n"
        "Policy FK0099123 issued.\n",
        encoding="utf-8")
    run(m)
    names_txt = m / "_redact" / "names.txt"
    names_txt.write_text(names_txt.read_text(encoding="utf-8")
                         + "VALUE: Fakerton Widget Works => EMPLOYER\n"
                         + "VALUE: Credit score 712 => CREDIT-SCORE   # page 6\n"
                         + "VALUE: FK0099123\n"
                         + "# VALUE: Odometer 712 miles\n",
                         encoding="utf-8")
    run(m)
    out = "\n".join(outputs(m).values())
    assert "Widget Works" not in out and "WIDGET WORKS" not in out
    assert out.count("[EMPLOYER]") == 2
    assert "The Fakerton office and a widget order stay." in out      # never split into words
    assert "score 712" not in out.lower() and out.count("[CREDIT-SCORE]") == 2
    assert "Odometer 712 miles" in out                                # only the typed form
    assert "FK0099123" not in out and "[VALUE-1]" in out

    restore = Registry(m / "_redact" / "key.csv").restore_map()
    assert restore["EMPLOYER"] == "Fakerton Widget Works"
    assert restore["VALUE-1"] == "FK0099123"


def test_value_lines_are_not_listed_back_as_new(tmp_path):
    m = tmp_path / "Matter 042"
    m.mkdir()
    (m / "a.txt").write_text("Paid by Fakerton Widget Works.\n", encoding="utf-8")
    run(m)
    names_txt = m / "_redact" / "names.txt"
    names_txt.write_text(names_txt.read_text(encoding="utf-8") + "VALUE: Fakerton Widget Works\n", encoding="utf-8")
    run(m)
    run(m)
    assert "[VALUE-1]" not in names_txt.read_text(encoding="utf-8")


def test_a_value_line_commented_out_is_left_in_and_never_listed_again(tmp_path):
    from conftest import CONFIG

    from redact_local import autofix, check

    m = tmp_path / "Matter 043"
    m.mkdir()
    (m / "a.txt").write_text("Notes: zq77fk91 noted.\n", encoding="utf-8")
    run(m)
    names_txt = m / "_redact" / "names.txt"
    base = names_txt.read_text(encoding="utf-8")
    names_txt.write_text(base + "VALUE: zq77fk91   # account, found by local AI\n", encoding="utf-8")
    run(m)
    assert "zq77fk91" not in "\n".join(outputs(m).values())
    names_txt.write_text(base + "# VALUE: zq77fk91   # account, found by local AI\n", encoding="utf-8")
    run(m)
    assert "zq77fk91" in "\n".join(outputs(m).values())          # left in on purpose
    res = check.run_check(m, CONFIG)
    assert not [f for f in res.findings if f.kind == "known"]
    before = names_txt.read_text(encoding="utf-8")
    autofix.apply(m, res)
    assert names_txt.read_text(encoding="utf-8") == before
