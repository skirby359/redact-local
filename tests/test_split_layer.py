"""A PDF page whose text layer is split into scraps the page doesn't show ("Qu en ti n", printed
as "Quentin"), over a full-page picture: read once, by OCR, like a scanned page, and its
redacted copy is a picture. Synthetic documents only; everyone here is made up."""
from __future__ import annotations

import hashlib
import pickle

from conftest import CLIENT, SSN, STAFF, run

from redact_local import extract, pipeline

LINES = [
    f"{CLIENT} bought the truck from the dealer on Friday.",
    f"{STAFF} signed the contract as the sales manager.",
    "The buyer paid the deposit and the dealer kept the title.",
    f"{CLIENT} asked for the refund many times by letter.",
    "The dealer never answered and the truck stayed in the shop.",
]


def split_pdf(path, tmp_path, split=True, picture=True, lines=LINES):
    """One page of ``lines`` in Helvetica. ``split``: each word is written in two-letter pieces,
    each but the last followed by a real space the next piece is drawn over, so the page shows
    whole words and the text layer reads "Qu en ti n". ``picture``: a plain picture fills the
    page under the text."""
    import pymupdf
    from PIL import Image

    doc = pymupdf.open()
    page = doc.new_page()
    if picture:
        bg = tmp_path / "background.png"
        Image.new("RGB", (612, 792), (250, 248, 240)).save(bg)
        page.insert_image(page.rect, filename=str(bg), keep_proportion=False)
    font, size, y = pymupdf.Font("helv"), 14, 90
    for line in lines:
        x = 60
        for word in line.split(" "):
            pieces = [word[k:k + 2] for k in range(0, len(word), 2)] if split else [word]
            for k, piece in enumerate(pieces):
                page.insert_text((x, y), piece if k == len(pieces) - 1 else piece + " ", fontname="helv", fontsize=size)
                x += font.text_length(piece, fontsize=size)
            x += font.text_length(" ", fontsize=size)
        y += 30
    doc.save(str(path))
    doc.close()
    return path


def test_a_split_layer_over_a_full_page_picture_is_read_once_by_ocr(tmp_path):
    p = split_pdf(tmp_path / "split.pdf", tmp_path)
    ex = extract.extract(p)
    assert (ex.text_pages, ex.ocr_pages, ex.ocr_regions) == (0, 1, 0)
    assert "[OCR]" in ex.text and "[text in embedded image]" not in ex.text
    assert "Fakerton" in ex.text and "Fa ke" not in ex.text          # OCR's reading, not the layer's
    assert [r.kind for r in ex.regions] == ["pdf-page"]
    assert any("split into scraps" in n for n in ex.notes)
    assert not extract.same_as_schema(p, 1) and extract.same_as_schema(p, 2)


def test_other_text_pages_are_read_as_before(tmp_path):
    # Split but no picture: nothing else to read it by.
    ex = extract.extract(split_pdf(tmp_path / "a.pdf", tmp_path, picture=False))
    assert (ex.text_pages, ex.ocr_pages) == (1, 0) and "Fa ke" in ex.text
    # A whole layer over a picture: the layer, and the picture's OCR as an embedded image.
    p = split_pdf(tmp_path / "b.pdf", tmp_path, split=False)
    ex = extract.extract(p)
    assert (ex.text_pages, ex.ocr_pages) == (1, 0) and "[text in embedded image]" in ex.text
    assert extract.same_as_schema(p, 1)
    assert extract.same_as_schema(split_pdf(tmp_path / "c.pdf", tmp_path, picture=False), 1)
    # A short split layer is too little to judge.
    ex = extract.extract(split_pdf(tmp_path / "d.pdf", tmp_path, lines=LINES[:1]))
    assert (ex.text_pages, ex.ocr_pages) == (1, 0)


def test_the_copy_of_a_split_page_is_a_picture_with_the_names_boxed(matter, tmp_path):
    import pymupdf

    split_pdf(matter / "deal.pdf", tmp_path)
    run(matter)
    copy = matter / "_redact" / "copies" / "deal.pdf"
    with pymupdf.open(copy) as doc:
        assert doc[0].get_text().strip() == ""            # no text layer left: the page is a picture
    read_back = extract.extract(copy).text
    assert "Fakerton" not in read_back and "Testwell" not in read_back and "dealer" in read_back
    out = (matter / "redacted" / "deal.pdf.txt").read_text(encoding="utf-8")
    assert "Fakerton" not in out and "[CLIENT]" in out


def test_an_exhibit_ocrs_a_split_page(matter, tmp_path):
    from redact_local import exhibit

    src = split_pdf(matter / "form.pdf", tmp_path, lines=[*LINES, f"Social Security number {SSN} on file."])
    res = exhibit.make_exhibit(src)
    assert res.ocr_pages == 1
    with pymupdf_open(res.output) as doc:
        text = extract.ocr_array(extract._pixmap_to_rgb(doc[0].get_pixmap(dpi=300, alpha=False)))
    assert SSN[:3] not in text.replace(" ", "")


def pymupdf_open(path):
    import pymupdf

    return pymupdf.open(path)


def test_a_schema_1_cache_entry_is_taken_over_unless_schema_2_reads_the_file_differently(tmp_path, monkeypatch):
    one = hashlib.sha256(f"extract schema 1; {extract.ocr_models_id()}".encode()).hexdigest()[:16]
    assert pipeline._earlier_fingerprints()[1] == (one, 1)
    cache = tmp_path / "cache"
    cache.mkdir()
    note = tmp_path / "note.txt"
    note.write_text(f"{CLIENT} called about the truck.\n", encoding="utf-8")
    whole = split_pdf(tmp_path / "whole.pdf", tmp_path, split=False)
    split = split_pdf(tmp_path / "split.pdf", tmp_path)
    for p in (note, whole, split):
        ex = extract.Extracted(text="read under schema 1", kind="old")
        with (cache / f"{hashlib.sha256(one.encode() + p.read_bytes()).hexdigest()}.pkl").open("wb") as fh:
            pickle.dump(ex, fh)
    calls = []
    real = extract.extract
    monkeypatch.setattr(extract, "extract", lambda p: calls.append(p.name) or real(p))
    got = {p.name: pipeline._extract_cached(p, cache, pipeline._extractor_fingerprint(), set()).text
           for p in (note, whole, split)}
    assert calls == ["split.pdf"]                                       # only that one is read again
    assert got["note.txt"] == got["whole.pdf"] == "read under schema 1" and "[OCR]" in got["split.pdf"]
