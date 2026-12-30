"""A redacted copy must not show what the text output of the same file covers.

A copy searches the document again for each value the text redacted. What the text covers can be
one long stretch (a page number, blank lines and the address in the footer; the year of a
letter's date, the recipient's name and their street), a value glued to another, or a whole
page. The copy used to find none of these, keep them, and be counted as written. Synthetic
data only."""

from __future__ import annotations

import shutil

import pytest
from conftest import CONFIG, outputs, render_png, run

from redact_local import check, copies, extract, patterns, pipeline
from redact_local.detect import Analysis, Span

FOOTER = "1234 N. Fakewood Blvd. Ste. 5-678"
STREET = "1234 Fakewood Ave NE"
NAME = "Marisol Testwell"
# Another file of the matter, so that the footer, the street and the name are known values.
NOTE = f"The office is at {FOOTER} today. {NAME} lives at {STREET} now.\n"
CARD = ["Driver License", "Identification Card", "DOB 03/14/1988", "EXP 01/02/2030", "SEX F", "EYES BRN", "HGT 5-04",
        "Zorble Flaxon"]


def _matter(tmp_path, number: int, names_txt: str = ""):
    m = tmp_path / f"Matter {number:03}"
    (m / "_redact").mkdir(parents=True)
    if names_txt:
        (m / "_redact" / "names.txt").write_text(names_txt, encoding="utf-8")
    return m


def _copy(m, name: str):
    return m / "_redact" / pipeline.COPIES / name


def _copy_text(m, name: str) -> str:
    return extract.extract(_copy(m, name)).text


def _only_copy(m, suffix: str):
    return next(p for p in (m / "_redact" / pipeline.COPIES).rglob(f"*{suffix}"))


def _nothing_known_left(m) -> None:
    assert not check.run_check(m, CONFIG).of("known")


def _pages(path, *pages: list[tuple[float, float, str]]):
    import pymupdf

    doc = pymupdf.open()
    for lines in pages:
        page = doc.new_page()
        for x, y, text in lines:
            page.insert_text((x, y), text, fontsize=11)
    doc.save(str(path))
    doc.close()
    return path


def _letter(path, paragraphs, header: list[str] = (), footer: list[str] = ()):
    import docx

    d = docx.Document()
    for text in paragraphs:
        d.add_paragraph(text)
    for part, lines in ((d.sections[0].header, header), (d.sections[0].footer, footer)):
        for i, text in enumerate(lines):
            if i:
                part.add_paragraph(text)
            else:
                part.paragraphs[0].text = text
    d.save(str(path))
    return path


# ── One redaction that runs over lines ─────────────────────────────────────

@pytest.fixture(params=["own lines", "stretched"])
def stretched(request, monkeypatch) -> bool:
    """Addresses as they are matched now, and as they were matched before they kept to their
    own lines: a copy must cope with any redaction that runs over lines."""
    if request.param == "stretched":
        monkeypatch.setattr(patterns, "address_start", lambda text, start, end: start)
    return request.param == "stretched"


def test_pdf_footer_after_a_page_number_and_blank_lines(tmp_path, stretched):
    m = _matter(tmp_path, 1)
    (m / "note.txt").write_text(NOTE, encoding="utf-8")
    body = "This page talks about the lease and the notice that was sent."
    _pages(m / "brief.pdf", *([(72, 72, body), (300, 700, f"{n} "), (300, 714, " "), (300, 728, " "), (72, 742, FOOTER)]
                              for n in (12, 13, 14)))
    result = run(m)
    assert "Fakewood" not in outputs(m)["brief.pdf.txt"]
    assert result.summary["copies"]["written"] == 1
    text = _copy_text(m, "brief.pdf")
    assert "Fakewood" not in text and "5-678" not in text and text.count(body) == 3
    _nothing_known_left(m)


@pytest.mark.parametrize("blanks", [0, 2, 4])
def test_word_letterhead_from_the_year_to_the_street(tmp_path, blanks, stretched):
    """With no blank paragraphs or two, the copy was withheld; with four, it was kept with the
    name and the street in it."""
    m = _matter(tmp_path, 2)
    (m / "note.txt").write_text(NOTE, encoding="utf-8")
    _letter(m / "letter.docx", ["December 30, 2026", *[""] * blanks, NAME, STREET, "Seattle, WA 98105",
                                "Dear Tenant: the lease ended."])
    result = run(m)
    assert result.summary["copies"]["written"] == 1 and result.summary["copies"]["withheld"] == 0
    text = _copy_text(m, "letter.docx")
    assert "Testwell" not in text and "Fakewood" not in text
    assert ("December 30, [ADDRESS-" if stretched else "December 30, 2026") in text
    assert "Seattle, WA 98105" in text and "the lease ended" in text
    _nothing_known_left(m)


def test_word_values_that_run_from_one_part_into_the_next(tmp_path, stretched):
    """The body ends with a number and the footer starts with the street; the header ends with
    one and the body starts with the street."""
    m = _matter(tmp_path, 3)
    (m / "note.txt").write_text(NOTE, encoding="utf-8")
    _letter(m / "ends.docx", ["The lease ended in 2026"], footer=["", "", FOOTER])
    _letter(m / "starts.docx", [STREET, "The lease ended."], header=["File 2026", "", "", ""])
    result = run(m)
    assert result.summary["copies"]["written"] == 2
    for name in ("ends.docx", "starts.docx"):
        text = _copy_text(m, name)
        assert "Fakewood" not in text and "The lease ended" in text and "[ADDRESS-" in text
    _nothing_known_left(m)


def test_word_text_box_and_its_fallback_copy(tmp_path):
    """Word writes a text box twice: the drawing and, for older programs, a Fallback copy that
    extraction doesn't read. Both lose the value."""
    import docx
    from docfixtures import docx_xml
    from docx.oxml import parse_xml

    m = _matter(tmp_path, 4)
    (m / "note.txt").write_text(NOTE, encoding="utf-8")
    d = docx.Document()
    d.add_paragraph("The notice was sent.")
    box = "".join(f"<w:p><w:r><w:t>{t}</w:t></w:r></w:p>" for t in ("Sent in 2026", "", "", "", "", NAME, STREET))
    ns = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
          'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" xmlns:v="urn:schemas-microsoft-com:vml"')
    shape = f"<w:pict><v:shape><v:textbox><w:txbxContent>{box}</w:txbxContent></v:textbox></v:shape></w:pict>"
    d.add_paragraph()._p.append(parse_xml(
        f'<w:r {ns}><mc:AlternateContent><mc:Choice Requires="wps">{shape}</mc:Choice>'
        f'<mc:Fallback>{shape}</mc:Fallback></mc:AlternateContent></w:r>'))
    d.save(str(m / "box.docx"))
    assert run(m).summary["copies"]["written"] == 1
    xml = docx_xml(_copy(m, "box.docx"))
    assert "Testwell" not in xml and "Fakewood" not in xml and xml.count("Sent in [ADDRESS-") == 2


# ── The matcher ────────────────────────────────────────────────────────────


def _analysis(text: str, *values: tuple[str, str, str]) -> Analysis:
    spans = []
    for value, ph, cat in values:
        i = text.index(value)
        spans.append(Span(i, i + len(value), cat, "test", f"T|{ph}", placeholder=ph, value=value))
    return Analysis(text, spans=spans)


def _hidden(matcher, text: str) -> str:
    for a, b, ph in reversed(matcher.find_raw(text)):
        text = f"{text[:a]}[{ph}]{text[b:]}"
    return text


@pytest.mark.parametrize(("text", "values", "expected"), [
    ("2026\n\n\n\n\nMarisol Testwell\n1234 Fakewood Ave NE\nSeattle",
     [("2026\n\n\n\n\nMarisol Testwell\n1234 Fakewood Ave NE", "ADDRESS-1", "ADDRESS")], "[ADDRESS-1]\nSeattle"),
    ("Tenant Marisol __________ Testwell signed", [("Marisol __________ Testwell", "PERSON-1", "PERSON")],
     "Tenant [PERSON-1] signed"),
    # Two values with nothing between them, and one inside a longer word.
    ("at 1234NFAKERST12B Fakeview today", [("1234NFAKERST", "ADDRESS-1", "ADDRESS"), ("12B Fakeview", "ADDRESS-2", "ADDRESS")],
     "at [ADDRESS-1][ADDRESS-2] today"),
    ("DearMarisolTestwellHello", [("MarisolTestwell", "PERSON-1", "PERSON")], "Dear[PERSON-1]Hello"),
    # A number written with a dash or a word that phone numbers don't usually have in them.
    ("call 206\u2013555\u20130142 now", [("206\u2013555\u20130142", "PHONE-1", "PHONE")], "call [PHONE-1] now"),
    ("call 206-555-0142 ext. 77 now", [("206-555-0142 ext. 77", "PHONE-1", "PHONE")], "call [PHONE-1] now"),
])
def test_a_value_is_found_as_the_text_had_it(text, values, expected):
    matcher = copies.matcher_for(_analysis(text, *values))
    assert matcher.unfound() == len(values)
    assert _hidden(matcher, text) == expected
    assert matcher.unfound() == 0


def test_a_value_glued_to_a_word_is_looked_for_inside_words_only_there():
    matcher = copies.matcher_for(_analysis("room 77Fakerton5 is open", ("Fakerton", "PERSON-1", "PERSON")))
    assert _hidden(matcher, "77Fakerton5 and Fakertonville") == "77[PERSON-1]5 and Fakertonville"


def test_a_value_at_the_start_or_end_of_a_line_is_not_glued():
    """The last word of the line above is not part of it: the copy sets lines apart its own way."""
    matcher = copies.matcher_for(_analysis("call me back\nMarisol Testwell\nsoon", (NAME, "PERSON-1", "PERSON")))
    assert _hidden(matcher, f"From: {NAME}, again") == "From: [PERSON-1], again" and matcher.unfound() == 0


def test_no_part_of_two_overlapping_values_is_left():
    matcher = copies.Matcher([("12 1234 N. Fakewood Blvd", "ADDRESS-1", "ADDRESS"), (FOOTER, "ADDRESS-2", "ADDRESS")])
    assert _hidden(matcher, f"12\n{FOOTER}\nnext") == "[ADDRESS-1]\nnext"


def test_an_ordinary_word_the_text_hid_in_lower_case_is_not_missed():
    matcher = copies.matcher_for(_analysis("he will call", ("will", "PERSON-1", "PERSON")), {"will"})
    assert _hidden(matcher, "he will call") == "he will call" and matcher.unfound() == 0


# ── Known values ───────────────────────────────────────────────────────────


def _field_docx(path, visible: str, link: str):
    import docx
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls

    d = docx.Document()
    p = d.add_paragraph(visible)
    p._p.append(parse_xml(f'<w:r {nsdecls("w")}><w:instrText xml:space="preserve"> HYPERLINK "mailto:{link}" </w:instrText></w:r>'))
    d.save(str(path))
    return path


def test_a_known_value_only_a_field_code_holds_is_taken_out(tmp_path):
    """Extraction doesn't read field codes, so nothing in this file's text says there is a value.
    Listing one later remakes the copies of the files that hold it, and no others."""
    from docfixtures import docx_xml

    m = _matter(tmp_path, 5, f"{NAME} => TENANT\n")
    _field_docx(m / "field.docx", "Write to us about the lease.", "zorble@example.org")
    _letter(m / "other.docx", [f"{NAME} wrote about the lease."])
    run(m)
    names_txt = m / "_redact" / "names.txt"
    assert "zorble@example.org" in docx_xml(_copy(m, "field.docx"))       # nobody has listed it yet
    names_txt.write_text(names_txt.read_text(encoding="utf-8") + "zorble@example.org => OFFICE\n", encoding="utf-8")
    result = run(m)
    assert "zorble" not in docx_xml(_copy(m, "field.docx"))
    assert result.reuse["rewritten"] == {"field.docx"} and result.reuse["kept"] == {"other.docx"}
    assert run(m).reuse["kept"] == {"field.docx", "other.docx"}


def test_a_known_value_the_text_output_shows_stays_in_the_copy(tmp_path):
    """A case name in a protected citation: the text output keeps it, so the copy does, and is
    not withheld for it."""
    m = _matter(tmp_path, 6, "Marisol Testwell | Testwell => TENANT\n")
    cite = "See State v. Testwell, 123 Wn.2d 456, 460 (1994)."
    _letter(m / "brief.docx", [cite, "The lease ended."])
    result = run(m, "court-records")
    assert "State v. Testwell" in "\n".join(outputs(m).values())
    assert result.summary["copies"]["written"] == 1 and cite in _copy_text(m, "brief.docx")


def test_a_value_left_in_stays_in_the_copy(tmp_path):
    m = _matter(tmp_path, 7)
    (m / "note.txt").write_text(NOTE, encoding="utf-8")
    _letter(m / "letter.docx", [f"The office is at {FOOTER} today."])
    run(m)
    names_txt = m / "_redact" / "names.txt"
    lines = names_txt.read_text(encoding="utf-8").splitlines()
    names_txt.write_text("\n".join(f"# {ln}" if "5-678" in ln and not ln.startswith("#") else ln for ln in lines) + "\n",
                         encoding="utf-8")
    run(m)
    assert FOOTER in outputs(m)["letter.docx.txt"] and FOOTER in _copy_text(m, "letter.docx")
    _nothing_known_left(m)


def test_a_copy_is_made_against_the_list_check_uses(tmp_path):
    """The values handed to the copies are the ones check would report."""
    from redact_local import config, detect
    from redact_local.placeholders import Registry

    m = _matter(tmp_path, 8, f"{NAME} | Will => TENANT\nZorble => KEEP\n# Quentin Fakerton =>\n")
    (m / "note.txt").write_text(NOTE, encoding="utf-8")
    run(m, "strict")
    names_txt = m / "_redact" / "names.txt"
    words = check._Words(detect.english_words(detect._analyzer("en_core_web_lg"), "en_core_web_lg"),
                         config.load_common_words(CONFIG), ["Zorble"], focused=True)
    known = {k.value: k for k in check.known_values(names_txt, Registry(m / "_redact" / "key.csv"), words, set())}
    assert {NAME, FOOTER, STREET, "Quentin Fakerton"} <= set(known) and "Zorble" not in known and "Will" not in known
    assert known[NAME].placeholder == "TENANT" and known[NAME].shown_in("marisol testwell", "marisol testwell")


# ── A value found nowhere ──────────────────────────────────────────────────


def test_a_copy_is_withheld_when_a_value_was_found_nowhere(tmp_path):
    """Whatever the reason the text output covers something the document's own text doesn't
    seem to hold, the copy can't be vouched for."""
    src = _letter(tmp_path / "a.docx", ["The lease ended."])
    ex = extract.extract(src)
    analysis = _analysis("The lease ended.\nMarisol Testwell", (NAME, "PERSON-1", "PERSON"))
    result = copies.make_copy(src, tmp_path / "out.docx", ex, analysis)
    assert (result.status, result.withheld_kind, result.residue) == ("withheld", "readable", 1)
    assert "could not be found in the original" in result.reason and not (tmp_path / "out.docx").exists()


def test_a_value_only_a_file_attached_to_a_pdf_holds_does_not_withhold_the_copy(tmp_path):
    import pymupdf

    m = _matter(tmp_path, 9)
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "The cover page of the file about the lease.", fontsize=11)
    doc.embfile_add("note", NOTE.encode(), filename="note.txt")
    doc.save(str(m / "cover.pdf"))
    doc.close()
    result = run(m)
    assert "Fakewood" not in outputs(m)["cover.pdf.txt"] and "attached file 1" in outputs(m)["cover.pdf.txt"]
    assert result.summary["copies"]["written"] == 1
    with pymupdf.open(_copy(m, "cover.pdf")) as copy:
        assert copy.embfile_count() == 0


# ── Pages blanked whole ────────────────────────────────────────────────────


def _scan_pdf(path, tmp_path, lines):
    import pymupdf
    from PIL import Image

    scan = render_png(tmp_path / "scan.png", lines, size=48)
    with Image.open(scan) as img:
        w, h = img.size
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "The first page is an ordinary letter about the lease.", fontsize=11)
    page = doc.new_page(width=w * 72 / 300, height=h * 72 / 300)
    page.insert_image(page.rect, filename=str(scan))
    doc.save(str(path))
    doc.close()
    return path


def test_an_identity_document_is_left_out_of_the_copy(tmp_path):
    import pymupdf

    m = _matter(tmp_path, 10)
    _scan_pdf(m / "loan.pdf", tmp_path, CARD)
    render_png(m / "card.png", CARD, size=48)
    result = run(m)
    assert all(f"[{pipeline.ID_PAGE_PH}]" in t for t in outputs(m).values())
    assert result.summary["copies"]["written"] == 2
    with pymupdf.open(_copy(m, "loan.pdf")) as doc:
        assert doc.page_count == 2 and "ordinary letter" in doc[0].get_text()
        assert doc[1].get_text().startswith(f"[{pipeline.ID_PAGE_PH}]") and not doc[1].get_images()
    for name in ("loan.pdf", "card.png"):
        text = _copy_text(m, name).upper()
        assert not any(w in text for w in ("ZORBLE", "FLAXON", "BRN", "1988"))


def test_a_listed_page_is_left_out_of_the_copy(tmp_path):
    """A ruled blank in the page used to keep its text from being found."""
    m = _matter(tmp_path, 11, "Quentin Fakerton => CLIENT\nPAGES 2: loan\n")
    _pages(m / "loan.pdf", [(72, 72, "Page one is ordinary text about the lease.")],
           [(72, 72, "The secret ledger ________________ balance of the loan.")],
           [(72, 72, "Page three is ordinary text about the lease.")])
    assert run(m).summary["copies"]["written"] == 1
    text = _copy_text(m, "loan.pdf")
    assert "ledger" not in text and "Page one" in text and "Page three" in text and f"[{pipeline.LISTED_PAGE_PH}]" in text


def test_no_copy_when_the_blanked_page_cannot_be_told_apart(tmp_path):
    """The document's own text holds a line like the page marker (a printed output of this tool)."""
    m = _matter(tmp_path, 12, "Quentin Fakerton => CLIENT\nPAGES 2: loan\n")
    _pages(m / "loan.pdf", [(72, 72, "Page one is ordinary text about the lease."), (72, 100, "--- page 2 ---"),
                            (72, 120, "Something printed earlier.")],
           [(72, 72, "The secret ledger of the loan, page two of the file.")])
    result = run(m)
    assert result.summary["copies"]["not_made"] == 1 and not _copy(m, "loan.pdf").exists()


def test_a_run_makes_an_older_copy_again(tmp_path, monkeypatch):
    """Copies an earlier version made can hold what this one takes out: a rerun replaces them."""
    m = _matter(tmp_path, 13)
    _letter(m / "letter.docx", ["The lease ended."])
    monkeypatch.setattr(copies, "COPY_SCHEMA", 2)
    run(m)
    monkeypatch.undo()
    assert copies.COPY_SCHEMA >= 3 and run(m).reuse["rewritten"] == {"letter.docx"}
    shutil.rmtree(m)
