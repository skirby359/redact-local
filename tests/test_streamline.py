"""One loop, one list: the OCR cache, check's findings written into names.txt, identifiers
redacted unless kept, and pages blanked whole. Synthetic data only."""

from __future__ import annotations

from conftest import CONFIG, outputs, run

from redact_local import names, patterns, pipeline

# ── New OCR-aware detectors ──────────────────────────────────────────────────


def _found(det, text):
    return {(text[a:b], cat) for a, b, cat, _n in det(text)}


def test_dates_of_birth_glued_or_misread_by_ocr():
    text = "4dLIC 3DOB03/14/1988 4aISS 01/02/2025\nD0B07/04/1979 EXP"
    found = _found(patterns.dates_of_birth, text)
    assert ("03/14/1988", "DOB") in found and ("07/04/1979", "DOB") in found
    assert ("01/02/2025", "DOB") not in found     # an issue date: too recent to be a birth date


def test_a_birth_date_a_line_below_its_label():
    text = "Social Security Number Birth Date\nQuentin Fakerton [SSN-1]\n03/14/1988\nHome Phone"
    assert ("03/14/1988", "DOB") in _found(patterns.dates_of_birth, text)


def test_a_licence_number_run_into_its_label_or_barcode():
    text = "4dLICWDLQF12345678X CLASS\nDDWDLQF12345678X081925461133"
    found = {v for v, _c in _found(patterns.driver_licenses, text)}
    assert any(v.startswith("WDLQF12345678X") for v in found) and len(found) == 2


def test_ocr_po_box_glued_email_phone_and_last_four():
    assert ("POBOX132", "ADDRESS") in _found(patterns.addresses, "mail to POBOX132 FAKERTON WA")
    assert ("P0 B0X 77002", "ADDRESS") in _found(patterns.addresses, "P0 B0X 77002 SPRINGFIELD")
    found = _found(patterns.ocr_identifiers, "E-Mail QFAKERTON88GMAIL.COM paid, Card Last 4: 1111.")
    assert ("QFAKERTON88GMAIL.COM", "EMAIL") in found and ("1111", "CARD") in found
    assert ("(2061555-0142", "PHONE") in _found(patterns.phones, "Home (2061555-0142 Cell")


def test_capitals_street_run_on_into_city_only_in_ocr_text():
    line = "B1234NFAKERST\nS234WTESTWELLAVEFAKERTONWA98000\n"
    ocr = f"[OCR]\n{line}"
    got = {ocr[a:b] for a, b, _c, _n in patterns.capitals_addresses(ocr, [(0, len(ocr))])}
    assert "1234NFAKERST" in got and "S234WTESTWELLAVE" in got
    assert not list(patterns.capitals_addresses(line, []))


# ── Pages blanked whole ────────────────────────────────────────────────────


CARD_PAGE = ("USA WASHINGTON DRIVER LICENSE\n4d LIC# WDLQF12345678X CLASS D\n1 FAKERTON\n2 QUENTIN\n"
             "3 DOB 03/14/1988 4a ISS 01/02/2025\n8 1234 FAKEWOOD AVE NE\n15 SEX M 18 EYES BLU\n16 HGT 5-08\n")


def test_a_short_page_with_an_id_title_and_fields_looks_like_an_id_card():
    assert pipeline.looks_like_id_card(CARD_PAGE)
    assert not pipeline.looks_like_id_card("Driver license number and expiration date are required. " * 80)
    assert not pipeline.looks_like_id_card("Letter about the lease. DOB not given.")


def test_names_txt_pages_lines(tmp_path):
    p = tmp_path / "names.txt"
    p.write_text("PAGES 2-3, 5: Loan docs\nPAGES ALL: licence scan\nPAGES x: nothing\n", encoding="utf-8")
    nf = names.parse(p)
    assert nf.withhold_pages == [("loan docs", {2, 3, 5}), ("licence scan", None)]
    assert nf.bad_lines == 1 and not nf.entries


def _id_matter(tmp_path):
    import pymupdf

    m = tmp_path / "Matter 031"
    m.mkdir()
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Loan application cover letter for the vehicle.", fontsize=11)
    page = doc.new_page()
    y = 72
    for line in CARD_PAGE.splitlines():
        page.insert_text((72, y), line, fontsize=11)
        y += 16
    doc.new_page().insert_text((72, 72), "Insurance page: policy for the vehicle.", fontsize=11)
    doc.save(str(m / "loan.pdf"))
    doc.close()
    return m


def test_an_id_card_page_and_a_listed_page_are_blanked(tmp_path):
    m = _id_matter(tmp_path)
    result = run(m)
    out = "\n".join(outputs(m).values())
    assert f"[{pipeline.ID_PAGE_PH}]" in out and "EYES" not in out and "cover letter" in out
    assert result.summary["withheld_pages"] == 1
    names_txt = m / "_redact" / "names.txt"
    names_txt.write_text(names_txt.read_text(encoding="utf-8") + "PAGES 3: loan\n", encoding="utf-8")
    run(m)
    out = "\n".join(outputs(m).values())
    assert f"[{pipeline.LISTED_PAGE_PH}]" in out and "Insurance page" not in out and "cover letter" in out
    # A blanked page is not listed in names.txt and has no row in the key.
    assert pipeline.ID_PAGE_PH not in names_txt.read_text(encoding="utf-8")
    assert pipeline.ID_PAGE_PH not in (m / "_redact" / "key.csv").read_text(encoding="utf-8")


# ── Identifiers redacted unless kept ───────────────────────────────────────


def test_identifiers_are_listed_uncommented_and_people_commented(tmp_path):
    m = tmp_path / "Matter 032"
    m.mkdir()
    (m / "letter.txt").write_text("Robert Fakename called from (206) 555-0142 about it.\n", encoding="utf-8")
    run(m)
    names_txt = m / "_redact" / "names.txt"
    lines = names_txt.read_text(encoding="utf-8").splitlines()
    phone = next(line for line in lines if "[PHONE-1]" in line)
    person = next(line for line in lines if "Robert Fakename" in line)
    assert not phone.startswith("#") and person.startswith("# ")
    # The user saves without touching either line: the phone stays redacted, the person is left in.
    names_txt.write_text(names_txt.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    run(m)
    out = "\n".join(outputs(m).values())
    assert "555-0142" not in out and "Robert Fakename" in out


def test_activate_identifiers_uncomments_identifier_lines_only(tmp_path):
    p = tmp_path / "names.txt"
    p.write_text("# 206-555-0142 =>                      # [PHONE-1], 1 mention in 1 file\n"
                 "# Robert Fakename =>                   # [PERSON-1], 1 mention in 1 file\n", encoding="utf-8")
    assert names.activate_identifiers(p) == 1
    body = p.read_text(encoding="utf-8").splitlines()
    assert body[0].startswith("206-555-0142") and body[1].startswith("# Robert")


# ── The OCR cache ──────────────────────────────────────────────────────────


def test_a_rerun_reuses_the_cached_extraction(tmp_path, monkeypatch):
    from redact_local import extract

    m = tmp_path / "Matter 033"
    m.mkdir()
    (m / "letter.txt").write_text("Robert Fakename wrote about the lease.\n", encoding="utf-8")
    calls = []
    real = extract.extract
    monkeypatch.setattr(extract, "extract", lambda p: calls.append(p) or real(p))
    run(m)
    run(m)
    assert len(calls) == 1
    assert list((m / "_redact" / pipeline.CACHE).glob("*.pkl"))
    (m / "letter.txt").write_text("Robert Fakename wrote again.\n", encoding="utf-8")
    run(m)
    assert len(calls) == 2 and len(list((m / "_redact" / pipeline.CACHE).glob("*.pkl"))) == 1


def test_a_copy_is_read_back_once_across_the_run_and_its_check(tmp_path, monkeypatch):
    import docx
    from conftest import render_png

    from redact_local import check, extract

    m = tmp_path / "Matter 039"
    m.mkdir()
    (m / "_redact").mkdir()
    (m / "_redact" / "names.txt").write_text("Quentin Fakerton => CLIENT\n", encoding="utf-8")
    d = docx.Document()
    d.add_paragraph("Form for Quentin Fakerton about the lease.")
    d.save(str(m / "form.docx"))
    render_png(m / "shot.png", ["Hello", "Signed by Quentin Fakerton"])       # a picture: read by OCR
    calls = []
    real = extract.extract
    monkeypatch.setattr(extract, "extract", lambda p: calls.append(p) or real(p))
    result = run(m)
    assert result.summary["copies"]["written"] == 2
    copies_dir = m / "_redact" / pipeline.COPIES
    copy_cache = m / "_redact" / pipeline.CACHE / pipeline.COPY_CACHE

    def reads(folder):
        return sorted(p.name for p in calls if p.parent == folder)

    assert reads(m) == ["form.docx", "shot.png"] and reads(copies_dir) == ["form.docx", "shot.png"]
    assert len(list(copy_cache.glob("*.pkl"))) == 2
    # check reads the copies the run wrote from the run's reading: no second OCR.
    res = check.run_check(m, CONFIG)
    assert res.copies == 2 and res.copies_unreadable == 0
    assert reads(copies_dir) == ["form.docx", "shot.png"]
    assert set(result.summary["timing"]) == {"read", "detect", "copies", "copies_read_back", "total"}
    assert set(res.timing) == {"check", "copies_read_back"}
    # A copy that changed since is read again, and what it now holds is found.
    changed = docx.Document(str(copies_dir / "form.docx"))
    changed.add_paragraph("Signed: Quentin Fakerton")
    changed.save(str(copies_dir / "form.docx"))
    again = check.run_check(m, CONFIG)
    assert reads(copies_dir) == ["form.docx", "form.docx", "shot.png"]
    assert any(h.file.endswith("form.docx") for f in again.of("known") for h in f.hits)
    # A whole-matter run drops the readings of copies it didn't write; --no-cache reads afresh.
    (m / "shot.png").unlink()
    run(m)
    assert len(list(copy_cache.glob("*.pkl"))) == 1
    before = len(calls)
    run(m, use_cache=False)
    assert len(calls) == before + 2                      # the original and its copy, both read again


# ── check's findings go into names.txt ─────────────────────────────────────


def test_check_findings_become_redacted_names_txt_lines(tmp_path):
    from redact_local import autofix
    from redact_local.check import CheckResult, Finding, Hit

    m = tmp_path / "Matter 034"
    m.mkdir()
    (m / "letter.txt").write_text("Robert Fakename called. Call him at 206-555-0142. Born 03/14/1988 in Ohio.\n",
                                  encoding="utf-8")
    run(m)
    names_txt = m / "_redact" / "names.txt"
    body = names_txt.read_text(encoding="utf-8").replace("# Robert Fakename =>", "Robert Fakename =>")
    names_txt.write_text(body, encoding="utf-8")
    run(m)
    hit = [Hit("letter.txt.txt", 3, "")]
    found = CheckResult(m, 1, [
        Finding("F1", "neighbour", "PERSON-1", category="PERSON", value="Quillby", hits=hit),
        Finding("F2", "shape", category="DOB", value="1988-03-14", hits=hit),
        Finding("F3", "known", "PHONE-1", category="PHONE", value="206 555 0142", hits=hit),
        Finding("F4", "neighbour", "PERSON-1", category="PERSON", value="Quillby", hits=hit),   # same value
        Finding("F5", "shape", category="DOB", value="1977-01-01", hits=hit, reviewed=True),  # marked: left alone
    ], 0, m / "_redact" / "check.txt", m / "_redact" / "check.json")
    fix = autofix.apply(m, found)
    assert (fix.people, fix.identifiers, fix.spellings, fix.left_open) == (1, 1, 1, 1) and fix.changed
    lines = names_txt.read_text(encoding="utf-8").splitlines()
    added = [ln for ln in lines if "found by check" in ln]
    assert len(added) == 2 and all(not ln.startswith("#") for ln in added)
    assert "1977-01-01" not in "\n".join(lines)
    phone = next(ln for ln in lines if "[PHONE-1]" in ln)
    assert "206 555 0142" in phone and not phone.startswith("#")
    assert {lines[n - 1] for n in fix.lines} >= set(added) and phone in {lines[n - 1] for n in fix.lines}
    # A tool write: the opt-in state still counts the user's last save, not this one.
    out_before = "\n".join(outputs(m).values())
    run(m)
    assert "Robert" not in out_before and "555-0142" not in "\n".join(outputs(m).values())


def test_run_lists_check_findings_and_writes_again(tmp_path):
    from conftest import cli

    m = tmp_path / "Matter 035"
    m.mkdir()
    (m / "letter.txt").write_text("Robert Fakename called from 206-555-0142.\n", encoding="utf-8")
    proc = cli("run", str(m))
    assert proc.returncode in (0, 5), proc.stderr
    assert "Check (run as part of this run):" in proc.stdout
    assert "Before anyone reads the output" not in proc.stdout
    assert "206" not in proc.stdout and "Fakename" not in proc.stdout
    proc = cli("run", str(m), "--no-check")
    assert "Check (run as part of this run):" not in proc.stdout and "Before anyone reads the output" in proc.stdout


def test_a_run_together_form_is_found_glued_to_its_neighbours():
    rx = patterns.known_value_regex("1234NFAKERST", "ADDRESS", min_chars=5)
    assert rx.search("B1234NFAKERST\n") and rx.search("b1234nfakerst")
    word = patterns.known_value_regex("Fakewood", "ADDRESS", min_chars=5)     # letters only: whole words
    assert word.search("Fakewood Ave") and not word.search("Fakewoodplex")


def test_an_active_line_redacts_a_run_together_form_inside_a_longer_run(tmp_path):
    m = tmp_path / "Matter 036"
    m.mkdir()
    (m / "form.txt").write_text("Applicant B1234NFAKERST HOME\n", encoding="utf-8")
    run(m)
    names_txt = m / "_redact" / "names.txt"
    names_txt.write_text(names_txt.read_text(encoding="utf-8")
                         + "1234NFAKERST =>                     # [ADDRESS-9]\n", encoding="utf-8")
    from redact_local.placeholders import Registry
    from redact_local.detect import ident_for

    reg = Registry(m / "_redact" / "key.csv")
    ph = reg.assign(ident_for("ADDRESS", "1234NFAKERST"), "ADDRESS", "1234NFAKERST")
    reg.save()
    names_txt.write_text(names_txt.read_text(encoding="utf-8").replace("[ADDRESS-9]", f"[{ph}]"), encoding="utf-8")
    run(m)
    out = "\n".join(outputs(m).values())
    assert "1234NFAKERST" not in out and f"[{ph}]" in out


def test_a_city_state_and_zip_run_onto_a_redacted_address_go_with_it(tmp_path):
    m = tmp_path / "Matter 037"
    m.mkdir()
    (m / "form.txt").write_text("Home 1234 Fakewood Ave NE, Seattle, WA 98105.\n"
                                "Mailing 1234 FAKEWOOD AVE NESPRINGFIELDWA99001 on file.\n"
                                "Bill to 1234 Fakewood Ave NE SPRINGFIELDWA99001-1234 today.\n"
                                "Plain words after 1234 Fakewood Ave NE stay as they are.\n", encoding="utf-8")
    run(m)
    out = "\n".join(outputs(m).values())
    assert "SPRINGFIELD" not in out and "99001" not in out
    assert "on file." in out and "today." in out and "stay as they are." in out


def test_check_finds_a_street_glued_on_both_sides_in_ocr_text_only():
    line = "B1234NFAKERWAYCOLB 10-OCT-2026 PART 60902TRANSMISSIONFLUID 2.00\n"
    ocr = f"[OCR]\n{line}"
    got = {ocr[a:b] for a, b, _c, _n in patterns.glued_streets(ocr, [(0, len(ocr))])}
    assert got == {"1234NFAKERWAY"}
    assert not list(patterns.glued_streets(line, []))          # not OCR'd: not looked for
    assert not list(patterns.glued_streets("[OCR]\nX12345678WAY\n", [(0, 20)]))   # digits glued to digits


def test_a_run_lists_a_glued_street_in_names_txt_and_redacts_it(tmp_path):
    from conftest import cli

    m = tmp_path / "Matter 038"
    m.mkdir()
    (m / "scan.txt").write_text("--- page 1 ---\n[OCR]\nAPPLICANT\nB1234NFAKERWAYCOLB 10-OCT-2026\n", encoding="utf-8")
    proc = cli("run", str(m))
    assert proc.returncode in (0, 5), proc.stderr
    assert "1234" not in proc.stdout and "FAKER" not in proc.stdout
    out = "\n".join(outputs(m).values())
    assert "1234NFAKERWAY" not in out and "APPLICANT" in out
    lines = (m / "_redact" / "names.txt").read_text(encoding="utf-8").splitlines()
    added = [ln for ln in lines if "found by check" in ln and "1234NFAKERWAY" in ln]
    assert added and not added[0].startswith("#")
