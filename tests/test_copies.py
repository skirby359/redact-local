"""Redacted copies in the original format (Word, PDF, images), their metadata scrub, and
check reading them back. Synthetic documents only (see docfixtures.py)."""

from __future__ import annotations

import shutil

import pytest
from conftest import CLIENT, CONFIG, NAMES_TXT, SECRETS, assert_no_secrets, cli, render_png, run
from docfixtures import DELETED, FOOTNOTE, INSERTED, TEXT_BOX, docx_xml, make_docx, make_pdf_full

from redact_local import copies, extract


def leaked(text: str) -> list[str]:
    return [s for s in SECRETS if s.lower() in text.lower()]


def new_matter(base):
    m = base / "Matter 001"
    (m / "_redact").mkdir(parents=True)
    (m / "_redact" / "names.txt").write_text(NAMES_TXT, encoding="utf-8")
    return m


@pytest.fixture(scope="module")
def ran(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("copies")
    m = new_matter(tmp)
    make_docx(m / "form.docx", tmp)
    make_pdf_full(m / "letter.pdf", tmp)
    render_png(m / "shot.png", ["Hello", f"Signed by {CLIENT}"])
    result = run(m)
    return m, result


# ── matching ───────────────────────────────────────────────────────────────

def test_normalize_with_map_points_back_at_the_source():
    from redact_local.textnorm import normalize_text, normalize_with_map

    raw = "Of\ufb01ce of Faker-\r\nton\u200b, \u2019Quentin\u2019"
    norm, starts, ends = normalize_with_map(raw)
    assert norm == normalize_text(raw)
    a = norm.index("Fakerton")
    assert raw[starts[a]:ends[a + len("Fakerton") - 1]] == "Faker-\r\nton"
    assert norm.startswith("Office") and raw[starts[2]:ends[3]] == "\ufb01"


def test_matcher_ordinary_word_names_match_only_capitalized():
    m = copies.Matcher([("Will", "PERSON-1", "PERSON"), ("Quentin Fakerton", "CLIENT", "NAME")], {"will"})
    text = "Will said he will call. QUENTIN  FAKERTON signed."
    hits = [(text[a:b], ph) for a, b, ph in m.find(text)]
    assert hits == [("Will", "PERSON-1"), ("QUENTIN  FAKERTON", "CLIENT")]


def test_matcher_digits_ignore_separators():
    m = copies.Matcher([("(206) 555-0142", "PHONE-1", "PHONE")])
    assert [ph for *_s, ph in m.find("call 206.555.0142 now")] == ["PHONE-1"]


# ── the copies ─────────────────────────────────────────────────────────────

def test_copies_go_to_the_private_folder_and_the_output_stays_text(ran):
    m, result = ran
    out, private = m / "redacted", m / "_redact" / "copies"
    for name in ("form.docx", "letter.pdf", "shot.png"):
        assert (private / name).is_file() and (out / f"{name}.txt").is_file()
    # The folder Claude reads holds text only: the copies leave the matter through publish.
    # (_cleared.json: the outputs the user has cleared, by name, and counts.)
    assert sorted(p.name for p in out.rglob("*") if p.is_file()) == [
        "_cleared.json", "_summary.json", "form.docx.txt", "letter.pdf.txt", "shot.png.txt"]
    cp = result.summary["copies"]
    assert cp["written"] == 3 and cp["withheld"] == 0 and cp["not_made"] == 0 and cp["failed"] == 0
    assert cp["by_type"] == {"docx": 1, "image": 1, "pdf": 1}
    assert cp["pictures"] >= 4 and cp["pictures_boxed"] >= 3


def test_docx_text_output_reads_every_story(ran):
    m, _ = ran
    txt = (m / "redacted" / "form.docx.txt").read_text(encoding="utf-8")
    assert "[footnotes]" in txt and "[comments]" in txt and "[text box]" in txt
    assert "Footnote:" in txt and "Text box:" in txt and "Inserted by review:" in txt
    assert "Deleted sentence" not in txt          # a tracked deletion is accepted, not read
    assert not leaked(txt)


def test_docx_copy_holds_no_value_anywhere_in_the_file(ran):
    m, _ = ran
    copy = m / "_redact" / "copies" / "form.docx"
    assert not leaked(docx_xml(copy))             # body, header, footer, footnote, comment, rels, properties
    text = extract.extract(copy).text
    assert not leaked(text)
    for marker in (FOOTNOTE, TEXT_BOX, INSERTED):
        assert marker.split(":")[0] in text
    assert DELETED.split()[0] not in text
    assert "[CLIENT]" in text and "[MANAGER]" in text


def test_docx_copy_keeps_the_first_runs_formatting(ran):
    import docx

    m, _ = ran
    d = docx.Document(str(m / "_redact" / "copies" / "form.docx"))
    p = next(p for p in d.paragraphs if p.text.startswith("Intake form for"))
    runs = p.runs
    assert runs[1].bold and runs[1].text == "[CLIENT]"
    # The rest of the name came out of the plain run after it; the comment anchor stays.
    assert p.text.startswith("Intake form for [CLIENT]. Call ") and "[PHONE-1]" in p.text
    assert any("[CLIENT-EMAIL]" in r.text and not r.bold for r in runs)


def test_docx_copy_metadata_and_authors_are_cleared(ran):
    import docx

    m, _ = ran
    copy = m / "_redact" / "copies" / "form.docx"
    cp = docx.Document(str(copy)).core_properties
    assert cp.author == "" and cp.last_modified_by == "" and cp.title == "" and cp.keywords == ""
    xml = docx_xml(copy)
    assert "Reviewer 1" in xml and "w:ins " not in xml and "w:del " not in xml
    assert not leaked(copies.metadata_text(copy))


def test_pdf_copy_is_truly_redacted_and_scrubbed(ran):
    import pymupdf

    m, _ = ran
    copy = m / "_redact" / "copies" / "letter.pdf"
    with pymupdf.open(copy) as doc:
        assert doc.page_count == 2
        first = doc[0].get_text()
        assert not leaked(first) and "[CLIENT]" in first
        assert doc[1].get_text().strip() == ""    # the scanned page is now only a picture
        assert not any(v for k, v in doc.metadata.items() if k not in ("format", "encryption", "producer", "creator"))
        assert not leaked(doc.get_xml_metadata() or "") and doc.get_toc() == []
        assert not list(doc[0].get_links())
    assert not leaked(extract.extract(copy).text)   # text layer and OCR of both pages
    assert not leaked(copies.metadata_text(copy))


def test_image_copy_is_boxed_and_has_no_metadata(ran):
    from PIL import Image

    m, _ = ran
    copy = m / "_redact" / "copies" / "shot.png"
    assert not leaked(extract.extract(copy).text)
    with Image.open(copy) as img:
        assert not copies.image_metadata(img)


def test_metadata_count_is_reported(ran):
    _m, result = ran
    # docx: author, last modified by, title, keywords, comment author...; pdf: author, title, subject, XMP, bookmark
    assert result.summary["copies"]["metadata_fields_cleared"] >= 10


def test_check_reads_the_copies_back(ran):
    from redact_local import check

    m, _ = ran
    result = check.run_check(m, CONFIG)
    assert result.copies == 3 and result.copies_unreadable == 0
    assert not [f for f in result.findings if f.kind in ("known", "word")]
    assert result.metadata_findings == 0


def test_check_flags_a_known_value_in_a_copys_metadata(ran, tmp_path):
    import pymupdf

    from redact_local import check

    m0, _ = ran
    m = tmp_path / "Matter 001"
    shutil.copytree(m0, m)
    copy = m / "_redact" / "copies" / "letter.pdf"
    with pymupdf.open(copy) as doc:
        doc.set_metadata({"author": CLIENT})
        doc.save(str(tmp_path / "x.pdf"))
    shutil.move(tmp_path / "x.pdf", copy)
    result = check.run_check(m, CONFIG)
    assert result.metadata_findings >= 1
    hits = [h for f in result.findings if f.kind == "known" for h in f.hits]
    assert any(h.file.endswith(check.METADATA_SUFFIX) for h in hits)


# ── when a copy can't be trusted or made ───────────────────────────────────

def test_copy_is_withheld_when_a_value_can_still_be_read(tmp_path, monkeypatch):
    m = new_matter(tmp_path)
    render_png(m / "shot.png", ["Hello", f"Signed by {CLIENT}"])
    monkeypatch.setattr(copies, "layout_hits", lambda layout, matcher: [])   # boxes that miss everything
    result = run(m)
    cp = result.summary["copies"]
    assert cp["withheld"] == 1 and cp["written"] == 0
    assert not (m / "_redact" / "copies" / "shot.png").exists()
    assert (m / "redacted" / "shot.png.txt").is_file()
    assert cp["withheld_readable"] == 1
    assert "withheld" in (m / "_redact" / "review.html").read_text(encoding="utf-8")


def test_copy_is_withheld_when_ocr_confidence_is_low(tmp_path, monkeypatch):
    m = new_matter(tmp_path)
    render_png(m / "shot.png", ["Hello", f"Signed by {CLIENT}"])
    monkeypatch.setattr(copies.Trust, "from_profile", classmethod(lambda cls, profile: cls(min_ocr_confidence=1.01)))
    result = run(m)
    cp = result.summary["copies"]
    assert cp["withheld"] == 1 and cp["withheld_low_confidence"] == 1 and cp["written"] == 0
    assert not (m / "_redact" / "copies" / "shot.png").exists()
    assert (m / "redacted" / "shot.png.txt").is_file()


def _scribble(path, base):
    """A typed line plus a hand-drawn squiggle, like a signature, which OCR doesn't read."""
    from PIL import Image, ImageDraw

    with Image.open(base) as img:
        img = img.convert("RGB")
        w, h = img.size
        img = img.crop((0, 0, w, h + 160))
        draw = ImageDraw.Draw(img)
        draw.rectangle((0, h, w, h + 160), fill="white")
        pts = [(60 + i * 9, h + 70 + (35 if i % 2 else -35) * ((i % 5) / 4)) for i in range(40)]
        draw.line(pts, fill="black", width=5)
        img.save(path)


def test_copy_is_withheld_when_ink_was_not_read(tmp_path):
    m = new_matter(tmp_path)
    render_png(tmp_path / "base.png", ["Hello", f"Signed by {CLIENT}"])
    _scribble(m / "signed.png", tmp_path / "base.png")
    render_png(m / "typed.png", ["Hello", f"Signed by {CLIENT}"])
    result = run(m)
    cp = result.summary["copies"]
    assert cp["withheld_unread_ink"] == 1 and cp["written"] == 1
    assert not (m / "_redact" / "copies" / "signed.png").exists()
    assert (m / "_redact" / "copies" / "typed.png").is_file()


def test_unread_ink_ignores_text_and_ruled_lines():
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (1200, 600), "white")
    draw = ImageDraw.Draw(img)
    draw.line((40, 300, 1160, 300), fill="black", width=3)        # a form's ruled line
    draw.rectangle((40, 40, 1160, 560), outline="black", width=3)  # and its frame
    assert copies.unread_ink(img, extract.OcrLayout("", [], [], []), 1.0) == 0.0
    draw.ellipse((500, 380, 640, 480), outline="black", width=6)  # a stamp-like mark
    assert copies.unread_ink(img, extract.OcrLayout("", [], [], []), 1.0) > 0.0002


def test_word_file_with_an_embedded_object_gets_no_copy(tmp_path):
    import docx

    m = new_matter(tmp_path)
    d = docx.Document()
    d.add_paragraph(f"Letter to {CLIENT}.")
    d.part.relate_to("file:///C:/x/sheet.xlsx", "http://schemas.openxmlformats.org/officeDocument/2006/"
                     "relationships/oleObject", is_external=True)
    d.save(str(m / "form.docx"))
    result = run(m)
    assert result.summary["copies"]["not_made"] == 1
    assert not (m / "_redact" / "copies" / "form.docx").exists()
    assert (m / "redacted" / "form.docx.txt").is_file()


def test_no_copies_option(tmp_path):
    import docx

    m = new_matter(tmp_path)
    d = docx.Document()
    d.add_paragraph(f"Letter to {CLIENT}.")
    d.save(str(m / "form.docx"))
    result = run(m, copies=False)
    assert not (m / "_redact" / "copies" / "form.docx").exists()
    assert result.summary["copies"]["enabled"] is False


def test_rerun_replaces_a_renamed_copy(tmp_path):
    import docx

    m = new_matter(tmp_path)
    d = docx.Document()
    d.add_paragraph("A letter about the lease.")
    d.save(str(m / "Zorbleflax form.docx"))
    run(m)
    with (m / "_redact" / "names.txt").open("a", encoding="utf-8") as fh:
        fh.write("Zorbleflax\n")
    run(m)
    names = sorted(p.name for p in (m / "_redact" / "copies").iterdir())
    assert not any("Zorbleflax" in n for n in names)
    assert sum(1 for n in names if n.endswith(" form.docx")) == 1


def test_cli_run_prints_copy_counts_and_no_values(tmp_path):
    import docx

    m = new_matter(tmp_path)
    d = docx.Document()
    d.add_paragraph(f"Letter to {CLIENT} at the office.")
    d.core_properties.author = CLIENT
    d.save(str(m / "form.docx"))
    proc = cli("run", str(m), "--config", str(CONFIG))
    assert proc.returncode == 0, proc.stderr
    assert "Redacted copies (original format): 1 written" in proc.stdout
    assert "Metadata fields cleared:" in proc.stdout
    assert_no_secrets(proc.stdout + proc.stderr)


def test_rerun_removes_copies_an_older_version_left_in_the_output_folder(tmp_path):
    import json

    import docx

    m = new_matter(tmp_path)
    d = docx.Document()
    d.add_paragraph(f"Letter to {CLIENT}.")
    d.save(str(m / "form.docx"))
    run(m)
    # As 0.3.0 before the move: the copy beside its .txt, and no "copies_dir" in the manifest.
    shutil.move(m / "_redact" / "copies" / "form.docx", m / "redacted" / "form.docx")
    mf = m / "_redact" / "manifest.json"
    data = json.loads(mf.read_text(encoding="utf-8"))
    del data["copies_dir"]
    mf.write_text(json.dumps(data), encoding="utf-8")
    run(m)
    assert not (m / "redacted" / "form.docx").exists()
    assert (m / "_redact" / "copies" / "form.docx").is_file()
