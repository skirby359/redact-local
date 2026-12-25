"""Synthetic Word and PDF files with every place a name can hide. Fake values only."""

from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path

from conftest import CLIENT, CLIENT_EMAIL, OTHER, PHONE, STAFF, render_png

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

FOOTNOTE = f"Footnote: {CLIENT} confirmed this."
TEXT_BOX = f"Text box: ask {CLIENT}"
INSERTED = f"Inserted by review: {CLIENT} agreed."
DELETED = f"Deleted sentence about {OTHER}."


def make_docx(path: Path, tmp_path: Path) -> Path:
    """A Word file with the client's name in: runs split mid-name (bold then plain), a table,
    the header and footer, a comment, a footnote, a text box, a tracked insertion, a tracked
    deletion (another person), a picture of the name, a mailto link, and the core properties."""
    import docx
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls

    d = docx.Document()
    sec = d.sections[0]
    sec.header.paragraphs[0].text = f"Case of {CLIENT}"
    sec.footer.paragraphs[0].text = f"Prepared by {STAFF}"
    p = d.add_paragraph("Intake form for ")
    first, last = CLIENT.split()
    bold = p.add_run(first[:4])
    bold.bold = True
    p.add_run(first[4:] + " " + last)
    p.add_run(f". Call {PHONE} or write to {CLIENT_EMAIL}.")
    table = d.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Name"
    table.rows[0].cells[1].text = CLIENT
    d.add_comment(bold, text=f"Check the spelling of {CLIENT}", author=STAFF, initials="MT")
    pic = render_png(tmp_path / "sig.png", [f"Signed by {CLIENT}"], size=48)
    d.add_picture(str(pic))
    # A text box, a tracked insertion and a tracked deletion (with an author).
    tb = d.add_paragraph()
    tb._p.append(parse_xml(
        f'<w:r {nsdecls("w")} xmlns:v="urn:schemas-microsoft-com:vml"><w:pict><v:shape style="width:200pt;height:40pt">'
        f'<v:textbox><w:txbxContent><w:p><w:r><w:t>{TEXT_BOX}</w:t></w:r></w:p></w:txbxContent></v:textbox>'
        f'</v:shape></w:pict></w:r>'))
    tracked = d.add_paragraph()
    tracked._p.append(parse_xml(
        f'<w:ins {nsdecls("w")} w:id="901" w:author="{STAFF}" w:date="2026-01-01T00:00:00Z">'
        f'<w:r><w:t xml:space="preserve">{INSERTED}</w:t></w:r></w:ins>'))
    tracked._p.append(parse_xml(
        f'<w:del {nsdecls("w")} w:id="902" w:author="{STAFF}" w:date="2026-01-01T00:00:00Z">'
        f'<w:r><w:delText xml:space="preserve">{DELETED}</w:delText></w:r></w:del>'))
    link_par = d.add_paragraph()
    rid = d.part.relate_to(f"mailto:{CLIENT_EMAIL}", "http://schemas.openxmlformats.org/officeDocument/2006/"
                           "relationships/hyperlink", is_external=True)
    link_par._p.append(parse_xml(f'<w:hyperlink {nsdecls("w", "r")} r:id="{rid}"><w:r><w:t>email us</w:t></w:r>'
                                 f'</w:hyperlink>'))
    note_par = d.add_paragraph("See the note.")
    note_par._p.append(parse_xml(f'<w:r {nsdecls("w")}><w:footnoteReference w:id="1"/></w:r>'))
    cp = d.core_properties
    cp.author = STAFF
    cp.last_modified_by = CLIENT
    cp.title = f"{CLIENT} intake"
    cp.keywords = OTHER
    buf = io.BytesIO()
    d.save(buf)
    path.write_bytes(_add_footnote(buf.getvalue(), FOOTNOTE))
    return path


def _add_footnote(data: bytes, text: str, kind: str = "footnote") -> bytes:
    """``kind`` is "footnote" or "endnote"."""
    notes = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:{kind}s xmlns:w="{W}">'
        f'<w:{kind} w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:{kind}>'
        f'<w:{kind} w:id="1"><w:p><w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p></w:{kind}>'
        f'</w:{kind}s>')
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for item in src.infolist():
            body = src.read(item.filename)
            if item.filename == "[Content_Types].xml":
                body = body.replace(b"</Types>", (f'<Override PartName="/word/{kind}s.xml" ContentType="application/'
                                    f'vnd.openxmlformats-officedocument.wordprocessingml.{kind}s+xml"/></Types>').encode())
            elif item.filename == "word/_rels/document.xml.rels":
                body = body.replace(b"</Relationships>", ('<Relationship Id="rIdFn1" Type="http://schemas.'
                                    f'openxmlformats.org/officeDocument/2006/relationships/{kind}s" '
                                    f'Target="{kind}s.xml"/></Relationships>').encode())
            z.writestr(item, body)
        z.writestr(f"word/{kind}s.xml", notes)
    return out.getvalue()


def make_pdf_full(path: Path, tmp_path: Path) -> Path:
    """Three pages: text with the client's name and a screenshot of it; a scanned page;
    and author, title, XMP, a bookmark and a mailto link carrying names."""
    import pymupdf
    from PIL import Image

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), f"Letter to {CLIENT} at {CLIENT_EMAIL} about the lease.", fontsize=11)
    page.insert_text((72, 90), f"Our contact is {STAFF}.", fontsize=11)
    shot = render_png(tmp_path / "shot.png", ["Screenshot", f"From {CLIENT}"], size=40)
    page.insert_image(pymupdf.Rect(72, 120, 472, 320), filename=str(shot))
    page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(72, 60, 300, 75), "uri": f"mailto:{CLIENT_EMAIL}"})
    scan = render_png(tmp_path / "scan.png", ["Scanned page", f"Signed by {CLIENT}"], size=48)
    with Image.open(scan) as img:
        w, h = img.size
    page2 = doc.new_page(width=w * 72 / 300, height=h * 72 / 300)
    page2.insert_image(page2.rect, filename=str(scan))
    doc.set_metadata({"author": STAFF, "title": f"{CLIENT} letter", "subject": OTHER})
    doc.set_xml_metadata(f'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-'
                         f'syntax-ns#"><rdf:Description>{CLIENT}</rdf:Description></rdf:RDF></x:xmpmeta>')
    doc.set_toc([[1, f"About {CLIENT}", 1]])
    doc.save(str(path))
    doc.close()
    return path


def docx_xml(path: Path) -> str:
    """All XML in a Word file, as one string (for asserting nothing survived anywhere)."""
    with zipfile.ZipFile(path) as z:
        return "\n".join(z.read(n).decode("utf-8", "replace") for n in z.namelist() if n.endswith((".xml", ".rels")))


def words(text: str) -> str:
    return re.sub(r"\s+", " ", text)
