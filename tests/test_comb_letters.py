"""A PDF text layer that spells words one letter at a time: letters typed into a form's boxes
(a comb field), or drawn with wide gaps. MuPDF puts a space between every two letters and may
start a new line at a wide one, so "Quentin" comes out as "Q u e n t i n". Neither names.txt nor
the model matches that, and with no picture on the page there is no OCR to fall back on.
Synthetic documents only; everyone here is made up."""
from __future__ import annotations

import re

from conftest import CLIENT, STAFF, run

from redact_local import extract

# What a reader would get by closing up the letters: every name in it, lower case, no spaces.
SECRET_LETTERS = ("quentin", "fakerton", "marisol", "testwell", "fakewood")

FIELDS = [
    CLIENT.upper(),
    "1234 FAKEWOOD AVE NE",
    "SEATTLE WA 98105",
    STAFF.upper(),
    "2019 FORD F150 PICKUP",
    "PAID IN FULL",
]


def comb_pdf(path, fields=FIELDS, pitch=16.0, size=11, boxes=True, labels=()):
    """One page of form fields, each letter in its own box ``pitch`` points wide (a comb field:
    an empty box between words), drawn one character at a time as a flattened form does.
    ``labels``: ordinary printed text, one line above each field."""
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    font = pymupdf.Font("helv")
    y = 80
    for n, field in enumerate(fields):
        if n < len(labels):
            page.insert_text((60, y), labels[n], fontname="helv", fontsize=9)
            y += 16
        for k, ch in enumerate(field):
            x = 60 + k * pitch
            if boxes:
                page.draw_rect(pymupdf.Rect(x, y - size, x + pitch, y + 4), color=(0, 0, 0), width=0.5)
            if ch != " ":
                w = font.text_length(ch, fontsize=size)
                page.insert_text((x + (pitch - w) / 2, y), ch, fontname="helv", fontsize=size)
        y += 40
    doc.save(str(path))
    doc.close()
    return path


def spaced_pdf(path, lines, gap=4.0, size=11):
    """Ordinary sentences drawn one letter at a time with ``gap`` points between letters (and
    a space's width plus two gaps between words), as letter-spaced text is."""
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    font = pymupdf.Font("helv")
    y = 90
    for line in lines:
        x = 60.0
        for word in line.split(" "):
            for ch in word:
                page.insert_text((x, y), ch, fontname="helv", fontsize=size)
                x += font.text_length(ch, fontsize=size) + gap
            x += font.text_length(" ", fontsize=size) + gap
        y += 30
    doc.save(str(path))
    doc.close()
    return path


def closed_up(text: str) -> str:
    """The text with every space and line break taken out, as a reader closes up spaced letters."""
    return re.sub(r"\s+", "", text).casefold()


def test_the_layer_spells_the_name_letter_by_letter(tmp_path):
    # The premise: MuPDF's own reading of such a page has no whole name in it.
    import pymupdf

    p = comb_pdf(tmp_path / "form.pdf")
    with pymupdf.open(p) as doc:
        layer = doc[0].get_text("text")
    words = extract._LETTERS.findall(layer)
    assert sum(len(w) == 1 for w in words) / len(words) >= 0.9
    assert "FAKERTON" not in layer and "fakerton" in closed_up(layer)


def test_letters_in_a_form_s_boxes_are_read_as_words(tmp_path):
    ex = extract.extract(comb_pdf(tmp_path / "form.pdf"))
    assert (ex.text_pages, ex.ocr_pages) == (1, 0)
    for field in FIELDS:
        assert field in ex.text


def test_letter_spaced_sentences_are_read_as_words(tmp_path):
    lines = [f"{CLIENT} bought the truck.", f"{STAFF} signed on 03/14/2024."]
    ex = extract.extract(spaced_pdf(tmp_path / "spaced.pdf", lines))
    for line in lines:
        assert line in ex.text


def test_a_name_spelled_out_in_boxes_is_redacted_in_the_output_and_the_copy(matter):
    import pymupdf

    comb_pdf(matter / "title application.pdf")
    run(matter)
    out = (matter / "redacted" / "title application.pdf.txt").read_text(encoding="utf-8")
    assert "[CLIENT]" in out
    for secret in SECRET_LETTERS:
        assert secret not in closed_up(out)
    copy = matter / "_redact" / "copies" / "title application.pdf"
    assert copy.is_file()                                   # made, not withheld
    with pymupdf.open(copy) as doc:
        layer = doc[0].get_text("text")
    back = extract.extract(copy).text
    for secret in SECRET_LETTERS:
        assert secret not in closed_up(layer) and secret not in closed_up(back)
    assert "SEATTLE" in back and "PAID IN FULL" in back         # the rest is still there


def test_a_name_spelled_out_on_a_form_with_printed_labels_is_redacted(matter):
    # Ordinary labels keep most of the page's words long: each spelled-out field is caught on its own.
    labels = ["Name of the registered owner as shown on the title", "Street address of the owner",
              "City, state and ZIP code of the owner", "Name of the dealer's sales manager",
              "Year, make and model of the vehicle", "Status of the loan on the vehicle"]
    comb_pdf(matter / "form.pdf", labels=labels)
    run(matter)
    out = (matter / "redacted" / "form.pdf.txt").read_text(encoding="utf-8")
    assert "[CLIENT]" in out and "registered owner" in out
    for secret in SECRET_LETTERS:
        assert secret not in closed_up(out)


def ordinary_pdf(path):
    """A page of ordinary text with one-letter words, short runs of them and a table of single
    digits in columns: nothing in it is spelled out."""
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    lines = [f"Letter to {CLIENT} about the lease. I asked if a deposit was paid.",
             "Plan B covers units A and C. Exhibit A, page 2 of 5, row x 2.",
             "Initials: Q. R. Fakerton signed, and so did J R Testwell."]
    for i, line in enumerate(lines):
        page.insert_text((60, 80 + 20 * i), line, fontsize=11)
    for col, digit in enumerate("12345"):
        page.insert_text((60 + 60 * col, 160), digit, fontsize=11)   # a rating scale, columns 60 pt apart
    doc.save(str(path))
    doc.close()
    return path


def test_ordinary_pages_read_exactly_as_before(tmp_path):
    import pymupdf

    from conftest import make_pdf

    flags = pymupdf.TEXTFLAGS_TEXT & ~pymupdf.TEXT_PRESERVE_LIGATURES
    for p in (ordinary_pdf(tmp_path / "a.pdf"), make_pdf(tmp_path / "b.pdf", tmp_path)):
        with pymupdf.open(p) as doc:
            for page in doc:
                text = page.get_text("text", flags=flags)
                assert extract.spelled_text(page, flags, text) == text
                chars, changed = extract.layer_chars(page, flags)
                assert changed == 0 and "".join(c.c for c in chars) == text
        assert extract.same_as_schema(p, 2)
    assert not extract.same_as_schema(comb_pdf(tmp_path / "c.pdf"), 2)


def test_a_schema_2_cache_entry_is_taken_over_unless_schema_3_reads_the_file_differently(tmp_path, monkeypatch):
    import hashlib
    import pickle

    from redact_local import pipeline

    two = hashlib.sha256(f"extract schema 2; {extract.ocr_models_id()}".encode()).hexdigest()[:16]
    assert pipeline._earlier_fingerprints()[0] == (two, 2)
    cache = tmp_path / "cache"
    cache.mkdir()
    note = tmp_path / "note.txt"
    note.write_text(f"{CLIENT} called about the truck.\n", encoding="utf-8")
    files = (note, ordinary_pdf(tmp_path / "letter.pdf"), comb_pdf(tmp_path / "form.pdf"))
    for p in files:
        ex = extract.Extracted(text="read under schema 2", kind="old")
        with (cache / f"{hashlib.sha256(two.encode() + p.read_bytes()).hexdigest()}.pkl").open("wb") as fh:
            pickle.dump(ex, fh)
    calls = []
    real = extract.extract
    monkeypatch.setattr(extract, "extract", lambda p: calls.append(p.name) or real(p))
    got = {p.name: pipeline._extract_cached(p, cache, pipeline._extractor_fingerprint(), set()).text for p in files}
    assert calls == ["form.pdf"]                                         # only that one is read again
    assert got["note.txt"] == got["letter.pdf"] == "read under schema 2" and CLIENT.upper() in got["form.pdf"]


def test_an_exhibit_finds_an_ssn_typed_into_boxes(matter):
    from conftest import SSN

    from redact_local import exhibit

    src = comb_pdf(matter / "application.pdf", fields=[CLIENT.upper(), SSN, "PAID IN FULL"])
    res = exhibit.make_exhibit(src)
    assert (res.masked, res.still_readable) == (1, 0)
    back = extract.extract(res.output).text
    assert "6012" in back and SSN[:6] not in back and CLIENT.upper() in back    # last four and names stay


def test_other_ways_of_spelling_a_name_out(tmp_path):
    import pymupdf

    font = pymupdf.Font("helv")

    def left_in_boxes(page):            # each letter at the left of its box, not centred
        for k, ch in enumerate(CLIENT.upper()):
            if ch != " ":
                page.insert_text((41 + 16 * k, 100), ch, fontname="helv", fontsize=11)

    def courier(page):                  # a space between letters, two between words
        page.insert_text((40, 100), "  ".join(" ".join(w) for w in CLIENT.split()), fontname="cour", fontsize=11)

    def hidden_spaces(page):            # each letter followed by a space the next one is drawn over
        x = 40.0
        for word in CLIENT.split():
            for ch in word:
                page.insert_text((x, 100), ch + " ", fontname="helv", fontsize=11)
                x += font.text_length(ch, fontsize=11)
            x += font.text_length(" ", fontsize=11)

    flags = pymupdf.TEXTFLAGS_TEXT & ~pymupdf.TEXT_PRESERVE_LIGATURES
    for draw, name in ((left_in_boxes, CLIENT.upper()), (courier, CLIENT), (hidden_spaces, CLIENT)):
        with pymupdf.open() as doc:
            page = doc.new_page()
            draw(page)
            text = page.get_text("text", flags=flags)
            assert name not in text and name in extract.spelled_text(page, flags, text), draw.__name__
