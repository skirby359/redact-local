"""People and addresses printed in capitals (invoices, titles), and the client taken from
the matter folder's name. Synthetic data only."""

from __future__ import annotations

from conftest import CONFIG, assert_no_secrets, cli, outputs, run

from redact_local import names, patterns


def _engine():
    from redact_local.config import load_common_words, load_keep_terms, load_profile
    from redact_local.detect import Engine

    prof = load_profile("client", CONFIG)
    return Engine(prof, load_keep_terms(prof, CONFIG, None), load_common_words(CONFIG), names.NamesFile())


def _people(text: str) -> set[str]:
    return {text[s.start:s.end] for s in _engine().analyze(text).spans if s.category == "PERSON"}


def test_a_name_in_capitals_on_a_form_is_found():
    text = ("* INVOICE* Seattle, Washington 98105\n"
            "QUENTIN FAKERTON (800) 555-0100 www.example.com\n"
            "BUS : CELL: SERVICE ADVISOR: 1234567 MARISOL TESTWELL\n")
    found = _people(text)
    assert "QUENTIN FAKERTON" in found and "MARISOL TESTWELL" in found


def test_a_paragraph_of_capitals_is_not_mistaken_for_names():
    text = ("NOTICE TO THE BUYER: THE ONLY PROMISES THAT APPLY TO GOODS SOLD BY THIS SHOP ARE THOSE WHICH\n"
            "MAY BE OFFERED BY THE MAKER. THE SELLER HEREBY EXPRESSLY DISCLAIMS ALL OTHER PROMISES.\n"
            "ALL PARTS ARE NEW UNLESS OTHERWISE INDICATED.\n")
    assert _people(text) == set()


def test_capitals_names_keep_mixed_case_detection_as_it_was():
    text = "I spoke with Robert Fakename yesterday about the appeal."
    assert "Robert Fakename" in _people(text)


def test_an_address_run_together_in_capitals_is_found_in_ocr_text_only():
    line = "QUENTINFAKERTON 1234FAKEWOODPLUNIT5 SEATTLEWA98105-4321 include business name"
    ocr = f"--- page 1 ---\n[OCR]\n{line}\n"
    found = {(ocr[s.start:s.end], s.category) for s in _engine().analyze(ocr).spans}
    assert ("1234FAKEWOODPLUNIT5", "ADDRESS") in found and ("98105-4321", "ADDRESS") in found
    # Beside a VIN label, the same run-together address is not taken for a VIN.
    title = f"[OCR]\nVehicle Identification Number (VIN) 42,000\n1HGCM82633A004352 {line}\n"
    cats = {title[a:b]: cat for det in (patterns.vins, patterns.vins_near_label) for a, b, cat, _n in det(title)}
    assert cats == {"1HGCM82633A004352": "VIN"}
    plain = {line[s.start:s.end] for s in _engine().analyze(line).spans}
    assert "1234FAKEWOODPLUNIT5" not in plain
    # Dates and part numbers in capitals are not addresses.
    for other in ("15MAR24 09:30", "02FEB22 10:00", "B12CD345678", "DLR:12345", "2020XY100H"):
        text = f"[OCR]\n{other}\n"
        assert not list(patterns.capitals_addresses(text, [(6, len(text))])), other


def test_folder_surname():
    assert names.folder_surname("26.03.14FakertonLeaseDispute") == "Fakerton"
    assert names.folder_surname("2026-03-14 McFakertonLease") == "McFakerton"
    assert names.folder_surname("Matter 001") == "" and names.folder_surname("FakertonLease") == ""


def test_a_new_matter_seeds_the_client_from_its_folder_name(tmp_path):
    m = tmp_path / "26.03.14FakertonLease"
    m.mkdir()
    (m / "invoice.txt").write_text("QUENTIN FAKERTON paid. Buyer QuentinFakerton signed. Mr. Fakerton called.\n",
                                   encoding="utf-8")
    proc = cli("run", str(m), "--config", str(CONFIG), cwd=tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "an active CLIENT line was added" in proc.stdout
    out = "\n".join(outputs(m).values())
    assert "akerton" not in out.lower() and "[CLIENT]" in out
    body = (m / "_redact" / "names.txt").read_text(encoding="utf-8")
    assert "Fakerton => CLIENT" in body and names.SEED_NOTE in body


def test_no_seed_for_an_ordinary_word_or_an_existing_names_txt(tmp_path, matter):
    m = tmp_path / "26.03.14LeaseDispute"
    m.mkdir()
    (m / "note.txt").write_text("The lease ends in June.\n", encoding="utf-8")
    assert not run(m).client_seeded
    (matter / "note.txt").write_text("The lease ends in June.\n", encoding="utf-8")
    assert not run(matter).client_seeded
    assert_no_secrets("")
