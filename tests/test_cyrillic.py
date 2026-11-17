"""Cyrillic text: screenshots OCR'd in Cyrillic, and Cyrillic names caught.

All names here are fake (Квентин Фейкертон, Марисоль Тествелл, Робертов, Zorbleflax).
"""

from __future__ import annotations

import pytest
from conftest import outputs, render_png, run

from redact_local import detect, extract

HAS_MODEL = extract.cyrillic_model_path() is not None
needs_model = pytest.mark.skipif(not HAS_MODEL, reason="Cyrillic OCR model not installed (scripts/fetch_ocr_models.py)")

RU_LINES = [
    "Привет, меня зовут Квентин Фейкертон.",
    "Банк Zorbleflax закрыл счёт и не объяснил причину.",
    "Contact: Marisol Testwell, 12 Fakeway Street",
    "Подпись: Марисоль Тествелл, проект Zorbleflax",
]


# ── telling misread Cyrillic from English ──
# What the default OCR model made of the Cyrillic lines above.

@pytest.mark.parametrize("line", [
    "pWBeT, MeHA 3OByT KBeHTИH ΦeИKepTOH.",               # "Привет, меня зовут Квентин Фейкертон."
    "6aHk Zorbleflax 3akpbln cyeT W He o6bcHWn npvyMHy.",  # "Банк Zorbleflax закрыл счёт и не объяснил причину."
    "oAnMcb: Mapwcob TecTBe, npoekT Zorbleflax",           # "Подпись: Марисоль Тествелл, проект Zorbleflax"
    "Byepa Mbl oJyyMnM nwcbMo oT nocTaBMka.",              # "Вчера мы получили письмо от поставщика."
])
def test_misread_cyrillic_is_recognized(line):
    assert extract.misread_cyrillic(line)


@pytest.mark.parametrize("line", [
    "Contact: Marisol Testwell, 12 Fakeway Street",
    "Invoice 2026-11-17 for Quentin Fakerton",
    "GitHub and DataBridge release v2.1.7 on iPhone",
    "Order A4B2 shipped to McDonald via UPS on the 4th",
    "Total: $1,234.56 (paid)",
])
def test_english_is_not_taken_for_misread_cyrillic(line):
    assert not extract.misread_cyrillic(line)


def test_homoglyphs_follow_the_word_s_script():
    # Latin "a" inside a Cyrillic word, Cyrillic "о" and "е" inside a Latin one.
    assert extract.fix_homoglyphs("Мaрисоль WebSоckеt") == "Марисоль WebSocket"


# ── OCR with the Cyrillic model ──

@needs_model
def test_cyrillic_screenshot_is_read_in_cyrillic(tmp_path):
    ex = extract.extract(render_png(tmp_path / "ru.png", RU_LINES, size=32))
    assert "Квентин Фейкертон" in ex.text
    assert "Марисоль Тествелл" in ex.text
    # A Latin word inside a Cyrillic line keeps the default model's reading.
    assert "Банк Zorbleflax закрыл" in ex.text
    # English in the same picture is still read by the default model.
    assert "Marisol Testwell" in ex.text
    assert ex.cyrillic_lines >= 3 and ex.cyrillic_unread == 0


@needs_model
def test_english_screenshot_does_not_use_the_cyrillic_model(tmp_path):
    ex = extract.extract(render_png(tmp_path / "en.png", RU_LINES[2:3] + ["GitHub and DataBridge on iPhone"]))
    assert ex.cyrillic_lines == 0 and ex.cyrillic_unread == 0


@needs_model
def test_cyrillic_names_in_a_screenshot_are_redacted(matter):
    render_png(matter / "Chat 1.png", RU_LINES, size=32)
    run(matter)
    out = outputs(matter)["Chat 1.png.txt"]
    for leaked in ("Квентин", "Фейкертон", "Марисоль", "Тествелл", "Testwell"):
        assert leaked not in out, leaked
    assert "причину" in out


def test_without_the_model_misread_cyrillic_is_flagged(tmp_path, monkeypatch):
    monkeypatch.setenv("REDACT_LOCAL_MODELS", str(tmp_path / "no-models"))
    monkeypatch.setattr(extract, "_OCR", None)
    ex = extract.extract(render_png(tmp_path / "ru.png", RU_LINES, size=32))
    assert extract.cyrillic_model_path() is None
    assert ex.cyrillic_lines == 0 and ex.cyrillic_unread >= 2
    assert any("Cyrillic" in n for n in ex.notes)


def test_run_summary_counts_unread_cyrillic(matter, monkeypatch):
    monkeypatch.setenv("REDACT_LOCAL_MODELS", str(matter.parent / "no-models"))
    monkeypatch.setattr(extract, "_OCR", None)
    render_png(matter / "Chat 2.png", RU_LINES, size=32)
    result = run(matter)
    assert result.summary["pages"]["cyrillic_unread"] >= 2
    assert result.summary["pages"]["cyrillic_unread_files"] == 1


# ── Cyrillic names in text ──

def _spans(text):
    return {text[a:b] for a, b in detect.cyrillic_names(text)}


def test_two_capitalized_cyrillic_words_mid_sentence_are_a_name():
    assert "Квентин Фейкертон" in _spans("Вчера мне написал Квентин Фейкертон из офиса.")


def test_greeting_at_sentence_start_is_not_part_of_the_name():
    found = _spans("Привет Тимофей, спасибо за письмо.")
    assert "Тимофей" in found and not any("Привет" in f for f in found)


def test_given_names_are_caught_in_any_case_form():
    found = _spans("Я говорил с Тимофеем. Письмо от Анны пришло. Передай Сергею привет.")
    assert {"Тимофеем", "Анны", "Сергею"} <= found


def test_surnames_and_patronymics_mid_sentence():
    found = _spans("Договор подписал господин Робертов, а Ивановна согласилась. Олеговна знает.")
    assert {"Робертов", "Ивановна", "Олеговна"} <= found


def test_ordinary_sentence_starts_are_left_alone():
    # "Снова" ends like a surname, "Один" like one too; at a sentence start they are ordinary words.
    assert _spans("Снова ничего. Один из проектов закрыт. Россия и Москва.") == set()


def test_all_caps_and_lowercase_words_are_not_names():
    assert _spans("ВНИМАНИЕ: проект Zorbleflax и США.") == set()


def test_cyrillic_names_are_redacted_in_a_text_file(matter):
    (matter / "letter-ru.txt").write_text(
        "Здравствуйте!\nМне написал Квентин Фейкертон. Я ответил Тимофею и господину Робертову.\n"
        "С уважением,\nМарисоль Тествелл\n", encoding="utf-8")
    run(matter)
    out = outputs(matter)["letter-ru.txt.txt"]
    for leaked in ("Квентин", "Фейкертон", "Тимофею", "Робертову", "Марисоль", "Тествелл"):
        assert leaked not in out, leaked
    assert "Здравствуйте" in out and "уважением" in out


def test_english_model_does_not_take_ordinary_russian_words(matter):
    # The English model tags lowercase Cyrillic words as names; only capitalized ones in a
    # name position survive, and a greeting or a city stays.
    (matter / "ru.txt").write_text(
        "Я ответил Тимофею и господину Робертову.\nСнова ничего. Один из проектов закрыт в России, а офис в Киеве.\n"
        "Привет Тимофей, спасибо!\n", encoding="utf-8")
    run(matter)
    out = outputs(matter)["ru.txt.txt"]
    for kept in ("Я ответил", "и господину", "Снова ничего", "Один из проектов закрыт в России", "в Киеве", "Привет"):
        assert kept in out, kept
    for leaked in ("Тимофею", "Робертову", "Тимофей,"):
        assert leaked not in out, leaked


def test_cyrillic_names_txt_entries_match(matter):
    (matter / "_redact" / "names.txt").write_text("Квентин Фейкертон => CLIENT\n", encoding="utf-8")
    (matter / "note-ru.txt").write_text("Звонил Фейкертон. Квентин Фейкертон перезвонит.\n", encoding="utf-8")
    run(matter)
    out = outputs(matter)["note-ru.txt.txt"]
    assert "Фейкертон" not in out and "[CLIENT]" in out
