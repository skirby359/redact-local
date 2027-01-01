"""A name corrected in names.txt keeps its placeholder, and drafts written with it restore the
corrected name. Where the tool can't tell that it is the same person, it says so."""

from __future__ import annotations

import pytest

from conftest import cli, outputs, run
from redact_local import check, names, restore
from redact_local.placeholders import Registry

WRONG, RIGHT = "Quentin Fakertn", "Quentin Fakerton"


def _names(matter, body: str) -> None:
    (matter / "_redact" / "names.txt").write_text(body, encoding="utf-8")


def _registry(matter) -> Registry:
    return Registry(matter / "_redact" / "key.csv")


def _restored(matter, tmp_path, text: str) -> str:
    draft = tmp_path / "draft.txt"
    draft.write_text(text, encoding="utf-8")
    return restore.restore(draft, matter).output.read_text(encoding="utf-8")


def _start(matter, body: str, text: str = f"{WRONG} signed. Later {RIGHT} paid.") -> None:
    _names(matter, body)
    (matter / "a.txt").write_text(text, encoding="utf-8")
    run(matter)


def _lines(matter) -> dict[int, str]:
    return check.current_lines(matter / "_redact" / "names.txt", _registry(matter))


# ── the same person ────────────────────────────────────────────────────────

def test_corrected_first_name_keeps_the_role_placeholder(matter, tmp_path):
    _start(matter, f"{WRONG} | {RIGHT} => BUYER\n")
    first = outputs(matter)["a.txt.txt"]
    assert "[BUYER] signed" in first and _restored(matter, tmp_path, "[BUYER]") == WRONG

    _names(matter, f"{RIGHT} | {WRONG} => BUYER\n")
    result = run(matter)
    assert outputs(matter)["a.txt.txt"].split("\n\n", 1)[-1] == first.split("\n\n", 1)[-1]
    assert _restored(matter, tmp_path, "[BUYER]") == RIGHT
    assert result.renamed == [("BUYER", 1)] and result.relabeled == []
    assert "BUYER-2" not in _registry(matter).primary

    # Said once: the next run has nothing new to report, and nothing moves.
    again = run(matter)
    assert again.renamed == [] and again.relabeled == []
    assert _restored(matter, tmp_path, "[BUYER]") == RIGHT


def test_corrected_spelling_that_no_document_has(matter, tmp_path):
    _start(matter, f"{WRONG} => BUYER\n", f"{WRONG} signed.")
    _names(matter, f"{RIGHT} | {WRONG} => BUYER\n")
    run(matter)
    run(matter)
    assert "[BUYER] signed" in outputs(matter)["a.txt.txt"]
    assert _restored(matter, tmp_path, "[BUYER]") == RIGHT


@pytest.mark.parametrize("fuller", ["Quentin Fakerton", "Quentin Q. Fakerton"])
def test_a_fuller_name_on_the_line_keeps_the_placeholder(matter, tmp_path, fuller):
    # What the run tells the user to do with the CLIENT line it seeds from the folder's name.
    _start(matter, "Fakerton => CLIENT\n", "Fakerton signed.")
    _names(matter, f"{fuller} => CLIENT\n")
    result = run(matter)
    assert "[CLIENT] signed" in outputs(matter)["a.txt.txt"] and result.relabeled == []
    assert _restored(matter, tmp_path, "[CLIENT]") == fuller


def test_corrected_name_without_a_role(matter, tmp_path):
    _start(matter, f"{WRONG}\n", f"{WRONG} signed.")
    assert "[PERSON-1] signed" in outputs(matter)["a.txt.txt"]
    _names(matter, f"{RIGHT} | {WRONG}\n")
    for _ in range(2):
        run(matter)
        assert "[PERSON-1] signed" in outputs(matter)["a.txt.txt"]
        assert _restored(matter, tmp_path, "[PERSON-1]") == RIGHT
        assert _lines(matter) == {1: "PERSON-1"}


def test_earlier_placeholder_restores_the_name_its_line_now_starts_with(matter, tmp_path):
    # [PERSON-1] was in drafts before the line got a role and the right spelling.
    _start(matter, f"{WRONG}\n", f"{WRONG} signed.")
    _names(matter, f"{RIGHT} | {WRONG} => BUYER\n")
    run(matter)
    assert "[BUYER] signed" in outputs(matter)["a.txt.txt"]
    assert _restored(matter, tmp_path, "[PERSON-1] and [BUYER]") == f"{RIGHT} and {RIGHT}"


def test_corrected_value_line(matter, tmp_path):
    _start(matter, "VALUE: Fakerton Widgt Works => EMPLOYER\n", "Hired by Fakerton Widgt Works.")
    _names(matter, "VALUE: Fakerton Widget Works | Fakerton Widgt Works => EMPLOYER\n")
    run(matter)
    assert "[EMPLOYER]" in outputs(matter)["a.txt.txt"]
    assert _restored(matter, tmp_path, "[EMPLOYER]") == "Fakerton Widget Works"


# ── people who share a role ────────────────────────────────────────────────

def test_people_who_share_a_role_and_a_surname_are_never_swapped(matter, tmp_path):
    _start(matter, "Pat Staffer | Staffer => STAFF\nSam Staffer | Staffer => STAFF\n",
           "Pat Staffer met Sam Staffer.")
    assert "[STAFF-1] met [STAFF-2]" in outputs(matter)["a.txt.txt"]
    # Sam's line is corrected and moved above Pat's.
    _names(matter, "Samuel Staffer | Sam Staffer | Staffer => STAFF\nPat Staffer | Staffer => STAFF\n")
    result = run(matter)
    assert "[STAFF-1] met [STAFF-2]" in outputs(matter)["a.txt.txt"]
    assert _restored(matter, tmp_path, "[STAFF-1], [STAFF-2]") == "Pat Staffer, Samuel Staffer"
    assert result.renamed == [("STAFF-2", 1)] and result.relabeled == []


def test_old_name_on_two_lines_is_not_given_to_either(matter, tmp_path):
    _start(matter, "Staffer => STAFF\n", "Staffer met. Pat Staffer and Sam Staffer left.")
    _names(matter, "Pat Staffer | Staffer => STAFF\nSam Staffer | Staffer => STAFF\n")
    result = run(matter)
    assert "[STAFF-2] and [STAFF-3] left" in outputs(matter)["a.txt.txt"]
    assert _restored(matter, tmp_path, "[STAFF]") == "Staffer"
    assert result.relabeled == [(1, "STAFF-2", ["STAFF"]), (2, "STAFF-3", ["STAFF"])] and result.renamed == []


def test_someone_else_on_the_line_gets_a_new_placeholder_and_it_is_reported(matter, tmp_path):
    _start(matter, "Quentin Fakerton => BUYER\n", "Quentin Fakerton met Marisol Testwell.")
    _names(matter, "Marisol Testwell => BUYER\n")
    result = run(matter)
    assert "[BUYER-2]" in outputs(matter)["a.txt.txt"]
    assert _restored(matter, tmp_path, "[BUYER], [BUYER-2]") == "Quentin Fakerton, Marisol Testwell"
    assert result.relabeled == [(1, "BUYER-2", ["BUYER"])] and result.renamed == []


def test_adding_a_second_person_to_a_role_is_not_reported(matter):
    _start(matter, "Pat Staffer => STAFF\n", "Pat Staffer met Sam Staffer.")
    _names(matter, "Pat Staffer => STAFF\nSam Staffer => STAFF\n")
    result = run(matter)
    assert result.relabeled == [] and result.renamed == []


# ── edited in place, and matters already split ─────────────────────────────

def test_edited_in_place_is_reported_and_the_old_spelling_mends_it(matter, tmp_path):
    _start(matter, f"{WRONG} => BUYER\n")
    _names(matter, f"{RIGHT} => BUYER\n")
    result = run(matter)
    assert result.relabeled == [(1, "BUYER-2", ["BUYER"])]
    assert _restored(matter, tmp_path, "[BUYER], [BUYER-2]") == f"{WRONG}, {RIGHT}"
    assert _lines(matter) == {1: "BUYER-2"}

    # Drafts may use [BUYER-2] by now, so it keeps its number. [BUYER] gets the right name.
    _names(matter, f"{RIGHT} | {WRONG} => BUYER\n")
    result = run(matter)
    assert "[BUYER-2] signed" in outputs(matter)["a.txt.txt"]
    assert _restored(matter, tmp_path, "[BUYER], [BUYER-2]") == f"{RIGHT}, {RIGHT}"
    assert result.renamed == [("BUYER", 1)] and result.relabeled == []
    assert _lines(matter) == {1: "BUYER-2"}
    again = run(matter)
    assert again.renamed == [] and again.relabeled == [] and _lines(matter) == {1: "BUYER-2"}
    assert "[BUYER-2] signed" in outputs(matter)["a.txt.txt"]

    # A later correction reaches both, though the line no longer lists what [BUYER] stood for.
    _names(matter, f"Quentin Q. Fakerton | {RIGHT} => BUYER\n")
    run(matter)
    assert _lines(matter) == {1: "BUYER-2"}
    assert _restored(matter, tmp_path, "[BUYER], [BUYER-2]") == "Quentin Q. Fakerton, Quentin Q. Fakerton"

    # A new person in the role never gets the number of either.
    _names(matter, f"Quentin Q. Fakerton | {RIGHT} => BUYER\nMarisol Testwell => BUYER\n")
    run(matter)
    assert _lines(matter) == {1: "BUYER-2", 2: "BUYER-3"}


def test_two_lines_joined_into_one_settle_on_one_placeholder(matter, tmp_path):
    _start(matter, f"{RIGHT} => STAFF\n{WRONG} => STAFF\n")
    assert "[STAFF-2] signed. Later [STAFF-1] paid" in outputs(matter)["a.txt.txt"]
    _names(matter, f"{RIGHT} | {WRONG} => STAFF\n")
    for _ in range(3):
        result = run(matter)
        assert "[STAFF-1] signed. Later [STAFF-1] paid" in outputs(matter)["a.txt.txt"]
        assert result.relabeled == [] and _lines(matter) == {1: "STAFF-1"}
        assert _restored(matter, tmp_path, "[STAFF-1], [STAFF-2]") == f"{RIGHT}, {RIGHT}"


def test_a_line_that_loses_its_role_goes_back_to_its_person_number(matter, tmp_path):
    _start(matter, f"{WRONG}\n", f"{WRONG} signed.")
    _names(matter, f"{RIGHT} | {WRONG} => BUYER\n")
    run(matter)
    _names(matter, f"{RIGHT} | {WRONG}\n")
    for _ in range(2):
        run(matter)
        assert "[PERSON-1] signed" in outputs(matter)["a.txt.txt"] and _lines(matter) == {1: "PERSON-1"}
    assert _restored(matter, tmp_path, "[PERSON-1], [BUYER]") == f"{RIGHT}, {RIGHT}"


def test_where_and_roles_use_the_placeholder_the_run_used(matter):
    _start(matter, f"{WRONG} => BUYER\n")
    _names(matter, f"{RIGHT} => BUYER\n")
    run(matter)
    out = cli("where", str(matter), "BUYER-2").stdout
    assert "BUYER-2: names.txt line 1 (active" in out
    assert cli("roles", str(matter), "BUYER-2=OWNER").returncode == 0
    assert names.parse(matter / "_redact" / "names.txt").entries[0].role == "OWNER"


def test_console_reports_labels_and_lines_never_names(matter):
    _start(matter, f"{WRONG} => BUYER\nMarisol Testwel => SELLER\n", f"{WRONG} met Marisol Testwel.")
    _names(matter, f"# a note\n{RIGHT} | {WRONG} => BUYER\nMarisol Testwell => SELLER\n")
    proc = cli("run", str(matter))
    assert proc.returncode in (0, 5), proc.stderr
    assert "[BUYER] (line 2)" in proc.stdout
    assert "line 3 is now [SELLER-2], not [SELLER]" in proc.stdout
    for word in ("fakert", "quentin", "marisol", "testwel"):
        assert word not in (proc.stdout + proc.stderr).lower()
