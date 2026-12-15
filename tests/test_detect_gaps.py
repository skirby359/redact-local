"""Detection gaps found on a real matter, rebuilt with synthetic values: a lowercase unit
number, a ZIP+4, an OCR-garbled VIN, a licence plate, and the first name in a
"Last, First" email header."""

from __future__ import annotations

from conftest import CONFIG, outputs, run

from redact_local import patterns


def _engine():
    from redact_local import names
    from redact_local.config import load_common_words, load_keep_terms, load_profile
    from redact_local.detect import Engine

    prof = load_profile("client", CONFIG)
    return Engine(prof, load_keep_terms(prof, CONFIG, None), load_common_words(CONFIG), names.NamesFile())


def _spans(text):
    a = _engine().analyze(text)
    return {(text[s.start:s.end], s.category, s.detector) for s in a.spans}


def _detector_hits(detector, text):
    return [(text[a:b], cat) for a, b, cat, _n in detector(text)]


def test_unit_number_in_any_case_and_zip_plus_4(matter):
    (matter / "note.txt").write_text(
        "Mail it to 1234 Fakewood Ave NE apartment B12\nSeattle, WA 98105-4321 by Friday.\n", encoding="utf-8")
    run(matter)
    out = next(iter(outputs(matter).values()))
    assert "B12" not in out and "98105-4321" not in out and "4321" not in out
    assert "Seattle, WA" in out
    assert _detector_hits(patterns.addresses, "Seattle, WA 98105-4321") == [("98105-4321", "ADDRESS")]
    assert not _detector_hits(patterns.addresses, "Part 98105-4321 shipped")     # no state before it


def test_ocr_garbled_vin_next_to_a_label():
    below = "MODEL ENGINE VIN#\nQZXFAK3RBTRO8LW\nQTY DESCRIPTION"
    before = "MODEL ENGINE WFMDZ4AK9RBBOQ ZQY VIN"
    assert _detector_hits(patterns.vins_near_label, below) == [("QZXFAK3RBTRO8LW", "VIN")]
    assert _detector_hits(patterns.vins_near_label, before) == [("WFMDZ4AK9RBBOQ ZQY", "VIN")]
    # Not without a label, and not a short part number on the same line.
    assert not _detector_hits(patterns.vins_near_label, "QZXFAK3RBTRO8LW")
    assert not _detector_hits(patterns.vins_near_label, "VIN check: part QX7Z2B999A")
    assert not _detector_hits(patterns.vins_near_label, "KEVIN QZXFAK3RBTRO8LW")


def test_licence_number_beside_a_dol_licence_label():
    # Washington DOL power-of-attorney and name-affidavit forms: the number OCR read sits on the
    # label's line, or on the line above or below it, and is not in WA's WDL format.
    det = patterns.driver_licenses_near_label
    after = ("Name of person granting Power of Attorney Driver license/ID card number (Area code) Phone number\n"
             "Zed Fakerton QXZ-98-7654 (555) 555-0100\n")
    above = "QXL-12-3456\nWashington driver license/ID card number\n11/11/2026\n"
    garbled = "Name af person ganting Powar Drivar Iicense/lD card rumber (Area code) Phone number\nZed Fakerton QXL|-12-3456\n"
    owner = "Zed Fakerton QXZ-98-7654\nTYPE or PRINT registered owner name licanbe or (D card numbe! Phone\n"
    assert _detector_hits(det, after) == [("QXZ-98-7654", "DRIVER-LICENSE")]
    assert _detector_hits(det, above) == [("QXL-12-3456", "DRIVER-LICENSE")]
    assert _detector_hits(det, garbled) == [("QXL|-12-3456", "DRIVER-LICENSE")]
    assert _detector_hits(det, owner) == [("QXZ-98-7654", "DRIVER-LICENSE")]
    # Not without a label, not beside a dealer's licence label, and not two lines away.
    assert not _detector_hits(det, "Zed Fakerton QXZ-98-7654 (555) 555-0100\n")
    assert not _detector_hits(det, "Buying dealer's state license number\nQXZ-98-7654\n")
    assert not _detector_hits(det, "Driver license/ID card number\nSigned\nQXZ-98-7654\n")
    # Not a form code, a rule citation, a date, a deal number, a phone, a VIN, or a WDL number
    # (the WA detector has that one).
    near = ("Washington driver license/ID card number\n"
            "TD-420-047 (R/8/16)WA WAC 308-56A-315 11-11-26 DEAL# 33974 555-0100 1FAKE23456XY78901 WDLFAKE0X12Q\n")
    assert not _detector_hits(det, near)


def test_licence_number_beside_a_label_is_redacted_as_a_licence():
    text = "Zed Fakerton QXZ-98-7654\nWashington driver license/ID card number\n"
    got = {(v, cat) for v, cat, _d in _spans(text)}
    assert ("QXZ-98-7654", "DRIVER-LICENSE") in got


def test_licence_plates_next_to_a_label():
    assert _detector_hits(patterns.plates, "License plate: FAK3219") == [("FAK3219", "PLATE")]
    assert _detector_hits(patterns.plates, "LICENSE NO.\n FAK 3219\n") == [("FAK 3219", "PLATE")]
    assert _detector_hits(patterns.plates, "Tag #ZQ1-88X") == [("ZQ1-88X", "PLATE")]
    # A driver's licence is not a plate; a header row of labels is not a value.
    assert not _detector_hits(patterns.plates, "Driver's License No: WDLFAKE0X12Q")
    assert not _detector_hits(patterns.plates, "COLOR LICENSE NO. MILEAGE\n2009 BLUE FAK3219")
    assert not _detector_hits(patterns.plates, "Plate: MILEAGE")


def test_plate_is_redacted_with_its_own_placeholder(matter):
    (matter / "ro.txt").write_text("YEAR 2009 MAKE FAKEMOTOR\nLicense plate: FAK3219\n", encoding="utf-8")
    run(matter)
    out = next(iter(outputs(matter).values()))
    assert "FAK3219" not in out and "[PLATE-1]" in out


def test_last_first_display_name_in_an_email_header():
    text = 'From: "Fakerton, Zelphine (Z.)" <zf@example.net>\nSubject: Parts\n\nHello.\n'
    spans = _spans(text)
    assert ("Fakerton, Zelphine (Z.)", "PERSON", "email header name") in spans
    assert list(patterns.header_display_names('To: Zelphine Fakerton <zf@example.net>, "B, A" <a@b.co>')) \
        == [(4, 21, "Zelphine Fakerton"), (41, 45, "B, A")]


def test_business_display_names_are_left_alone():
    for header in ('From: Northside Example Brake <shop@example.com>', 'From: "Example Law Office" <x@example.com>',
                   "From: Notifications <no-reply@example.com>"):
        assert not any(d == "email header name" for _v, _c, d in _spans(header + "\n"))


# ── Possible misses, most likely first ─────────────────────────────────────

def test_possible_miss_levels():
    from redact_local.detect import Span, _miss_level

    text = "From: Zorbleflax Kqw\nThe Quentin Fakerton Wbxx file\nBest,\nYlvarra\nSome Vqzpl heading\n"
    q = text.index("Quentin Fakerton")
    name = Span(q, q + len("Quentin Fakerton"), "NAME", "names.txt", "x", kind="name")
    email = Span(q, q + len("Quentin Fakerton"), "NAME", "names.txt", "x", kind="email")
    at = lambda w: (text.index(w), text.index(w) + len(w))  # noqa: E731
    assert _miss_level(text, *at("Wbxx"), "proper noun not on any list", [name]) == "likely"   # next to a name
    assert _miss_level(text, *at("Wbxx"), "proper noun not on any list", [email]) == "check"   # not a name span
    assert _miss_level(text, *at("Zorbleflax"), "not in the English word list", []) == "likely"  # header line
    assert _miss_level(text, *at("Ylvarra"), "not in the English word list", []) == "likely"     # after a closing
    assert _miss_level(text, *at("Vqzpl"), "not in the English word list", []) == "low"
    assert _miss_level(text, *at("Vqzpl"), "proper noun not on any list", []) == "check"
    # In OCR'd text the model calls most noise a proper noun: one word drops to low, a run doesn't.
    from redact_local.detect import ocr_ranges

    scan = "--- page 1 ---\n[OCR]\nPart Brshnlp ok\nZelphine Qorvath signed\n"
    ocr = ocr_ranges(scan)
    one = (scan.index("Brshnlp"), scan.index("Brshnlp") + 7)
    two = (scan.index("Zelphine"), scan.index("Qorvath") + 7)
    assert _miss_level(scan, *one, "proper noun not on any list", [], ocr) == "low"
    assert _miss_level(scan, *two, "proper noun not on any list", [], ocr) == "check"


def test_possible_miss_levels_in_a_focused_review():
    """Focused review (the profile's ``review``) grades two things differently. A full review
    grades them as it always did, so the strict profile's sheet doesn't get quieter."""
    from redact_local.detect import Span, _miss_level, ocr_ranges

    ordinary = {"subject", "matter", "repair", "order", "will", "grant"}.__contains__
    proper, plain = "proper noun not on any list", "not in the English word list"

    def level(text, word, why=proper, spans=(), focused=True, ocr=None):
        a = text.index(word)
        return _miss_level(text, a, a + len(word), why, list(spans), ocr, focused=focused,
                           ordinary=lambda w: ordinary(w.lower()))

    # 1. A header or name-field line needs a colon after its label.
    sentence = "To avoid a second visit, Zelphine asked Brakeworks for the Vqzpl part.\n"
    for word in ("Zelphine", "Brakeworks", "Vqzpl"):
        assert level(sentence, word) == "check" and level(sentence, word, focused=False) == "likely"
    assert level("Customer complaints about Zelphine rose.\n", "Zelphine") == "check"
    assert level("Signed copies went to Zelphine Qorvath.\n", "Zelphine Qorvath") == "check"
    for line in ("From: Zorbleflax Kqw\n", "To : Zorbleflax Kqw\n", "> Cc: Zorbleflax Kqw\n", "attn: Zorbleflax Kqw\n",
                 "Signed: Zorbleflax Kqw\n", "* Customer:Zorbleflax Kqw\n", "Reply-To: Zorbleflax Kqw\n"):
        assert level(line, "Zorbleflax", plain) == "likely" and level(line, "Zorbleflax", plain, focused=False) == "likely"
    # A field on an OCR'd form: the label in capitals, no colon, a few words. Only in OCR'd text.
    scan = "--- page 1 ---\n[OCR]\nNAME Zelphine Qorvath\nTO THE ORDER OF Qorvath Brakeworks AND ALL OTHERS NAMED BELOW\n"
    ocr = ocr_ranges(scan)
    assert level(scan, "Zelphine Qorvath", ocr=ocr) == "likely"
    assert level(scan, "Qorvath Brakeworks", ocr=ocr) == "check"                 # a sentence in capitals
    assert level("NAME Zelphine Qorvath\n", "Zelphine Qorvath") == "check"       # typed text: needs the colon
    assert level("Name Zelphine Qorvath\n", "Zelphine Qorvath", ocr=[(0, 22)]) == "check"   # not in capitals
    # 2. A "proper noun" made only of ordinary words is probably ordinary.
    heading = "The Subject Matter of the Repair Order was Quillby Repair.\n"
    assert level(heading, "Subject Matter") == "low" and level(heading, "Subject Matter", focused=False) == "check"
    assert level(heading, "Repair Order") == "low"
    assert level(heading, "Quillby Repair") == "check"                           # one word is no ordinary word
    assert level(heading, "Subject Matter", "kept: the model called it a place; check it isn't a person") == "check"
    # Neither rule touches what stays likely: beside a redacted name, on a header line with a
    # colon, after a closing.
    text = "Will Grant met Quentin Fakerton Grant today.\nFrom: Will Grant\nBest,\nWill Grant\n"
    q = text.index("Quentin Fakerton")
    name = Span(q, q + len("Quentin Fakerton"), "NAME", "names.txt", "x", kind="name")
    a = text.index("Grant today")
    assert _miss_level(text, a, a + 5, proper, [name], focused=True, ordinary=lambda w: True) == "likely"
    a = text.index("Will Grant\nBest")
    assert _miss_level(text, a, a + 10, proper, [], focused=True, ordinary=lambda w: True) == "likely"
    a = text.rindex("Will Grant")
    assert _miss_level(text, a, a + 10, proper, [], focused=True, ordinary=lambda w: True) == "likely"
    assert _miss_level(text, 0, 10, proper, [], focused=True, ordinary=lambda w: True) == "low"


def test_the_profile_decides_how_possible_misses_are_graded(matter):
    """client is a focused review; strict is a full one and grades as it always did."""
    import json

    from conftest import out_dir

    (matter / "note.txt").write_text(
        "To avoid a second visit, the Vqzpl kit, the Brshnlp seal and the Wbxx unit were ordered.\n", encoding="utf-8")

    def levels(profile, **kw):
        run(matter, profile, **kw)
        return json.loads((out_dir(matter) / "_summary.json").read_text(encoding="utf-8"))["possible_misses_by_level"]

    strict = levels("strict")
    assert strict["likely"] >= 1 and levels("strict", use_cache=False) == strict
    assert levels("client", full_review=True)["likely"] >= 1                    # run --full-review: as strict grades
    assert levels("client")["likely"] == 0


def test_summary_and_review_list_misses_by_level(matter):
    import json

    from conftest import LETTER, out_dir

    (matter / "letter.txt").write_text(LETTER + "\nBest,\nYlvarra Qzm\n", encoding="utf-8")
    run(matter, "strict")                                      # a full review: every value under its level
    s = json.loads((out_dir(matter) / "_summary.json").read_text(encoding="utf-8"))
    levels = s["possible_misses_by_level"]
    assert set(levels) == {"likely", "check", "low"} and sum(levels.values()) == s["possible_misses"]
    assert s["possible_miss_values"]["review"] == "full" and set(s["possible_miss_values"]) == {"review", "on_sheet"}
    review = (matter / "_redact" / "review.html").read_text(encoding="utf-8")
    section = review.split("<h2>Possible misses", 1)[1].split("<h2>", 1)[0]
    assert section.index("<h3>Likely") < section.index("<h3>Worth a look") < section.index("Probably ordinary words")
    assert "New and worth reading" not in section and "Seen before" not in section
