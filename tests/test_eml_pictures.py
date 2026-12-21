"""Pictures an email's body shows (pasted or inline) aren't read: they are counted and noted, so
the review sheet says which emails hold text the output doesn't have. Synthetic emails only;
everyone here is made up."""
from __future__ import annotations

import base64
import hashlib
import pickle
from email.message import EmailMessage

from conftest import CONFIG, assert_no_secrets, cli, render_png, run

from redact_local import extract, pipeline

SHOT = ["Rent ledger", "Reply from Quentin Fakerton"]


def _message(body_html: str = "<p>See the screenshot below.</p>") -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = "landlord@example.org"
    msg["To"] = "tenant@example.org"
    msg["Subject"] = "Rent ledger"
    msg.set_content("See the screenshot below.")
    msg.add_alternative(body_html, subtype="html")
    return msg


def inline_email(path, tmp_path):
    """Text and HTML alternatives, the HTML with a pasted picture (multipart/related)."""
    msg = _message('<p>See the screenshot below.</p><img src="cid:shot1">')
    png = render_png(tmp_path / "shot.png", SHOT).read_bytes()
    msg.get_payload()[1].add_related(png, maintype="image", subtype="png", cid="<shot1>")
    path.write_bytes(bytes(msg))
    return path


def outlook_email(path, tmp_path):
    """As Outlook writes it: mixed(related(alternative(text, html), picture), attached file)."""
    from email.mime.application import MIMEApplication
    from email.mime.image import MIMEImage
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText

    alternative = MIMEMultipart("alternative")
    alternative.attach(MIMEText("See the screenshot below.", "plain"))
    alternative.attach(MIMEText('<p>See the screenshot below.</p><img src="cid:image001">', "html"))
    picture = MIMEImage(render_png(tmp_path / "shot.png", SHOT).read_bytes(), "png")
    picture.add_header("Content-ID", "<image001>")
    picture.add_header("Content-Disposition", "inline", filename="image001.png")
    related = MIMEMultipart("related")
    related.attach(alternative)
    related.attach(picture)
    msg = MIMEMultipart("mixed")
    msg["From"] = "landlord@example.org"
    msg["Subject"] = "Rent ledger"
    msg.attach(related)
    msg.attach(MIMEApplication(b"%PDF-1.4 not really a pdf", "pdf", Name="lease.pdf"))
    msg.get_payload()[1].add_header("Content-Disposition", "attachment", filename="lease.pdf")
    path.write_bytes(msg.as_bytes())
    return path


def test_a_picture_pasted_into_an_email_is_counted_and_noted(tmp_path):
    ex = extract.extract(inline_email(tmp_path / "inline.eml", tmp_path))
    assert ex.pictures_not_read == 1 and ex.attachments_skipped == 0
    assert any("not read" in n and "check this file by hand" in n.lower() for n in ex.notes)
    assert "Fakerton" not in ex.text and "See the screenshot below." in ex.text   # the text is as before


def test_outlook_s_layout_counts_the_picture_and_the_attachment_once_each(tmp_path):
    ex = extract.extract(outlook_email(tmp_path / "outlook.eml", tmp_path))
    assert ex.pictures_not_read == 1 and ex.attachments_skipped == 1


def test_a_picture_carried_in_the_html_as_a_data_url_is_counted(tmp_path):
    png = base64.b64encode(render_png(tmp_path / "shot.png", SHOT).read_bytes()).decode()
    msg = _message(f'<p>See below.</p><IMG alt="x" SRC="data:image/png;base64,{png}">')
    path = tmp_path / "data.eml"
    path.write_bytes(bytes(msg))
    assert extract.extract(path).pictures_not_read == 1


def test_an_attached_picture_is_still_an_attachment_and_a_plain_email_has_none(tmp_path):
    msg = _message()
    msg.add_attachment(render_png(tmp_path / "shot.png", SHOT).read_bytes(), maintype="image", subtype="png",
                       filename="shot.png")
    (tmp_path / "attached.eml").write_bytes(bytes(msg))
    ex = extract.extract(tmp_path / "attached.eml")
    assert ex.pictures_not_read == 0 and ex.attachments_skipped == 1
    (tmp_path / "plain.eml").write_bytes(bytes(_message()))
    ex = extract.extract(tmp_path / "plain.eml")
    assert ex.pictures_not_read == 0 and not ex.notes


def test_the_run_counts_them_and_the_console_says_so_without_values(matter, tmp_path):
    inline_email(matter / "Ledger mail.eml", tmp_path)
    result = run(matter)
    assert result.summary["files"]["pictures_not_read"] == 1
    assert result.summary["files"]["pictures_not_read_files"] == 1
    sheet = (matter / "_redact" / "review.html").read_text(encoding="utf-8")
    assert "1 picture(s) in the body not read" in sheet
    proc = cli("run", str(matter), "--config", str(CONFIG), cwd=tmp_path)
    assert proc.returncode == 0
    assert "Pictures in email bodies not read (pasted or inline): 1, in 1 file." in proc.stdout
    assert_no_secrets(proc.stdout + proc.stderr)


def test_an_email_read_before_the_count_existed_is_read_again(tmp_path, monkeypatch):
    # Emails aren't OCR'd, so reading one again is cheap and yields the same text.
    eml = inline_email(tmp_path / "inline.eml", tmp_path)
    cache = tmp_path / "cache"
    cache.mkdir()
    fingerprint = pipeline._extractor_fingerprint()
    old = extract.Extracted(text="read before", kind="email")
    del old.__dict__["pictures_not_read"]                     # as a pickle from before the field
    key = hashlib.sha256(fingerprint.encode() + eml.read_bytes()).hexdigest()
    with (cache / f"{key}.pkl").open("wb") as fh:
        pickle.dump(old, fh)
    calls = []
    real = extract.extract
    monkeypatch.setattr(extract, "extract", lambda p: calls.append(p.name) or real(p))
    ex = pipeline._extract_cached(eml, cache, fingerprint, set())
    assert calls == ["inline.eml"] and ex.pictures_not_read == 1
    pipeline._extract_cached(eml, cache, fingerprint, set())   # now cached with the count
    assert calls == ["inline.eml"]
