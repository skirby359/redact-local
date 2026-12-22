"""A PDF page that looks normal but whose fonts no longer say which letters their glyphs show (a
program saved it again and dropped the fonts' Unicode maps): its text layer is gibberish. Read by
OCR, like a scanned page. Synthetic documents only; everyone here is made up."""
from __future__ import annotations

import hashlib
import pickle

import pytest
from conftest import CLIENT, FONT_FILES, SSN, STAFF, outputs, run

from redact_local import copies, exhibit, extract, pipeline

LINES = [
    f"{CLIENT} bought the truck from the dealer on Friday.",
    f"{STAFF} signed the contract as the sales manager.",
    "The buyer paid the deposit and the dealer kept the title.",
    "The dealer never answered and the truck stayed in the shop.",
]


def typed_pdf(path, lines=LINES, broken=True, plain=()):
    """One typed page, no picture. ``broken``: the font's Unicode map is dropped, as some
    programs do when they save a PDF again. ``plain``: lines in a font that keeps its letters."""
    import pymupdf

    file = next((f for f in FONT_FILES if f.is_file()), None)
    if file is None:
        pytest.skip("no TrueType font to embed")
    doc = pymupdf.open()
    page = doc.new_page()
    for i, line in enumerate(lines):
        page.insert_text((60, 80 + 26 * i), line, fontname="F0", fontfile=str(file), fontsize=13)
    for i, line in enumerate(plain, len(lines)):
        page.insert_text((60, 80 + 26 * i), line, fontname="helv", fontsize=13)
    if lines:
        doc.subset_fonts()
    if broken:
        for xref, _ext, kind, *_rest in page.get_fonts():
            if kind == "Type0":
                doc.xref_set_key(xref, "ToUnicode", "null")
    doc.save(str(path), garbage=4)
    doc.close()
    return path


def seen(path) -> str:
    """What someone looking at the first page reads."""
    import pymupdf

    with pymupdf.open(path) as doc:
        return extract.ocr_array(extract._pixmap_to_rgb(doc[0].get_pixmap(dpi=300, alpha=False)))


def layer(path) -> str:
    import pymupdf

    with pymupdf.open(path) as doc:
        return doc[0].get_text("text")


# ── Reading ────────────────────────────────────────────────────────────────


def test_a_page_with_an_unreadable_layer_is_read_by_ocr(tmp_path):
    p = typed_pdf(tmp_path / "resaved.pdf")
    assert "Fakerton" not in layer(p) and len(layer(p).strip()) > extract.MIN_TEXT_CHARS and "Fakerton" in seen(p)
    ex = extract.extract(p)
    assert (ex.text_pages, ex.ocr_pages) == (0, 1) and "[OCR]" in ex.text
    assert "Fakerton" in ex.text and "Testwell" in ex.text
    assert [r.kind for r in ex.regions] == ["pdf-page"]
    assert any("can't be read" in n for n in ex.notes)


def test_the_same_page_with_its_letters_is_read_as_before(tmp_path):
    ex = extract.extract(typed_pdf(tmp_path / "good.pdf", broken=False))
    assert (ex.text_pages, ex.ocr_pages) == (1, 0) and "Fakerton" in ex.text and not ex.notes


def test_a_few_glyphs_with_no_letter_do_not_make_a_page_unreadable(tmp_path):
    # Bullets and tick boxes often have no letter: an ordinary page stays a text page.
    p = typed_pdf(tmp_path / "bullets.pdf", ["x x x x"], plain=LINES)
    ex = extract.extract(p)
    assert (ex.text_pages, ex.ocr_pages) == (1, 0) and "Fakerton" in ex.text


def test_a_partly_unreadable_page_is_read_whole_by_ocr(tmp_path):
    p = typed_pdf(tmp_path / "mixed.pdf", LINES[:1], plain=LINES[1:])
    assert "Fakerton" not in layer(p) and "Testwell" in layer(p)
    ex = extract.extract(p)
    assert ex.ocr_pages == 1 and "Fakerton" in ex.text and "Testwell" in ex.text


def test_ocr_that_reads_less_than_the_readable_part_does_not_replace_it(tmp_path, monkeypatch):
    p = typed_pdf(tmp_path / "mixed.pdf", LINES[:1], plain=LINES[1:])
    import numpy as np

    empty = extract.ocr_layout(np.full((60, 60, 3), 255, dtype="uint8"))
    monkeypatch.setattr(extract, "ocr_layout", lambda *_a, **_k: empty)
    ex = extract.extract(p)
    assert (ex.text_pages, ex.ocr_pages) == (1, 0) and "Testwell" in ex.text
    assert any("look at these pages yourself" in n for n in ex.notes)


# ── Redacting ──────────────────────────────────────────────────────────────


def test_names_on_it_are_redacted_in_the_text_and_not_shown_in_the_copy(matter):
    typed_pdf(matter / "resaved.pdf")
    run(matter)
    out = outputs(matter)["resaved.pdf.txt"]
    assert "[CLIENT]" in out and "[MANAGER]" in out and "Fakerton" not in out and "Testwell" not in out
    made = list((matter / "_redact" / "copies").rglob("*.pdf"))
    assert len(made) == 1, "the page is clean print, so its copy is kept"
    shown = seen(made[0])
    assert "truck" in shown and "Fakerton" not in shown and "Testwell" not in shown
    assert not layer(made[0]).strip()                          # a picture: the gibberish goes too


def test_an_exhibit_of_it_masks_the_number(matter):
    src = typed_pdf(matter / "form.pdf", [*LINES[:2], f"Social Security number {SSN} on file."])
    res = exhibit.make_exhibit(src)
    assert (res.ocr_pages, res.masked, res.still_readable) == (1, 1, 0)
    shown = seen(res.output).replace(" ", "")
    assert SSN[:6] not in shown and "Fakerton" in shown


# ── The cache: schema 7 ────────────────────────────────────────────────────


def test_schema_7_reads_only_such_pdfs_again(tmp_path, monkeypatch):
    assert extract.EXTRACT_SCHEMA == 7 and copies.COPY_SCHEMA == 2
    good, bad = typed_pdf(tmp_path / "good.pdf", broken=False), typed_pdf(tmp_path / "bad.pdf")
    note = tmp_path / "note.txt"
    note.write_text(f"{CLIENT} called about the truck.\n", encoding="utf-8")
    assert extract.same_as_schema_6(good) and extract.same_as_schema_6(note) and not extract.same_as_schema_6(bad)
    assert extract.same_as_schema(good, 1) and not any(extract.same_as_schema(bad, n) for n in range(1, 7))
    six = hashlib.sha256(f"extract schema 6; {extract.ocr_models_id()}".encode()).hexdigest()[:16]
    assert pipeline._earlier_fingerprints()[0] == (six, 6)
    cache = tmp_path / "cache"
    cache.mkdir()
    for p in (good, bad, note):
        with (cache / f"{hashlib.sha256(six.encode() + p.read_bytes()).hexdigest()}.pkl").open("wb") as fh:
            pickle.dump(extract.Extracted(text="read earlier", kind="old"), fh)
    calls, real = [], extract.extract
    monkeypatch.setattr(extract, "extract", lambda p: calls.append(p.name) or real(p))
    got = {p.name: pipeline._extract_cached(p, cache, pipeline._extractor_fingerprint(), set()).text
           for p in (good, bad, note)}
    assert calls == ["bad.pdf"] and got["good.pdf"] == got["note.txt"] == "read earlier" and "Fakerton" in got["bad.pdf"]
