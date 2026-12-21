"""A searchable scan: a scanned page with the scanner's own OCR as a text layer the page doesn't
show (drawn invisible, or under the picture). Read once, by OCR, like any scanned page, and its
redacted copy is a picture. Synthetic documents only; everyone here is made up."""
from __future__ import annotations

import hashlib
import pickle
from types import SimpleNamespace

import pytest
from conftest import CLIENT, SSN, STAFF, font, run
from test_split_layer import split_pdf

from redact_local import copies, extract, names, pipeline

LINES = [
    f"{CLIENT} bought the truck from the dealer on Friday.",
    f"{STAFF} signed the contract as the sales manager.",
    "The buyer paid the deposit and the dealer kept the title.",
    f"{CLIENT} asked {STAFF} for the refund by letter.",
    "The dealer never answered and the truck stayed in the shop.",
]
SIZE = 40          # the picture's font size, in pixels at 300 DPI
STEP = 72          # its line spacing


def searchable_pdf(path, tmp_path, layer="invisible", lines=LINES, layer_lines=None, picture=True, rotate=0):
    """One scanned page: a picture of ``lines`` (black on white, 300 DPI, the page sized to it)
    and the scanner's OCR of it as a text layer, each line where the picture shows it.
    ``layer``: "invisible" (drawn over the picture in render mode 3, as most scanners do) or
    "under" (drawn first, the picture covering it). ``layer_lines``: what the scanner read, if
    not ``lines`` (a misread). ``picture``: False draws the picture blank."""
    import pymupdf
    from PIL import Image, ImageDraw

    f = font(SIZE)
    width = max(int(f.getlength(line)) for line in lines) + 80
    height = len(lines) * STEP + 80
    img = Image.new("RGB", (width, height), "white")
    if picture:
        draw = ImageDraw.Draw(img)
        for i, line in enumerate(lines):
            draw.text((40, 40 + i * STEP), line, fill="black", font=f)
    scan = tmp_path / f"{path.stem}-scan.png"
    img.save(scan)
    k = 72 / 300
    ascent = f.getmetrics()[0]
    doc = pymupdf.open()
    page = doc.new_page(width=width * k, height=height * k)

    def text_layer():
        for i, line in enumerate(layer_lines or lines):
            page.insert_text((40 * k, (40 + i * STEP + ascent) * k), line, fontname="helv", fontsize=SIZE * k,
                             render_mode=3 if layer == "invisible" else 0)

    if layer == "under":
        text_layer()
    page.insert_image(page.rect, filename=str(scan))
    if layer == "invisible":
        text_layer()
    if rotate:
        # Stored sideways and shown upright by the page's /Rotate, as a scanner saves a page
        # turned in the feeder. The content sits in a form XObject.
        turned = pymupdf.open()
        page2 = turned.new_page(width=page.rect.height, height=page.rect.width)
        page2.show_pdf_page(page2.rect, doc, 0, rotate=rotate)
        page2.set_rotation(rotate)
        doc.close()
        doc = turned
    doc.save(str(path))
    doc.close()
    return path


def misread(lines=LINES):
    """The scanner misread the client's surname once."""
    return [lines[0].replace("Fakerton", "Fakertan"), *lines[1:]]


def name_lines(m, part: str) -> int:
    """names.txt lines (with a placeholder) naming ``part``, in any spelling the test gave it."""
    text = (m / "_redact" / "names.txt").read_text(encoding="utf-8")
    return sum(1 for ln in text.splitlines() if names.note_placeholder(ln) and part.lower() in ln.lower())


# ── Reading ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("layer", ["invisible", "under"])
def test_a_searchable_scan_is_read_once_by_ocr(tmp_path, layer):
    p = searchable_pdf(tmp_path / "scan.pdf", tmp_path, layer, layer_lines=misread())
    ex = extract.extract(p)
    assert (ex.text_pages, ex.ocr_pages, ex.ocr_regions) == (0, 1, 0)
    assert "[OCR]" in ex.text and "[text in embedded image]" not in ex.text
    assert "Fakerton" in ex.text and "Fakertan" not in ex.text        # OCR's reading, not the layer's
    assert [r.kind for r in ex.regions] == ["pdf-page"]
    assert any("hidden text layer" in n for n in ex.notes)
    assert not any(extract.same_as_schema(p, n) for n in (3, 2, 1))


def test_a_layer_ocr_cannot_find_on_the_page_is_read_as_before(tmp_path):
    # Text under a blank picture: the page shows nothing, so OCR can't stand in for the layer.
    p = searchable_pdf(tmp_path / "blank.pdf", tmp_path, "under", picture=False)
    ex = extract.extract(p)
    assert (ex.text_pages, ex.ocr_pages) == (1, 0) and "Fakerton" in ex.text
    assert any("read as before" in n for n in ex.notes)


def test_other_pages_are_read_as_before(tmp_path):
    # Visible text over a picture, whole or split, and a scan with no text layer.
    whole = split_pdf(tmp_path / "whole.pdf", tmp_path, split=False)
    split = split_pdf(tmp_path / "split.pdf", tmp_path)
    ex = extract.extract(whole)
    assert (ex.text_pages, ex.ocr_pages) == (1, 0) and "[text in embedded image]" in ex.text
    assert extract.same_as_schema(whole, 2) and extract.same_as_schema(whole, 1)
    assert extract.same_as_schema(split, 2) and not extract.same_as_schema(split, 1)
    # A short layer, mostly a visible stamp, over a scan: still a text page.
    p = searchable_pdf(tmp_path / "stamp.pdf", tmp_path, lines=LINES[:2], layer_lines=["Page 1", "of 2"])
    with __import__("pymupdf").open(p) as doc:
        doc[0].insert_text((10, 12), "PLAINTIFF EXHIBIT 0001 FILED", fontsize=6)
        doc.saveIncr()
    assert extract.same_as_schema(p, 2)
    # Typed text under a see-through picture laid over the whole page (a watermark): it shows.
    assert extract.same_as_schema(watermarked_pdf(tmp_path / "draft.pdf"), 2)


def watermarked_pdf(path):
    """A typed page with a transparent full-page picture drawn over its text."""
    import io

    import pymupdf
    from PIL import Image

    mark = io.BytesIO()
    Image.new("RGBA", (612, 792), (200, 0, 0, 40)).save(mark, "PNG")
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    for i, line in enumerate(LINES):
        page.insert_text((72, 90 + 20 * i), line, fontsize=11)
    page.insert_image(page.rect, stream=mark.getvalue())
    doc.save(str(path))
    doc.close()
    return path


# ── names.txt, the copy, the exhibit ───────────────────────────────────────


@pytest.mark.parametrize("layer", ["invisible", "under"])
def test_each_name_gives_one_names_txt_line(tmp_path, layer):
    m = tmp_path / "Matter 070"
    m.mkdir()
    searchable_pdf(m / "deal.pdf", tmp_path, layer, layer_lines=misread())
    run(m)
    assert name_lines(m, "Fakert") == 1 and name_lines(m, "Testwel") == 1


def test_the_copy_is_a_picture_with_both_names_blacked_out(matter, tmp_path):
    import pymupdf

    searchable_pdf(matter / "deal.pdf", tmp_path, layer_lines=misread())
    run(matter)
    copy = matter / "_redact" / "copies" / "deal.pdf"
    with pymupdf.open(copy) as doc:
        assert doc[0].get_text().strip() == ""            # the scanner's layer is gone with the rest
    read_back = extract.extract(copy).text
    assert not any(s in read_back for s in ("Fakerton", "Fakertan", "Testwell")) and "dealer" in read_back
    out = (matter / "redacted" / "deal.pdf.txt").read_text(encoding="utf-8")
    assert "Fakerton" not in out and "[CLIENT]" in out and "[MANAGER]" in out


@pytest.mark.parametrize("rotate", [0, 90])
def test_the_copy_also_boxes_a_name_only_the_layer_read(tmp_path, rotate):
    """OCR misread the client's name on line 4; the scanner read it. The copy boxes it from the
    layer's character boxes, so the picture doesn't show it."""
    p = searchable_pdf(tmp_path / "scan.pdf", tmp_path, rotate=rotate)
    ex = extract.extract(p)
    (reg,) = ex.regions
    lay = reg.layout
    first = lay.text.index("Fakerton")
    second = lay.text.index("Fakerton", first + 1)
    lay.text = lay.text[:second] + "Fakert0n" + lay.text[second + 8:]
    ex.text = "[OCR]\n" + lay.text
    k = ex.text.index(CLIENT)
    analysis = SimpleNamespace(text=ex.text, spans=[SimpleNamespace(start=k, end=k + len(CLIENT), placeholder="CLIENT",
                                                                    category="PERSON")])
    res = copies.make_copy(p, tmp_path / "copy.pdf", ex, analysis)
    assert res.status == "written", res.reason
    back = extract.extract(tmp_path / "copy.pdf").text
    assert "Fakert" not in back and "Quentin" not in back and "dealer" in back


def test_an_exhibit_ocrs_a_searchable_scan(matter, tmp_path):
    from redact_local import exhibit

    lines = [*LINES[:3], f"Social Security number {SSN} on file."]
    layer = [*LINES[:3], f"Social Security number {SSN.replace('0', 'O')} on file."]   # the scanner misread it
    src = searchable_pdf(matter / "form.pdf", tmp_path, lines=lines, layer_lines=layer)
    res = exhibit.make_exhibit(src)
    assert res.ocr_pages == 1
    with __import__("pymupdf").open(res.output) as doc:
        text = extract.ocr_array(extract._pixmap_to_rgb(doc[0].get_pixmap(dpi=300, alpha=False)))
    assert SSN[:3] not in text.replace(" ", "")


# ── The cache: entries from schema 2 and 1 ─────────────────────────────────


def test_earlier_cache_entries_are_taken_over_unless_today_reads_the_file_differently(tmp_path, monkeypatch):
    def fingerprint(n):
        return hashlib.sha256(f"extract schema {n}; {extract.ocr_models_id()}".encode()).hexdigest()[:16]

    assert pipeline._earlier_fingerprints()[:3] == ((fingerprint(3), 3), (fingerprint(2), 2), (fingerprint(1), 1))
    cache = tmp_path / "cache"
    cache.mkdir()
    note = tmp_path / "note.txt"
    note.write_text(f"{CLIENT} called about the truck.\n", encoding="utf-8")
    whole = split_pdf(tmp_path / "whole.pdf", tmp_path, split=False)
    split = split_pdf(tmp_path / "split.pdf", tmp_path)
    scan = searchable_pdf(tmp_path / "scan.pdf", tmp_path)
    split1 = tmp_path / "split1.pdf"           # the same split PDF, cached only under schema 1
    split1.write_bytes(split.read_bytes() + b"\n%")
    scan3 = tmp_path / "scan3.pdf"             # the same searchable scan, cached only under schema 3
    scan3.write_bytes(scan.read_bytes() + b"\n%")
    whole3 = tmp_path / "whole3.pdf"           # the same whole layer, cached only under schema 3
    whole3.write_bytes(whole.read_bytes() + b"\n%")
    entries = {3: (scan3, whole3), 2: (note, whole, split, scan), 1: (split1,)}
    for n, files in entries.items():
        for p in files:
            with (cache / f"{hashlib.sha256(fingerprint(n).encode() + p.read_bytes()).hexdigest()}.pkl").open("wb") as fh:
                pickle.dump(extract.Extracted(text=f"read under schema {n}", kind="old"), fh)
    calls = []
    real = extract.extract
    monkeypatch.setattr(extract, "extract", lambda p: calls.append(p.name) or real(p))
    got = {p.name: pipeline._extract_cached(p, cache, pipeline._extractor_fingerprint(), set()).text
           for p in (note, whole, split, scan, split1, scan3, whole3)}
    assert calls == ["scan.pdf", "split1.pdf", "scan3.pdf"]             # only those are read again
    assert got["note.txt"] == got["whole.pdf"] == got["split.pdf"] == "read under schema 2"
    assert got["whole3.pdf"] == "read under schema 3"
    assert all("[OCR]" in got[n] for n in ("scan.pdf", "split1.pdf", "scan3.pdf"))
