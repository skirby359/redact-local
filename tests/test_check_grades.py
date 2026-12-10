"""The graded check (profile setting ``review``), the sources of junk "known values", and a
listed name misspelled beside a name redacted by the run itself. Synthetic data only: every
name, word and phrase here is invented.

Each noise shape below is something a check used to report as possible personal data: one
case per shape, which a focused review now leaves out or grades "probably nothing"; the same
text under the strict profile (full review) is reported as it always was.
"""

from __future__ import annotations

import json

import pytest
from conftest import CONFIG, assert_no_secrets, cli, outputs, run

from redact_local import autofix, check, publish
from redact_local.check import CheckResult, Finding, Hit
from redact_local.errors import SafeError

NAMES = "Quentin Fakerton => CLIENT\nMarisol Testwell => MANAGER\n"
LETTER = "Quentin Fakerton wrote to Marisol Testwell about the lease.\n"

# What the run would have left in the output, typed text first, then a page OCR read.
DROPPED = ("I'm", "I've", "What's", "October-November")
LOW = {
    "Misc": "the start of an ordinary word",
    "Transmision": "one letter off an ordinary word",
    "Quibblewicklegal": "ordinary or keep-list words run together",
    "Iwould": "a single word in OCR'd text",
    "Xqzvt": "a single word in OCR'd text",
}
NOISE = ("\n[CLIENT], I'm sorry for the delay.\n"
         "[CLIENT], I've sent the form.\n"
         "What's [CLIENT]'s plan for the week?\n"
         "October-November [CLIENT] paid twice.\n"
         "[CLIENT] Misc charges were added.\n"
         "[CLIENT] Transmision work was done.\n"
         "[CLIENT] Quibblewicklegal sent a letter.\n"
         "--- page 2 ---\n[OCR]\n"
         "[CLIENT],Iwould like a copy\n"
         "[CLIENT] Xqzvt 14\n")


def _matter(tmp_path, names_txt: str = NAMES, profile: str = "client", text: str = LETTER):
    m = tmp_path / "Matter 050"
    (m / "_redact").mkdir(parents=True)
    (m / "_redact" / "names.txt").write_text(names_txt, encoding="utf-8")
    (m / "_redact" / "keep.txt").write_text("Quibblewick Legal\n", encoding="utf-8")   # a business, kept
    (m / "letter.txt").write_text(text, encoding="utf-8")
    run(m, profile)
    return m


def _plant(m, text: str) -> None:
    """Add text to the output file, as if the run had left it there."""
    out = m / "redacted" / "letter.txt.txt"
    out.write_text(out.read_text(encoding="utf-8") + text, encoding="utf-8")


def _neighbours(res) -> dict[str, Finding]:
    return {f.value: f for f in res.of("neighbour")}


# ── The setting ────────────────────────────────────────────────────────────


def test_review_defaults_by_profile():
    from redact_local.config import load_profile

    assert load_profile("client", CONFIG).review == "focused"
    assert load_profile("strict", CONFIG).review == "full"            # voter data: nothing gets quieter
    assert load_profile("court-records", CONFIG).review == "full"


def test_a_profile_without_the_setting_is_full_and_a_wrong_value_is_refused(tmp_path):
    from redact_local.config import load_profile
    from redact_local.errors import UsageError

    (tmp_path / "profiles.toml").write_text('[profiles.plain]\ndescription = "x"\n[profiles.odd]\nreview = "quiet"\n',
                                            encoding="utf-8")
    assert load_profile("plain", tmp_path).review == "full"
    with pytest.raises(UsageError, match="'review'"):
        load_profile("odd", tmp_path)


# ── Noise shapes, focused review ───────────────────────────────────────────


def test_each_noise_shape_is_left_out_or_graded_probably_nothing(tmp_path):
    m = _matter(tmp_path)
    assert not check.run_check(m, CONFIG).findings
    _plant(m, NOISE)
    res = check.run_check(m, CONFIG)
    found = _neighbours(res)
    assert res.review == "focused"
    # Contractions after a greeting comma, a possessive of an ordinary word, a month range.
    assert not set(DROPPED) & set(found)
    # A cut-short word, a misspelled word, a kept business run together, OCR-glued words, OCR garble.
    assert set(found) == set(LOW)
    for value, rule in LOW.items():
        assert (found[value].grade, found[value].why) == ("low", rule), value
    # Nothing waits on them: no open finding (so exit code 0), all of them counted as low.
    assert res.open == [] and len(res.low) == len(LOW)
    data = json.loads(res.data.read_text(encoding="utf-8"))
    assert data["review"] == "focused"
    assert {f["value"]: (f["grade"], f["why"]) for f in data["findings"]} == {v: ("low", r) for v, r in LOW.items()}
    # The report: the eye section first, then one line a finding with its rule.
    report = res.report.read_text(encoding="utf-8")
    assert report.index("NEEDS YOUR EYE (0)") < report.index(f"PROBABLY NOTHING ({len(LOW)})")
    tail = report.split(f"PROBABLY NOTHING ({len(LOW)})", 1)[1].splitlines()
    assert len([ln for ln in tail if ln.strip()]) == len(LOW)
    for value, rule in LOW.items():
        line = next(ln for ln in tail if repr(value) in ln)
        assert line.startswith(found[value].id + " ") and rule in line and "beside [CLIENT]" in line


def test_a_word_close_to_a_listed_name_needs_the_eye_whatever_else_it_looks_like(tmp_path):
    m = _matter(tmp_path)
    # In OCR'd text, where a lone unknown word is otherwise "probably nothing"; beside another
    # person's placeholder; and as a possessive.
    _plant(m, "\n--- page 2 ---\n[OCR]\n[MANAGER] Fakertin 14\n[CLIENT] Testwel's copy\n")
    found = _neighbours(check.run_check(m, CONFIG))
    for value in ("Fakertin", "Testwel's"):
        assert (found[value].grade, found[value].why) == ("eye", "close to a listed name"), value


def test_a_word_no_rule_explains_needs_the_eye_and_holds_publish(tmp_path):
    m = _matter(tmp_path)
    names_txt = m / "_redact" / "names.txt"
    names_txt.write_text(names_txt.read_text(encoding="utf-8") + "\n", encoding="utf-8")   # the user's save
    run(m)
    _plant(m, "\n[CLIENT] Misc charges were added.\n")
    res = check.run_check(m, CONFIG)
    assert not res.open and len(res.low) == 1
    done = publish.publish(m, tmp_path / "Published")                  # a low finding doesn't hold it up
    assert done.findings_low == 1 and done.findings_reviewed == 0
    side = json.loads((tmp_path / "Published" / "redact-local.json").read_text(encoding="utf-8"))
    assert side["last_publish"]["check_review"] == "focused"
    assert side["last_publish"]["check_findings_probably_nothing"] == 1
    _plant(m, "\n[CLIENT], Zelphine signed too.\n")
    res = check.run_check(m, CONFIG)
    eye = _neighbours(res)["Zelphine"]
    assert eye.grade == "eye" and [f.id for f in res.open] == [eye.id] == ["F1"]    # the eye findings come first
    with pytest.raises(SafeError, match="1 finding"):
        publish.publish(m, tmp_path / "Published")
    # Every finding in full: the same check, widened from the command line.
    full = check.run_check(m, CONFIG, full_review=True)
    assert full.review == "full" and len(full.open) == 2 and not full.low
    with pytest.raises(SafeError, match="2 finding"):
        publish.publish(m, tmp_path / "Published")


def test_a_person_listed_by_one_name_only_keeps_eye_grade_neighbours(tmp_path):
    m = _matter(tmp_path, "Fakerton => CLIENT\nMarisol Testwell => MANAGER\n",
                text="Mr. Fakerton wrote to Marisol Testwell about the lease.\n")
    _plant(m, "\n[CLIENT] Misc charges were added.\n[MANAGER] Misc charges too.\n"
              "--- page 2 ---\n[OCR]\n[CLIENT] Xqzvt 14\n")
    res = check.run_check(m, CONFIG)
    assert res.one_name_lines == [1]
    by = {(f.placeholder, f.value): f for f in res.of("neighbour")}
    for value in ("Misc", "Xqzvt"):           # the word may be the half of the name nobody listed
        assert by[("CLIENT", value)].grade == "eye" and "one name only" in by[("CLIENT", value)].why
    assert by[("MANAGER", "Misc")].grade == "low"


def test_one_place_is_reported_once(tmp_path):
    m = _matter(tmp_path)
    # "Fakertn" is in the key as the client's spelling (an older run redacted it in a scan) and
    # sits beside the client's placeholder: a known value there, not also a neighbour.
    from redact_local.placeholders import Registry

    reg = Registry(m / "_redact" / "key.csv")
    reg.rows["CLIENT"]["Fakertn"] = "NAMES|CLIENT"
    reg.save()
    _plant(m, "\n[CLIENT] Fakertn called.\n")
    res = check.run_check(m, CONFIG)
    assert [f.value for f in res.of("known")] == ["Fakertn"] and not res.of("neighbour")
    assert res.of("known")[0].grade == "eye"
    full = check.run_check(m, CONFIG, full_review=True)                # as before: both
    assert full.of("known") and _neighbours(full)["Fakertn"].grade == "eye"


# ── Sources of junk "known values" ─────────────────────────────────────────


def _stale_phrase_row(m) -> None:
    """A key row an older run left: an ordinary phrase stored as the client's spelling."""
    from redact_local.placeholders import Registry

    reg = Registry(m / "_redact" / "key.csv")
    reg.rows["CLIENT"]["said hello"] = "NAMES|CLIENT"
    reg.save()


def test_a_stale_ordinary_phrase_key_row_yields_no_finding(tmp_path):
    m = _matter(tmp_path)
    _stale_phrase_row(m)
    _plant(m, "\nShe said hello twice. The clerk said hello as well.\n")
    res = check.run_check(m, CONFIG)
    assert not res.of("known") and not res.findings
    _plant(m, "\nSigned, Said Hello\n")                    # each word with a capital: still looked at
    assert [f.value for f in check.run_check(m, CONFIG).of("known")] == ["said hello"]


def _engine(tmp_path, body: str = NAMES):
    from redact_local import names
    from redact_local.config import load_common_words, load_keep_terms, load_profile
    from redact_local.detect import Engine

    p = tmp_path / "names.txt"
    p.write_text(body, encoding="utf-8")
    prof = load_profile("client", CONFIG)
    return Engine(prof, load_keep_terms(prof, CONFIG, None), load_common_words(CONFIG), names.parse(p))


def test_two_ordinary_words_are_a_split_name_only_exactly_and_with_a_capital(tmp_path):
    # "faker" and "ton" are both ordinary words; joined they are the listed surname.
    engine = _engine(tmp_path)
    text = "[OCR]\nthe faker ton of bricks arrived\nFaker ton signed below\nQuentin Fakert on paid\n"
    redacted = {text[s.start:s.end] for s in engine.analyze(text).spans}
    assert "faker ton" not in redacted and "Faker ton" in redacted
    assert "Fakert on" in redacted                           # a piece that is no word: matched as before


def test_ordinary_words_left_over_beside_a_name_are_not_redacted(tmp_path):
    from redact_local.detect import P_NAMES, P_PERSON, Analysis, Span, ident_for

    engine = _engine(tmp_path)
    for text, rest, taken in (("Quentin said hello to the clerk", "said hello", False),
                              ("Quentin Zelphine said so", "Zelphine", True)):
        end = text.index(rest) + len(rest)
        candidates = [Span(0, 7, "NAME", "names.txt (first)", "NAMES|CLIENT", fixed="CLIENT", priority=P_NAMES, kind="name"),
                      Span(0, end, "PERSON", "spaCy NER", ident_for("PERSON", text[:end]), priority=P_PERSON)]
        result = Analysis(text=text)
        engine._filter(text, candidates, result)
        assert (rest in {text[s.start:s.end] for s in result.spans}) is taken, text


def test_a_split_misspelling_is_redacted_but_not_stored_as_a_spelling(tmp_path):
    m = _matter(tmp_path, text="--- page 1 ---\n[OCR]\nPaid by Quentin Fakert on the first\n")
    out = "\n".join(outputs(m).values())
    assert "Fakert" not in out
    key = (m / "_redact" / "key.csv").read_text(encoding="utf-8")
    assert "Fakert on" not in key and "Quentin Fakerton" in key


# ── A listed name misspelled beside a name: redacted by the run ────────────


def test_a_misspelled_surname_beside_the_first_name_is_redacted_in_typed_text(tmp_path):
    m = _matter(tmp_path, text="Quentin Fakertn called Marisol Testwell about the lease.\n"
                               "Fakertn, Quentin signed it.\n")
    out = "\n".join(outputs(m).values())
    assert "Fakertn" not in out and out.count("[CLIENT] [CLIENT]") == 1 and "[CLIENT], [CLIENT]" in out
    summary = json.loads((m / "redacted" / "_summary.json").read_text(encoding="utf-8"))
    assert summary["redactions"]["misspellings"] == {"total": 2, "typed_text": 2}
    # Redacted, so nothing for check to find: not as a known value, not as a neighbour.
    res = check.run_check(m, CONFIG)
    assert not [f for f in res.findings if "akertn" in f.value]
    assert not res.of("known")


def test_the_word_beside_a_name_is_taken_only_when_it_is_close_to_a_listed_name(tmp_path):
    from redact_local.detect import BESIDE_MISSPELLING

    engine = _engine(tmp_path)
    text = ("Quentin Testwel and Marisol Fakertin met Quentin Zelphine. Quentin Will call. quentin fakertn\n"
            "Quentin Fakertonville is a place. Fakertn was there with Quentin.")
    taken = {text[s.start:s.end]: s for s in engine.analyze(text).spans if s.detector == BESIDE_MISSPELLING}
    # Whose name it is decides the placeholder, not whose name it stands beside. Left alone:
    # another name, an ordinary word, a word without a capital, a longer word that only starts
    # like the name, and a misspelling that is not beside a name.
    assert set(taken) == {"Testwel", "Fakertin"}
    assert taken["Testwel"].fixed == "MANAGER" and taken["Fakertin"].fixed == "CLIENT"


# ── The run's own fixes ────────────────────────────────────────────────────


def test_autofix_writes_no_line_for_a_low_finding(tmp_path):
    m = _matter(tmp_path)
    _plant(m, "\n[CLIENT] Misc charges were added.\n[CLIENT] Transmision work was done.\n")
    res = check.run_check(m, CONFIG)
    assert len(res.low) == 2 and not res.open
    names_txt = m / "_redact" / "names.txt"
    before = names_txt.read_text(encoding="utf-8")
    fix = autofix.apply(m, res)
    assert not fix.changed and fix.left_open == 0 and names_txt.read_text(encoding="utf-8") == before
    # In a full review the same findings are open, and written as they always were.
    full = check.run_check(m, CONFIG, full_review=True)
    assert autofix.apply(m, full).people == 2


def test_autofix_never_writes_ordinary_words_as_a_person(tmp_path):
    m = _matter(tmp_path, profile="strict")
    names_txt = m / "_redact" / "names.txt"
    before = names_txt.read_text(encoding="utf-8")
    hit = [Hit("letter.txt.txt", 3, "")]
    found = CheckResult(m, 1, [
        Finding("F1", "known", "CLIENT", category="NAME", value="said hello", hits=hit),    # ordinary words
        Finding("F2", "neighbour", "CLIENT", category="NAME", value="I'm", hits=hit),       # a contraction
        Finding("F3", "neighbour", "CLIENT", category="NAME", value="Zq", hits=hit),        # under three letters
        Finding("F4", "neighbour", "CLIENT", category="NAME", value="Quibblewicklegal", hits=hit),   # run together
    ], 0, m / "_redact" / "check.txt", m / "_redact" / "check.json", words=check.load_words(m, CONFIG))
    fix = autofix.apply(m, found)
    assert not fix.changed and fix.left_open == 4 and names_txt.read_text(encoding="utf-8") == before
    # A name is still written: one made of two ordinary words with capitals, and an unknown word.
    found.findings = [Finding("F1", "known", "CLIENT", category="NAME", value="Will Grant", hits=hit),
                      Finding("F2", "neighbour", "CLIENT", category="NAME", value="Zelphine", hits=hit)]
    fix = autofix.apply(m, found)
    assert (fix.spellings, fix.people, fix.left_open) == (1, 1, 0)


# ── Strict (voter data): unchanged ─────────────────────────────────────────


def test_strict_reports_every_shape_as_before(tmp_path):
    m = _matter(tmp_path, profile="strict")
    _stale_phrase_row(m)
    _plant(m, NOISE + "She said hello twice.\n")
    res = check.run_check(m, CONFIG)
    assert res.review == "full" and res.one_name_lines == []
    found = _neighbours(res)
    assert set(found) == set(DROPPED) | set(LOW)             # nothing left out
    assert [f.value for f in res.of("known")] == ["said hello"]
    assert all(f.grade == "eye" for f in res.findings) and not res.low
    assert len(res.open) == len(res.findings) == len(DROPPED) + len(LOW) + 1
    report = res.report.read_text(encoding="utf-8")
    assert "PROBABLY NOTHING" not in report and "NEEDS YOUR EYE" not in report
    assert all(f"value: {v!r}" in report for v in found)     # each in full
    data = json.loads(res.data.read_text(encoding="utf-8"))
    assert data["review"] == "full" and {f["grade"] for f in data["findings"]} == {"eye"}
    names_txt = m / "_redact" / "names.txt"
    names_txt.write_text(names_txt.read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(SafeError, match="neither fixed nor marked reviewed"):
        publish.publish(m, tmp_path / "Published")


# ── The console ────────────────────────────────────────────────────────────


def test_console_shows_the_grades_the_misspelling_count_and_the_time(tmp_path):
    m = tmp_path / "Matter 051"
    (m / "_redact").mkdir(parents=True)
    (m / "_redact" / "names.txt").write_text("Quentin Fakerton => CLIENT\nTestwell => MANAGER\n", encoding="utf-8")
    (m / "letter.txt").write_text("Quentin Fakertn wrote to Ms. Testwell about the lease.\n", encoding="utf-8")
    proc = cli("run", str(m), "--config", str(CONFIG), cwd=tmp_path)
    console = proc.stdout + proc.stderr
    assert proc.returncode == 0, console
    assert_no_secrets(console)
    assert "Misspellings of listed names redacted: 1 (1 in typed text)" in proc.stdout
    time_line = next(ln for ln in proc.stdout.splitlines() if ln.startswith("Time: "))
    for part in ("read ", "detect ", "copies ", "copies read back ", "check ", "1 round)"):
        assert part in time_line, time_line
    assert "Needs your eye: 0 findings in 0 files" in proc.stdout
    assert "Probably nothing: 0 findings" in proc.stdout
    assert "Listed by one name only: names.txt line 2." in proc.stdout
    # A low finding: counted and pointed at by id, exit code 0; with --full-review it is open.
    out = m / "redacted" / "letter.txt.txt"
    out.write_text(out.read_text(encoding="utf-8") + "\n[CLIENT] Misc charges were added.\n", encoding="utf-8")
    proc = cli("check", str(m), "--config", str(CONFIG), cwd=tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "Probably nothing: 1 finding " in proc.stdout and "F1: graded probably nothing (1 finding)" in proc.stdout
    full = cli("check", str(m), "--config", str(CONFIG), "--full-review", cwd=tmp_path)
    assert full.returncode == 5 and "Needs your eye" not in full.stdout and "1 open" in full.stdout
    assert_no_secrets(proc.stdout + proc.stderr + full.stdout + full.stderr)
