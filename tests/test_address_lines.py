"""An address keeps to its own lines: a page number, a letter's date or a recipient's name above
it is not taken for part of it. Every name and address here is made up."""

from __future__ import annotations

import json
import re
from contextlib import contextmanager

import pytest

from conftest import CONFIG, run

from redact_local import extract, ledger, patterns, pipeline
from redact_local.check import run_check

STREET = "1234 E. Fakewood Ave. Ste. 5-101"
BODY = "The parties met on the premises and agreed to go over the work again next week."


def found(text: str) -> list[str]:
    return [text[a:b] for a, b, *_ in patterns.addresses(text)]


def by_source(m) -> dict[str, str]:
    data = json.loads((m / "_redact" / "manifest.json").read_text(encoding="utf-8"))["sources"]
    return {k: (m / "redacted" / v["output"]).read_text(encoding="utf-8") for k, v in data.items()}


def empty_matter(tmp_path):
    m = tmp_path / "Matter 051"
    (m / "_redact").mkdir(parents=True)
    (m / "_redact" / "names.txt").write_text("# made up\n", encoding="utf-8")
    return m


@contextmanager
def earlier_version(monkeypatch):
    """Addresses as they were matched before they kept to their own lines."""
    with monkeypatch.context() as old:
        old.setattr(patterns, "address_start", lambda text, start, end: start)
        yield


def footer_pdf(path, pages: int = 3):
    import pymupdf

    d = pymupdf.open()
    for i in range(pages):
        page = d.new_page()
        page.insert_text((72, 90), BODY, fontsize=11)
        page.insert_text((300, 700), str(i + 1), fontsize=10)
        page.insert_text((72, 714), STREET, fontsize=9)
    d.save(path)
    d.close()


def letter(path, who: str, street: str, blanks: int = 1):
    import docx

    d = docx.Document()
    for line in ("December 3, 2026", *[""] * blanks, who, street, "Springfield, WA 99001", "", "Hello,", BODY):
        d.add_paragraph(line)
    d.save(path)


# ── The pattern ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("above", ["2\n", "2\n\n\n", "2 \n \n", "Page 2 of 14\n", "December 3, 2026\n\nZed Fakerton\n",
                                   "3 December 2026\nZed Fakerton\n", "12/3/2026\nZed Fakerton\n",
                                   "Springfield, WA 99001\nZed Fakerton\n", "WA 99001-4321\n\nZed Fakerton\n"])
def test_what_stood_above_an_address_is_not_part_of_it(above):
    assert STREET in found(f"{above}{STREET}\n")


@pytest.mark.parametrize("cut", range(1, 7))
def test_an_address_that_wraps_is_still_one_address(cut):
    words = "1234 N Fakewood Ave NE, Apt 5".split()
    whole = " ".join(words[:cut]) + "\n" + " ".join(words[cut:])
    assert found(f"She lives at {whole}, in Springfield.") == [whole]
    # The number above goes, the wrapped address stays whole.
    if cut > 2:
        assert found(f"7\n{whole}\n") == [whole]


def test_a_numbered_street_on_the_next_line_belongs_to_the_house_number():
    for whole in ("1234\n4th Ave S", "1234 SE\n82 Ave", "1234\nFakewood Ave"):
        assert found(f"at {whole} now") == [whole]


@pytest.mark.parametrize("line, number", [("555-0142",) * 2, ("471029",) * 2, ("47102",) * 2, ("12A",) * 2, ("Apt 7", "7"),
                                          ("card ending in 6411", "6411"), ("Lot 4", "4"),
                                          ("03/14/1988", "1988"), ("Tel 206 555 0142", "555 0142")])
def test_any_other_number_above_an_address_stays_covered(line, number):
    assert found(f"{line}\n{STREET}\n") == [f"{number}\n{STREET}"]


# ── A run ──────────────────────────────────────────────────────────────────

def test_a_footer_address_has_one_placeholder_and_the_page_numbers_stay(tmp_path):
    m = empty_matter(tmp_path)
    footer_pdf(m / "brief.pdf")
    run(m)
    out = by_source(m)["brief.pdf"]
    assert "Fakewood" not in out and out.count("[ADDRESS-1]") == 3 and "[ADDRESS-2]" not in out
    assert re.findall(r"(?m)^\d$", out) == ["1", "2", "3"]


@pytest.mark.parametrize("blanks", [0, 1, 3])
def test_a_recipient_has_a_placeholder_of_their_own(tmp_path, blanks):
    # The model misses some of these standing on their own above a street: nothing may show.
    people = ["Zed Fakerton", "Olu Mockade", "Sky Exampleton", "Ivy Placebo", "Rosa Falsetti", "April Fauxmont"]
    m = empty_matter(tmp_path)
    for n, who in enumerate(people):
        letter(m / f"note{n}.docx", who, f"{1200 + n} Fakewood Ave NE", blanks)
    run(m)
    for n, who in enumerate(people):
        out = by_source(m)[f"note{n}.docx"]
        assert not any(w in out for w in (*who.split(), "Fakewood")), n
        assert "December 3, 2026" in out and "[PERSON-" in out and "[ADDRESS-" in out


def test_every_name_in_a_list_of_addresses_is_redacted(tmp_path):
    m = empty_matter(tmp_path)
    people = ["Zed Fakerton", "Olu Mockade", "Sky Exampleton", "Ivy Placebo"]
    (m / "service list.txt").write_text("".join(
        f"{who}\n{1200 + n} Fakewood Ave NE\nSpringfield, WA 99001\n" for n, who in enumerate(people)), encoding="utf-8")
    run(m)
    out = by_source(m)["service list.txt"]
    assert not any(w in out for who in people[1:] for w in who.split()) and "Fakewood" not in out
    assert out.count("Springfield, WA 99001") == 4


def test_the_key_of_an_earlier_run_does_not_put_the_old_redaction_back(tmp_path, monkeypatch):
    m = empty_matter(tmp_path)
    footer_pdf(m / "brief.pdf")
    with earlier_version(monkeypatch):
        run(m)
    old = by_source(m)["brief.pdf"]
    assert len(set(re.findall(r"\[ADDRESS-\d+\]", old))) == 3
    run(m)
    out = by_source(m)["brief.pdf"]
    assert len(set(re.findall(r"\[ADDRESS-\d+\]", out))) == 1 and re.findall(r"(?m)^\d$", out) == ["1", "2", "3"]
    # The copy says what the text says.
    copy = extract.extract(next((m / "_redact" / pipeline.COPIES).rglob("*.pdf"))).text
    assert "Fakewood" not in copy and re.findall(r"(?m)^\d$", copy) == ["1", "2", "3"]
    # A draft written against the earlier output still restores.
    from redact_local.placeholders import load_restore_map

    restored = load_restore_map(m / "_redact" / "key.csv")
    assert all(STREET in restored[ph] for ph in re.findall(r"\[(ADDRESS-\d+)\]", old + out))


def test_a_zip_in_the_key_of_an_earlier_run_does_not_put_the_old_redaction_back(tmp_path, monkeypatch):
    m = empty_matter(tmp_path)
    (m / "list.txt").write_text("".join(f"Zed Fakerton\n{n} Fakewood Ave NE\nSpringfield, WA 99001\n" for n in (1201, 1202)),
                                encoding="utf-8")
    with earlier_version(monkeypatch):
        run(m)
    assert by_source(m)["list.txt"].count("WA 99001") == 1
    run(m)
    out = by_source(m)["list.txt"]
    assert out.count("Springfield, WA 99001") == 2 and "Fakerton" not in out and "Fakewood" not in out


# ── Files cleared before ───────────────────────────────────────────────────

def cleared_matter(tmp_path, monkeypatch):
    m = empty_matter(tmp_path)
    footer_pdf(m / "brief.pdf")
    letter(m / "note.docx", "Fakerton Jr.", "1201 Fakewood Ave NE")
    (m / "memo.txt").write_text(f"{BODY}\nMail goes to 1300 Fakewood Ave NE, Springfield.\n", encoding="utf-8")
    with earlier_version(monkeypatch):
        run(m)
        run_check(m, CONFIG)
        ledger.clear(m)
    assert set(ledger.overview(m / "_redact").states.values()) == {ledger.CLEARED}
    return m


def test_a_cleared_file_that_shows_such_a_number_again_stays_cleared_and_the_run_says_so(tmp_path, monkeypatch):
    m = cleared_matter(tmp_path, monkeypatch)
    run(m)
    view = ledger.overview(m / "_redact")
    assert set(view.states.values()) == {ledger.CLEARED}
    assert view.shows_numbers == {"brief.pdf", "note.docx"} and not view.shows_left
    assert "2026" in by_source(m)["note.docx"] and "Fakerton" not in by_source(m)["note.docx"]
    note = next(n for n in ledger.notes(view.counts()) if n.startswith("Addresses keep to their own lines"))
    assert "2 cleared files show a page number, a year or a ZIP" in note and "They stay cleared." in note
    states = run_check(m, CONFIG).file_states
    assert states["cleared"] == 3 and states["showing_numbers"] == 2
    # Cleared again, the note goes.
    assert ledger.clear(m).cleared_now == 2
    run(m)
    view = ledger.overview(m / "_redact")
    assert set(view.states.values()) == {ledger.CLEARED} and not view.shows_numbers


def test_a_cleared_file_that_shows_a_name_again_reopens(tmp_path, monkeypatch):
    m = cleared_matter(tmp_path, monkeypatch)
    record = json.loads((m / "_redact" / "cleared.json").read_text(encoding="utf-8"))["sources"]["note.docx"]
    run(m)
    now = json.loads((m / "_redact" / "manifest.json").read_text(encoding="utf-8"))["sources"]["note.docx"]
    assert ledger.state_of(record, now) == (ledger.CLEARED, False)
    text = extract.extract(m / "note.docx").text
    a = text.index("Fakerton")
    shown = {**now, "covered": ledger.subtract(now["covered"], [[a, a + len("Fakerton")]])}
    assert ledger.state_of(record, shown) == (ledger.LESS, False)
    # A record of a version that didn't write above_address: the file re-opens.
    assert ledger.state_of(record, {k: v for k, v in now.items() if k != "above_address"}) == (ledger.LESS, False)
