"""PERSON detections that are not (all) a person: a form label the model swept into the name
beside it, scraps of a broken text layer, and a first name that is also a word right after a
number. Synthetic text only; everyone here is made up."""


def _engine(tmp_path, body=""):
    from conftest import CONFIG

    from redact_local import names
    from redact_local.config import load_common_words, load_keep_terms, load_profile
    from redact_local.detect import Engine

    p = tmp_path / "names.txt"
    p.write_text(body, encoding="utf-8")
    prof = load_profile("client", CONFIG)
    return Engine(prof, load_keep_terms(prof, CONFIG, None), load_common_words(CONFIG), names.parse(p))


def _people(engine, text):
    return [text[s.start:s.end] for s in engine.analyze(text).spans if s.category == "PERSON"]


def _core(fn, value):
    a, b = fn(value, 0, len(value))
    return value[a:b]


def test_form_labels_at_the_ends_of_a_name_are_left_off():
    from redact_local.detect import person_label_core

    def core(v):
        return _core(person_label_core, v)

    assert core("Quentin Fakerton Co-Buyer") == "Quentin Fakerton"
    assert core("Buyer Quentin Fakerton") == "Quentin Fakerton"
    assert core("QUENTIN FAKERTON PHONE") == "QUENTIN FAKERTON"
    assert core("Quentin Fakerton\nCo-Buyer:") == "Quentin Fakerton"
    assert core("Buyer/Co-Buyer Quentin Fakerton Signature:") == "Quentin Fakerton"
    assert core("Purchaser's Signature") == ""          # nothing but labels: not a person
    assert core("Address") == ""
    # Two words of the name must be left, so a surname that is also a label stays.
    assert core("Kimiko Date") == "Kimiko Date"
    assert core("Marisol Seller") == "Marisol Seller"
    assert core("Fakerton Buyer") == "Fakerton Buyer"
    # Only whole words at the ends, and only labels.
    assert core("Quentin Buyer Fakerton") == "Quentin Buyer Fakerton"
    assert core("Peter Sellers") == "Peter Sellers"
    assert core("Quentin Fakerton") == "Quentin Fakerton"


def test_scraps_of_a_broken_text_layer_are_not_people():
    from redact_local.detect import typed_person_core

    def core(v):
        return _core(typed_person_core, v)

    assert core("de") == "" and core("la el") == ""     # only one- and two-letter lower-case scraps
    assert core("Fakerton 2031-01-02") == "Fakerton"     # a number or date run into the end
    assert core("12345 Fakerton") == "Fakerton"
    assert core("Maria de la Cruz") == "Maria de la Cruz"
    assert core("de la Cruz") == "de la Cruz"
    # Typed text keeps what OCR'd text loses: a name typed in lower case, a stray letter, a digit.
    assert core("lily wu") == "lily wu"
    assert core("Fakerton e") == "Fakerton e"
    assert core("Wibbleton2") == "Wibbleton2"
    assert core("Qu") == "Qu"


def test_a_label_swept_into_a_name_on_a_deal_form_is_not_part_of_the_person(tmp_path):
    engine = _engine(tmp_path)
    for text, name in [
        ("Buyer Signs X Quentin Fakerton Co-Buyer Signs X Date 05/12/2023", "Quentin Fakerton"),
        ("Purchaser QUENTIN FAKERTON Phone (509) 555-0147", "QUENTIN FAKERTON"),
        ("Buyer: Quentin Fakerton\nCo-Buyer: Marisol Testwell\nPhone\n", "Quentin Fakerton"),
    ]:
        people = _people(engine, text)
        assert name in people, people
        assert not any(w in p for p in people for w in ("Co-Buyer", "Phone", "Signs")), people


def test_the_person_and_the_person_with_a_label_share_one_placeholder(tmp_path):
    engine = _engine(tmp_path)
    text = ("Buyer Signs X Quentin Fakerton Co-Buyer Signs X Date 05/12/2023\n\n"
            "Dear Quentin Fakerton, thank you for your purchase.\n")
    idents = {s.ident for s in engine.analyze(text).spans if s.category == "PERSON"}
    assert len(idents) == 1, idents


def test_a_first_name_that_is_a_word_right_after_a_number_is_the_word(tmp_path):
    engine = _engine(tmp_path)
    assert "Miles" not in _people(engine, "Optional Service Contract, Term 48 Mos. or 60,000 Miles.\n")
    assert "Miles" not in _people(engine, "The warranty runs 3 years or 36,000 Miles, whichever comes first.")
    # Elsewhere it can still be a person.
    assert "Miles" in _people(engine, "We mailed the refund check to Miles on Friday.")
