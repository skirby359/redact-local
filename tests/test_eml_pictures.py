"""Pictures an email's body shows (a pasted screenshot, an inline picture, a data: URL) are read
by OCR, as a Word file's pictures are: their text is marked as OCR'd, so the OCR rules apply,
and a picture that can't be opened is counted and noted. Synthetic emails only; everyone here is
made up."""
from __future__ import annotations

import base64
import hashlib
import io
import pickle
from email.message import EmailMessage

from conftest import CONFIG, assert_no_secrets, cli, outputs, render_png, run
from test_picture_text_as_ocr import text_pdf, word_file

from redact_local import detect, extract, pipeline

# What a screenshot shows: the client's surname misread by one letter, and both names in lower
# case with a letter wrong, as a chat app shows them (as in test_picture_text_as_ocr.py).
SHOT = ["Rent ledger", "Reply from Fakertn", "thanks qventin fakertn"]
BODY = "See the screenshot below."
DAMAGED = b"\x89PNG\r\n\x1a\nnot really a picture"


def _png(tmp_path) -> bytes:
    return render_png(tmp_path / "shot.png", SHOT).read_bytes()


def _tiny_png() -> bytes:
    """A spacer, as signatures and newsletters carry: too small to hold a line of text."""
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(buf, "PNG")
    return buf.getvalue()


def _message(body_html: str = f"<p>{BODY}</p>") -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = "landlord@example.org"
    msg["To"] = "tenant@example.org"
    msg["Subject"] = "Rent ledger"
    msg.set_content(BODY)
    msg.add_alternative(body_html, subtype="html")
    return msg


def inline_email(path, tmp_path, *pictures: bytes):
    """Text and HTML alternatives, the HTML with pasted pictures (multipart/related)."""
    pictures = pictures or (_png(tmp_path),)
    msg = _message(f"<p>{BODY}</p>" + "".join(f'<img src="cid:shot{n}">' for n in range(len(pictures))))
    for n, png in enumerate(pictures):
        msg.get_payload()[1].add_related(png, maintype="image", subtype="png", cid=f"<shot{n}>")
    path.write_bytes(bytes(msg))
    return path


def outlook_email(path, tmp_path, *, attach: bool = True):
    """As Outlook writes it: mixed(related(alternative(text, html), picture), attached file), or
    with no file attached related(alternative(text, html), picture) at the top."""
    from email.mime.application import MIMEApplication
    from email.mime.image import MIMEImage
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText

    alternative = MIMEMultipart("alternative")
    alternative.attach(MIMEText(BODY, "plain"))
    alternative.attach(MIMEText(f'<p>{BODY}</p><img src="cid:image001">', "html"))
    picture = MIMEImage(_png(tmp_path), "png")
    picture.add_header("Content-ID", "<image001>")
    picture.add_header("Content-Disposition", "inline", filename="image001.png")
    related = MIMEMultipart("related")
    related.attach(alternative)
    related.attach(picture)
    msg = related
    if attach:
        msg = MIMEMultipart("mixed")
        msg.attach(related)
        lease = MIMEApplication(b"%PDF-1.4 not really a pdf", "pdf", Name="lease.pdf")
        lease.add_header("Content-Disposition", "attachment", filename="lease.pdf")
        msg.attach(lease)
    msg["From"] = "landlord@example.org"
    msg["Subject"] = "Rent ledger"
    path.write_bytes(msg.as_bytes())
    return path


def plain_email(path):
    path.write_bytes(bytes(_message()))
    return path


def covered(text: str) -> str:
    return "\n".join(text[a:b] for a, b in detect.ocr_ranges(text))


# ── what is read ──

def test_a_picture_pasted_into_an_email_is_read_as_ocr_text(tmp_path):
    ex = extract.extract(inline_email(tmp_path / "inline.eml", tmp_path))
    assert ex.ocr_regions == 1 and ex.images_unread == 0 and ex.attachments_skipped == 0 and not ex.notes
    assert ex.text.count(extract.PICTURE_HEAD) == ex.text.count(extract.PICTURE_END) == 1
    ocr = covered(ex.text)
    assert "Fakertn" in ocr and "Rent ledger" in ocr
    assert BODY not in ocr and "Subject" not in ocr                         # headers and body stay typed
    assert ex.text.index(BODY) < ex.text.index("Fakertn")


def test_outlook_s_layouts_read_the_picture_and_list_the_attachment_after_it(tmp_path):
    ex = extract.extract(outlook_email(tmp_path / "outlook.eml", tmp_path))
    assert ex.ocr_regions == 1 and ex.attachments_skipped == 1
    text = ex.text
    attachment = "[attachment not processed: lease.pdf]"
    assert text.index(BODY) < text.index("Fakertn") < text.index(extract.PICTURE_END) < text.index(attachment)
    assert "Fakertn" in covered(text) and "attachment" not in covered(text)
    # With no file attached the picture is still the body's, not an attachment.
    ex = extract.extract(outlook_email(tmp_path / "bare.eml", tmp_path, attach=False))
    assert ex.ocr_regions == 1 and ex.attachments_skipped == 0 and "attachment not processed" not in ex.text
    assert "Fakertn" in covered(ex.text) and not ex.notes


def test_a_picture_carried_in_the_html_as_a_data_url_is_read(tmp_path):
    png = base64.b64encode(_png(tmp_path)).decode()
    wrapped = "\n".join(png[i:i + 76] for i in range(0, len(png), 76))   # as some mailers wrap it
    msg = _message(f'<p>See below.</p><IMG alt="x" SRC="data:image/png;base64,{wrapped}">')
    path = tmp_path / "data.eml"
    path.write_bytes(bytes(msg))
    ex = extract.extract(path)
    assert ex.ocr_regions == 1 and "Fakertn" in covered(ex.text)


def test_each_picture_is_read_once_spacers_are_skipped_and_damaged_ones_noted(tmp_path):
    shot = _png(tmp_path)
    ex = extract.extract(inline_email(tmp_path / "many.eml", tmp_path, shot, _tiny_png(), shot, DAMAGED))
    assert ex.text.count(extract.PICTURE_HEAD) == 1 and ex.ocr_regions == 1   # the same screenshot twice: once
    assert ex.images_unread == 1                                                # the spacer isn't counted
    assert any("could not be read" in n and "check this file by hand" in n.lower() for n in ex.notes)


def test_an_attached_picture_is_still_an_attachment_and_a_plain_email_has_no_pictures(tmp_path):
    msg = _message()
    msg.add_attachment(_png(tmp_path), maintype="image", subtype="png", filename="shot.png")
    (tmp_path / "attached.eml").write_bytes(bytes(msg))
    ex = extract.extract(tmp_path / "attached.eml")
    assert ex.ocr_regions == 0 and ex.attachments_skipped == 1 and extract.PICTURE_HEAD not in ex.text
    ex = extract.extract(plain_email(tmp_path / "plain.eml"))
    assert ex.ocr_regions == 0 and ex.images_unread == 0 and not ex.notes


# ── what the run redacts and says ──

def test_a_misread_name_in_an_email_picture_is_redacted(matter, tmp_path):
    inline_email(matter / "Ledger mail.eml", tmp_path)
    result = run(matter)
    out = outputs(matter)["Ledger mail.eml.txt"].lower()
    assert "fakertn" not in out and "qventin" not in out and "[client]" in out
    assert "see the screenshot below." in out
    assert result.summary["redactions"]["misspellings"]["typed_text"] == 0     # all in the picture's text
    assert result.summary["pages"]["embedded_images_ocr"] == 1
    sheet = (matter / "_redact" / "review.html").read_text(encoding="utf-8")
    assert "1 picture(s) OCR&#x27;d" in sheet or "1 picture(s) OCR'd" in sheet


def test_a_picture_that_could_not_be_read_is_counted_without_values(matter, tmp_path):
    inline_email(matter / "Ledger mail.eml", tmp_path, _png(tmp_path), DAMAGED)
    proc = cli("run", str(matter), "--config", str(CONFIG), cwd=tmp_path)
    assert proc.returncode == 0
    assert "1 picture inside 1 Word file or email could not be read" in proc.stdout
    assert_no_secrets(proc.stdout + proc.stderr)
    sheet = (matter / "_redact" / "review.html").read_text(encoding="utf-8")
    assert "1 picture(s) could not be read" in sheet


# ── the extraction cache: schema 4 ──

def test_schema_4_changes_only_emails_with_body_pictures_and_pdfs_with_attached_files(tmp_path):
    assert extract.EXTRACT_SCHEMA == 4
    plain = plain_email(tmp_path / "plain.eml")
    inline = inline_email(tmp_path / "inline.eml", tmp_path)
    bare = outlook_email(tmp_path / "bare.eml", tmp_path, attach=False)
    msg = _message()
    msg.add_attachment(_png(tmp_path), maintype="image", subtype="png", filename="shot.png")
    attached = tmp_path / "attached.eml"
    attached.write_bytes(bytes(msg))
    shot = word_file(tmp_path / "shot.docx", tmp_path)
    pdf = text_pdf(tmp_path / "letter.pdf", tmp_path)
    portfolio = text_pdf(tmp_path / "portfolio.pdf", tmp_path, attach=bytes(_message()))
    assert extract.same_as_schema_3(plain) and extract.same_as_schema_3(attached)
    assert extract.same_as_schema_3(shot) and extract.same_as_schema_3(pdf)           # schema 3's change, not 4's
    assert not extract.same_as_schema_3(inline) and not extract.same_as_schema_3(bare)
    assert not extract.same_as_schema_3(portfolio)
    # From an earlier schema: every step since.
    assert extract.same_as_schema(plain, 1) and extract.same_as_schema(shot, 3)
    assert not extract.same_as_schema(shot, 2) and not extract.same_as_schema(inline, 2)


def test_earlier_cache_entries_are_taken_over_unless_schema_4_reads_the_email_differently(tmp_path, monkeypatch):
    def under(n):
        return hashlib.sha256(f"extract schema {n}; {extract.ocr_models_id()}".encode()).hexdigest()[:16]

    earlier = pipeline._earlier_fingerprints()
    assert earlier[:3] == ((under(3), 3), (under(2), 2), (under(1), 1)) and len(earlier) == 5
    cache = tmp_path / "cache"
    cache.mkdir()
    plain = plain_email(tmp_path / "plain.eml")
    inline = inline_email(tmp_path / "inline.eml", tmp_path)
    for p in (plain, inline):
        with (cache / f"{hashlib.sha256(under(3).encode() + p.read_bytes()).hexdigest()}.pkl").open("wb") as fh:
            pickle.dump(extract.Extracted(text="read earlier", kind="email"), fh)
    calls = []
    real = extract.extract
    monkeypatch.setattr(extract, "extract", lambda p: calls.append(p.name) or real(p))
    got = {p.name: pipeline._extract_cached(p, cache, pipeline._extractor_fingerprint(), set()) for p in (plain, inline)}
    assert calls == ["inline.eml"]                                          # only that one is read again
    assert got["plain.eml"].text == "read earlier" and extract.PICTURE_END in got["inline.eml"].text
