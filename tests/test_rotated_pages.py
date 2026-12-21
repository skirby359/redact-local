"""Pages turned by their /Rotate (a scan saved sideways and shown upright). A page's text and
pictures sit where the page stores them, but it is rendered, and so OCR'd, as it is shown: a
picture is measured and cropped in one set of coordinates, never half in each. Synthetic
documents only; everyone here is made up."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from conftest import CLIENT, SSN, font
from test_searchable_scan import LINES, searchable_pdf
from test_split_layer import split_pdf

from redact_local import copies, extract

TYPED = [
    "Notes from the call on Friday about the truck.",
    f"{CLIENT} asked about the refund for the deposit.",
    "The dealer kept the title and never answered.",
    "A copy of the note left at the front desk is below.",
]
NOTE = ["Call Quentin Fakerton", "about the truck title"]
NOTE_AT = (250, 560, 590, 740)      # lower right of a letter page, as shown: 12.6% of the page


def turn(doc, rotate):
    """``doc``'s first page stored turned and shown upright by /Rotate ``rotate``, as a new
    document (its content sits in a form XObject)."""
    import pymupdf

    src = doc[0].rect
    out = pymupdf.open()
    page = out.new_page(width=src.height, height=src.width) if rotate % 180 else out.new_page(width=src.width,
                                                                                               height=src.height)
    page.show_pdf_page(page.rect, doc, 0, rotate=rotate)
    page.set_rotation(rotate)
    return out


def noted_pdf(path, tmp_path, rotate=0, typed=TYPED, picture=True):
    """A typed letter page with a picture of a handwritten-style note in its lower right,
    stored turned by ``rotate`` and shown upright."""
    import pymupdf
    from PIL import Image, ImageDraw

    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    for i, line in enumerate(typed):
        page.insert_text((72, 90 + 20 * i), line, fontname="helv", fontsize=11)
    if picture:
        img = Image.new("RGB", (1400, 740), (255, 250, 205))
        draw = ImageDraw.Draw(img)
        for i, line in enumerate(NOTE):
            draw.text((60, 150 + i * 160), line, fill="black", font=font(80))
        note = tmp_path / f"{path.stem}-note.png"
        img.save(note)
        page.insert_image(pymupdf.Rect(NOTE_AT), filename=str(note), keep_proportion=False)
    if rotate:
        turned = turn(doc, rotate)
        doc.close()
        doc = turned
    doc.save(str(path))
    doc.close()
    return path


def shown_text(path, page_no=0) -> str:
    """OCR of a page as it is shown, at 300 DPI: what a person looking at it can read."""
    import pymupdf

    with pymupdf.open(path) as doc:
        return extract.ocr_array(extract._pixmap_to_rgb(doc[page_no].get_pixmap(dpi=300, alpha=False)))


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_a_picture_on_a_turned_text_page_is_ocrd_where_it_is(tmp_path, rotate):
    p = noted_pdf(tmp_path / "notes.pdf", tmp_path, rotate)
    ex = extract.extract(p)
    assert (ex.text_pages, ex.ocr_pages, ex.ocr_regions) == (1, 0, 1)
    picture = ex.text.split("[text in embedded image]", 1)[1]
    assert "Fakerton" in picture and "title" in picture and "dealer" not in picture
    (reg,) = ex.regions
    assert reg.kind == "pdf-image"
    assert all(abs(a - b) < 1 for a, b in zip(reg.clip, NOTE_AT))     # where the page shows the picture


@pytest.mark.parametrize("rotate", [90, 270])
def test_a_split_layer_on_a_turned_page_is_read_by_ocr(tmp_path, rotate):
    import pymupdf

    upright = split_pdf(tmp_path / "upright.pdf", tmp_path)
    with pymupdf.open(upright) as doc:
        turned = turn(doc, rotate)
    p = tmp_path / "split.pdf"
    turned.save(str(p))
    turned.close()
    ex = extract.extract(p)
    assert (ex.text_pages, ex.ocr_pages) == (0, 1)
    assert "Fakerton" in ex.text and "Fa ke" not in ex.text


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_a_turned_page_gets_a_copy_with_the_name_in_its_picture_blacked_out(tmp_path, rotate):
    import pymupdf

    p = noted_pdf(tmp_path / "notes.pdf", tmp_path, rotate)
    ex = extract.extract(p)
    k = ex.text.index(CLIENT)
    analysis = SimpleNamespace(text=ex.text, spans=[SimpleNamespace(start=k, end=k + len(CLIENT), placeholder="CLIENT",
                                                                    category="PERSON")])
    out = tmp_path / "copy.pdf"
    res = copies.make_copy(p, out, ex, analysis)
    assert res.status == "written", res.reason
    assert res.pictures_boxed == 1
    with pymupdf.open(out) as doc:
        assert doc[0].rotation == rotate and "Fakerton" not in doc[0].get_text()
    seen = shown_text(out)
    assert "Fakerton" not in seen and "Quentin" not in seen
    assert "truck title" in seen and "dealer" in seen                    # the rest of the page is still there


def turned_scan(src, tmp_path, rotate):
    """A scanned letter with an SSN line (the picture alone, no text layer), saved sideways and
    turned upright by its /Rotate."""
    import pymupdf

    lines = [*LINES[:3], f"Social Security number {SSN} on file."]
    upright = searchable_pdf(tmp_path / "upright.pdf", tmp_path, lines=lines)
    with pymupdf.open(upright) as doc:       # the scan alone, without its layer
        bare = pymupdf.open()
        bare.new_page(width=doc[0].rect.width, height=doc[0].rect.height).insert_image(
            bare[0].rect, pixmap=doc[0].get_pixmap(dpi=300, alpha=False))
    turned = turn(bare, rotate)
    bare.close()
    turned.save(str(src))
    turned.close()
    return src


@pytest.mark.parametrize("rotate", [90, 270])
def test_an_exhibit_of_a_turned_scan_masks_what_it_shows(matter, tmp_path, rotate):
    from redact_local import exhibit

    res = exhibit.make_exhibit(turned_scan(matter / "form.pdf", tmp_path, rotate))
    assert res.ocr_pages == 1 and res.still_readable == 0
    seen = shown_text(res.output).replace(" ", "")
    assert SSN[:3] not in seen and "dealer" in seen


@pytest.mark.parametrize("rotate", [90, 270])
def test_an_exhibit_ocrs_a_turned_scan_as_the_page_shows_it(matter, tmp_path, rotate, monkeypatch):
    # Sideways, OCR can miss a whole line: in Liberation Sans, on Linux, at 90 degrees it missed
    # the SSN line, and nothing was masked or counted. Whether it does depends on the font, so
    # this checks what OCR is given: every picture the exhibit reads (the page, then the copy
    # read back) has the page's shape as shown, not as stored (turned a quarter, the other way).
    import pymupdf

    from redact_local import exhibit

    src = turned_scan(matter / "form.pdf", tmp_path, rotate)
    with pymupdf.open(src) as doc:
        assert doc[0].rotation == rotate
        wide = doc[0].rect.width > doc[0].rect.height      # as shown
    shapes = []
    real = exhibit._ocr_lines
    monkeypatch.setattr(exhibit, "_ocr_lines", lambda rgb: shapes.append(rgb.shape[:2]) or real(rgb))
    res = exhibit.make_exhibit(src)
    assert res.masked >= 1 and len(shapes) == 2
    assert all((width > height) == wide for height, width in shapes)


def test_cache_entries_for_a_turned_page_with_a_picture_are_read_again(tmp_path):
    turned = noted_pdf(tmp_path / "turned.pdf", tmp_path, 90)
    assert not any(extract.same_as_schema(turned, n) for n in (3, 2, 1))
    assert extract.same_as_schema(noted_pdf(tmp_path / "upright.pdf", tmp_path), 3)
    assert extract.same_as_schema(noted_pdf(tmp_path / "typed.pdf", tmp_path, 90, picture=False), 3)
