"""Text OCR'd from a picture inside a Word file or on a PDF text page gets the OCR rules, as a
scanned page does: a names.txt name the OCR misread is matched. A Word file's picture text ends
at an end marker, so the typed text after it stays typed. Synthetic documents only; everyone
here is made up."""
from __future__ import annotations

import hashlib
import pickle

from conftest import CLIENT, outputs, render_png, run

from redact_local import detect, extract, pipeline

# What a screenshot shows: the client's surname misread by one letter, and both names in lower
# case with a letter wrong, as a chat app shows them. The model doesn't take either for a name.
SHOT = ["Rent ledger", "Reply from Fakertn", "thanks qventin fakertn"]


def word_file(path, tmp_path, *, picture=True, after="Typed note written below the screenshot"):
    import docx

    d = docx.Document()
    d.add_paragraph("Typed caption above the screenshot")
    if picture:
        d.add_picture(str(render_png(tmp_path / "shot.png", SHOT)))
    d.add_paragraph(after)
    d.save(str(path))
    return path


def text_pdf(path, tmp_path, *, attach: bytes | None = None):
    """A text page with a screenshot placed on it, then a second text page."""
    import pymupdf

    shot = render_png(tmp_path / "shot.png", SHOT)
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Typed letter about the rent ledger, page one.", fontsize=11)
    page.insert_image(pymupdf.Rect(72, 100, 472, 300), filename=str(shot))
    doc.new_page().insert_text((72, 72), "Typed letter, page two, nothing else here.", fontsize=11)
    if attach is not None:
        doc.embfile_add("note", attach, filename="note.txt")
    doc.save(str(path))
    doc.close()
    return path


def covered(text: str) -> str:
    return "\n".join(text[a:b] for a, b in detect.ocr_ranges(text))


# ── where the OCR'd text is ──

def test_a_word_picture_s_text_is_an_ocr_range_that_ends_at_its_marker(tmp_path):
    ex = extract.extract(word_file(tmp_path / "notes.docx", tmp_path))
    assert ex.text.count(extract.PICTURE_HEAD) == ex.text.count(extract.PICTURE_END) == 1
    ocr = covered(ex.text)
    assert "Fakertn" in ocr and "Rent ledger" in ocr
    assert "Typed caption" not in ocr and "Typed note" not in ocr          # typed text stays typed
    assert extract.PICTURE_HEAD not in ocr and extract.PICTURE_END not in ocr
    text = ex.text
    assert text.index("Typed caption") < text.index("Fakertn") < text.index(extract.PICTURE_END) < text.index("Typed note")


def test_a_pdf_picture_s_text_is_an_ocr_range_to_the_end_of_its_page(tmp_path):
    ex = extract.extract(text_pdf(tmp_path / "letter.pdf", tmp_path, attach=b"Typed attached note, plain text."))
    assert ex.ocr_regions == 1 and ex.text_pages == 2 and extract.PICTURE_END not in ex.text   # PDF text as before
    ocr = covered(ex.text)
    assert "Fakertn" in ocr
    assert "page one" not in ocr and "page two" not in ocr and "attached note" not in ocr


def test_picture_text_whose_end_is_not_known_stays_typed():
    head, end = extract.PICTURE_HEAD, extract.PICTURE_END
    # A Word file's output written before the end marker existed (check can read one).
    old_word = f"Typed caption\n{head}\nReply from Fakertn\nTyped note after it"
    assert detect.ocr_ranges(old_word) == []
    word = f"Typed caption\n{head}\nReply from Fakertn\n{end}\nTyped note after it"
    assert covered(word) == "Reply from Fakertn"
    # On a PDF page a picture's text runs to the next picture, page or attached file.
    pdf = (f"--- page 1 ---\nTyped letter\n{head}\nReply from Fakertn\n{head}\nCUSTOMER Qventin\n\n"
           "--- page 2 ---\nTyped page two\n\n--- attached file 1 ---\nTyped attachment")
    assert covered(pdf) == "Reply from Fakertn\nCUSTOMER Qventin\n"


# ── what the run redacts ──

def test_a_misread_name_in_a_word_picture_is_redacted(matter, tmp_path):
    word_file(matter / "Rent notes.docx", tmp_path)
    result = run(matter)
    out = outputs(matter)["Rent notes.docx.txt"].lower()
    assert "fakertn" not in out and "qventin" not in out
    assert "[client]" in out and "typed note written below" in out
    assert result.summary["redactions"]["misspellings"]["total"] >= 2
    assert result.summary["redactions"]["misspellings"]["typed_text"] == 0              # all in the picture's text


def test_a_misread_name_in_a_picture_on_a_pdf_text_page_is_redacted(matter, tmp_path):
    text_pdf(matter / "Rent letter.pdf", tmp_path)
    run(matter)
    out = outputs(matter)["Rent letter.pdf.txt"].lower()
    assert "fakertn" not in out and "qventin" not in out and "[client]" in out


def test_the_word_copy_boxes_the_misread_name_in_the_picture(matter, tmp_path):
    import docx

    word_file(matter / "Rent notes.docx", tmp_path)
    run(matter)
    copy = matter / "_redact" / "copies" / "Rent notes.docx"
    d = docx.Document(str(copy))
    blobs = [rel.target_part.blob for rel in d.part.rels.values() if "image" in rel.reltype]
    assert len(blobs) == 1
    shot = tmp_path / "boxed.png"
    shot.write_bytes(blobs[0])
    read_back = extract.extract(shot).text.lower()
    assert "fakertn" not in read_back and "qventin" not in read_back and "ledger" in read_back


# ── the extraction cache: schema 3 ──

def test_schema_3_changes_only_word_files_with_pictures_and_pdfs_with_attached_files(tmp_path):
    assert extract.EXTRACT_SCHEMA == 3
    plain = word_file(tmp_path / "plain.docx", tmp_path, picture=False)
    shot = word_file(tmp_path / "shot.docx", tmp_path)
    pdf = text_pdf(tmp_path / "letter.pdf", tmp_path)
    portfolio = text_pdf(tmp_path / "portfolio.pdf", tmp_path, attach=b"Typed attached note.")
    note = tmp_path / "note.txt"
    note.write_text("A typed note.\n", encoding="utf-8")
    png = render_png(tmp_path / "alone.png", SHOT)
    assert extract.same_as_schema_2(plain) and extract.same_as_schema_2(pdf)
    assert extract.same_as_schema_2(note) and extract.same_as_schema_2(png)
    assert not extract.same_as_schema_2(shot) and not extract.same_as_schema_2(portfolio)
    # Schema 1 to today: both steps.
    assert extract.same_as_schema(plain, 1) and not extract.same_as_schema(shot, 1)
    assert not extract.same_as_schema(portfolio, 1) and extract.same_as_schema(pdf, 2)


def test_earlier_cache_entries_are_taken_over_unless_schema_3_reads_the_file_differently(tmp_path, monkeypatch):
    def under(n):
        return hashlib.sha256(f"extract schema {n}; {extract.ocr_models_id()}".encode()).hexdigest()[:16]

    earlier = pipeline._earlier_fingerprints()
    assert earlier[:2] == ((under(2), 2), (under(1), 1)) and len(earlier) == 4
    assert all(schema == 1 for _fp, schema in earlier[2:])                 # 0.4.0's
    cache = tmp_path / "cache"
    cache.mkdir()
    plain = word_file(tmp_path / "plain.docx", tmp_path, picture=False)
    shot = word_file(tmp_path / "shot.docx", tmp_path)
    pdf = text_pdf(tmp_path / "letter.pdf", tmp_path)
    old = {plain: under(2), shot: under(2), pdf: earlier[2][0]}
    for p, fp in old.items():
        with (cache / f"{hashlib.sha256(fp.encode() + p.read_bytes()).hexdigest()}.pkl").open("wb") as fh:
            pickle.dump(extract.Extracted(text="read earlier", kind="old"), fh)
    calls = []
    real = extract.extract
    monkeypatch.setattr(extract, "extract", lambda p: calls.append(p.name) or real(p))
    got = {p.name: pipeline._extract_cached(p, cache, pipeline._extractor_fingerprint(), set()).text for p in old}
    assert calls == ["shot.docx"]                                           # only that one is read again
    assert got["plain.docx"] == got["letter.pdf"] == "read earlier" and extract.PICTURE_END in got["shot.docx"]
