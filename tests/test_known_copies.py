"""Every copy of a redacted identifier is redacted, however it is written. The detectors decide
copy by copy, and an identifier line in names.txt builds no matcher of its own, so a copy the
detector missed (here: in lower case) used to stay in the output, where only ``check`` found it.
Synthetic data only."""

from __future__ import annotations

import json

from conftest import CONFIG, assert_no_secrets, cli, outputs, run

from redact_local import check, names

FIRST = "The tenant lives at 1234 Fakewood Ave NE, Seattle, WA 98105.\n"
SECOND = "Records list 1234 fakewood ave ne as the home. Mail goes to the Fakewoodplex office.\n"


def _matter(tmp_path):
    m = tmp_path / "Matter 030"
    m.mkdir()
    (m / "a.txt").write_text(FIRST, encoding="utf-8")
    (m / "b.txt").write_text(SECOND, encoding="utf-8")
    return m, m / "_redact" / "names.txt"


def _out(m) -> dict[str, str]:
    return {k.split(".")[0]: v for k, v in outputs(m).items()}


def _address_line(names_txt) -> tuple[str, str]:
    line = next(ln for ln in names_txt.read_text(encoding="utf-8").splitlines()
                if (names.note_placeholder(ln) or "").startswith("ADDRESS-") and "Fakewood" in ln)
    return line, names.note_placeholder(line)


def _user_edit(names_txt, old: str, new: str) -> None:
    body = names_txt.read_text(encoding="utf-8")
    assert old in body
    names_txt.write_text(body.replace(old, new), encoding="utf-8")


def test_a_copy_in_another_case_gets_the_same_placeholder(tmp_path):
    m, names_txt = _matter(tmp_path)
    result = run(m)
    _line, ph = _address_line(names_txt)
    out = _out(m)
    assert f"[{ph}]" in out["a"] and f"[{ph}]" in out["b"]
    assert "fakewood ave" not in out["b"].lower()
    assert result.summary["redactions"]["other_copies"] >= 1
    assert not check.run_check(m, CONFIG).of("known")


def test_strict_spreads_too(tmp_path):
    m, _names_txt = _matter(tmp_path)
    run(m, "strict")
    assert "fakewood ave" not in _out(m)["b"].lower()


def test_a_selected_identifier_line_redacts_every_copy_and_the_forms_typed_on_it(tmp_path):
    m, names_txt = _matter(tmp_path)
    run(m)
    line, ph = _address_line(names_txt)
    # The user uncomments the address and adds a form the detector never finds.
    assert not line.startswith("#")                     # identifiers are listed uncommented
    value, note = line.split("=>", 1)
    _user_edit(names_txt, line, f"{value.rstrip()} | Fakewoodplex =>{note}")
    run(m)
    out = _out(m)
    assert "fakewood ave" not in out["b"].lower() and "Fakewoodplex" not in out["b"]
    assert out["b"].count(f"[{ph}]") == 2
    assert names.parse(names_txt).identifier_forms[ph][-1] == "Fakewoodplex"


def test_a_value_left_in_is_not_spread(tmp_path):
    m, names_txt = _matter(tmp_path)
    run(m)
    line, _ph = _address_line(names_txt)
    _user_edit(names_txt, line, f"# {line}")                 # the user comments it out: left in
    result = run(m)
    out = _out(m)
    assert "1234 Fakewood Ave NE" in out["a"] and "1234 fakewood ave ne" in out["b"]
    assert result.summary["redactions"]["other_copies"] == 0


def test_a_handle_spreads_only_with_its_at_sign():
    from redact_local.pipeline import _identifier_regex

    rx = _identifier_regex("@qfakerton", "HANDLE")
    assert rx.search("ping @QFakerton today") and not rx.search("qfakerton is a word here")
    assert _identifier_regex("Apt 5", "ADDRESS") is None                    # too short to spread
    assert _identifier_regex("quentin.fakerton@example.com", "EMAIL").search("To: Quentin.Fakerton@Example.com")
    assert not _identifier_regex("quentin.fakerton@example.com", "EMAIL").search("Quentin Fakerton, example.com")


def test_adopt_takes_a_known_identifier_finding(tmp_path):
    m, names_txt = _matter(tmp_path)
    run(m)
    line, ph = _address_line(names_txt)
    # Commented out by a tool write, not the user's save: listed, still redacted until the user saves.
    names.write_keeping_state(names_txt, names_txt.read_text(encoding="utf-8").replace(line, f"# {line}"))
    run(m)
    assert ph not in names.parse(names_txt).identifier_forms
    # A copy the run never saw (as if added to the output by hand): check reports it.
    p = next((m / "redacted").rglob("b*.txt"))
    p.write_text(p.read_text(encoding="utf-8") + "\nAlso 1234 Fakewood-Ave-NE.\n", encoding="utf-8")
    known = [f for f in check.run_check(m, CONFIG).of("known") if f.placeholder == ph]   # and check.json
    assert known
    proc = cli("adopt", str(m), known[0].id, cwd=tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert_no_secrets(proc.stdout + proc.stderr)
    assert ph in names.parse(names_txt).identifier_forms              # the line is active now


def _spread(text, forms: dict[str, str], spans=(), kept=(), left_in=frozenset()):
    """Run the copy-spreading step alone on one text. ``forms``: placeholder -> spelling."""
    from types import SimpleNamespace

    from redact_local import pipeline
    from redact_local.detect import Analysis

    a = Analysis(text, spans=list(spans), kept=list(kept))
    fr = SimpleNamespace(analysis=a, name_analyses=[], left_in=sum(1 for k in kept if k.reason == pipeline.LEFT_IN))
    registry = SimpleNamespace(rows={ph: {v: 1} for ph, v in forms.items()},
                               category={ph: ph.rsplit("-", 1)[0] for ph in forms})
    names_file = SimpleNamespace(identifier_forms={ph: [v] for ph, v in forms.items()})
    added = pipeline._redact_known_identifiers([fr], registry, names_file, set(left_in))
    return added, a, fr


def _at(text, part):
    i = text.index(part)
    return i, i + len(part)


def test_a_value_left_in_inside_a_copy_gives_way_to_it():
    # The phone detector took the house number for a phone; the user left that "phone" in.
    from redact_local.detect import Kept
    from redact_local.pipeline import LEFT_IN

    text = "Mailing Address: _48213 FAKEROAD 12 E FAKERTON, WA\n"
    house = Kept(*_at(text, "48213"), "48213", "PHONE", LEFT_IN, "PhoneRecognizer")
    added, a, fr = _spread(text, {"ADDRESS-4": "48213 FAKEROAD"}, kept=[house], left_in={"PHONE-9"})
    assert added == 1
    assert [(s.placeholder, text[s.start:s.end]) for s in a.spans] == [("ADDRESS-4", "48213 FAKEROAD")]
    assert house not in a.kept and fr.left_in == 0


def test_a_value_left_in_across_the_edge_of_a_copy_still_blocks_it():
    from redact_local.detect import Kept
    from redact_local.pipeline import LEFT_IN

    text = "Mailing Address: 48213 FAKEROAD 12 E FAKERTON, WA\n"
    across = Kept(*_at(text, "FAKEROAD 12"), "FAKEROAD 12", "PERSON", LEFT_IN, "SpacyRecognizer")
    added, a, _fr = _spread(text, {"ADDRESS-4": "48213 FAKEROAD"}, kept=[across], left_in={"PERSON-7"})
    assert added == 0 and not a.spans and across in a.kept


def test_a_redaction_inside_a_copy_gives_way_but_one_that_is_the_copy_stays():
    from redact_local.detect import Span

    text = "Home: 48213 FAKEROAD, and again 48213 FAKEROAD.\n"
    first, second = _at(text, "48213 FAKEROAD"), (text.rindex("48213"), text.rindex("FAKEROAD") + 8)
    phone = Span(first[0], first[0] + 5, "PHONE", "PhoneRecognizer", "PHONE|48213", value="48213", placeholder="PHONE-9")
    same = Span(*second, "ADDRESS", "regex:street-address", "ADDRESS|x", value="48213 FAKEROAD", placeholder="ADDRESS-4")
    added, a, _fr = _spread(text, {"ADDRESS-4": "48213 FAKEROAD"}, spans=[phone, same])
    assert added == 1
    assert [(s.placeholder, s.detector, text[s.start:s.end]) for s in a.spans] == [
        ("ADDRESS-4", "known value (another copy)", "48213 FAKEROAD"),
        ("ADDRESS-4", "regex:street-address", "48213 FAKEROAD")]


def test_a_copy_glued_to_a_redaction_is_found_but_not_one_glued_to_a_word():
    # OCR ran a form's street, unit and city together; the run-together street is redacted.
    from redact_local.detect import Span

    text = "Street48213NFAKERST12B Fakeview\nAlso X12B Fakeview and 12B Fakevieworth.\n"
    street = Span(*_at(text, "48213NFAKERST"), "ADDRESS", "known value (another copy)", "KNOWN|ADDRESS-15",
                  value="48213NFAKERST", placeholder="ADDRESS-15")
    added, a, _fr = _spread(text, {"ADDRESS-40": "12B Fakeview"}, spans=[street])
    assert added == 1
    got = [(s.placeholder, text[s.start:s.end], s.start) for s in a.spans]
    assert got == [("ADDRESS-15", "48213NFAKERST", 6), ("ADDRESS-40", "12B Fakeview", 19)]


def test_a_long_identifier_broken_by_an_ocr_mark_is_still_a_copy():
    # OCR put a period inside a VIN on a title form; the VIN's names.txt line is active.
    text = "Vehicle 2018 FAKEMAKE\n1FAKE2345.6XY78901\nand again 1fake23456xy-78901, 1FAKE 23456XY78901.\n"
    added, a, _fr = _spread(text, {"VIN-2": "1FAKE23456XY78901"})
    assert added == 3
    assert [text[s.start:s.end] for s in a.spans] == ["1FAKE2345.6XY78901", "1fake23456xy-78901", "1FAKE 23456XY78901"]
    assert all(s.placeholder == "VIN-2" for s in a.spans)


def test_a_broken_copy_needs_every_character_on_one_line_and_short_values_stay_exact():
    from redact_local import patterns

    rx = patterns.known_value_regex("1FAKE23456XY78901", "VIN")
    assert not rx.search("1FAKE2345.6XY7890 ")            # a character short
    assert not rx.search("1FAKE2345\n6XY78901")            # not across a line
    assert not rx.search("1FAKE2345 - 6XY78901")           # one mark between two characters, not a phrase
    assert patterns.longest_word("1FAKE23456XY78901", "VIN") == ""   # a file without the whole run is still searched
    plate = patterns.known_value_regex("FAK3219", "PLATE")
    assert plate.search("plate FAK3219") and not plate.search("plate FAK.3219")    # short: exact
    word = patterns.known_value_regex("Fakertonworks", "VALUE")
    assert not word.search("Fakerton.works")               # no digits: a word, not an identifier


def test_a_run_redacts_a_broken_copy_and_check_finds_one_added_by_hand(tmp_path):
    m = tmp_path / "Matter 031"
    m.mkdir()
    (m / "a.txt").write_text("The title shows VIN: 1FAKE23456XY78901 for the van.\n", encoding="utf-8")
    (m / "b.txt").write_text("The lender's copy reads 1FAKE2345.6XY78901 instead.\n", encoding="utf-8")
    run(m)
    out = _out(m)
    assert "78901" not in out["a"] and "78901" not in out["b"]
    p = next((m / "redacted").rglob("b*.txt"))
    p.write_text(p.read_text(encoding="utf-8") + "\nAlso 1FAKE23456X,Y78901.\n", encoding="utf-8")
    known = [f for f in check.run_check(m, CONFIG).of("known") if (f.placeholder or "").startswith("VIN-")]
    assert known


def test_console_shows_the_count_only(tmp_path):
    m, _names_txt = _matter(tmp_path)
    proc = cli("run", str(m), "--config", str(CONFIG), cwd=tmp_path)
    console = proc.stdout + proc.stderr
    assert proc.returncode == 0, console
    assert_no_secrets(console)
    assert "another copy of an address, phone or other identifier" in proc.stdout
    summary = json.loads((m / "redacted" / "_summary.json").read_text(encoding="utf-8"))
    assert summary["redactions"]["other_copies"] >= 1
