"""Cleared files: scan a document once, clear it, and from then on see only what is new
(ledger.py, ``clear``, ``status``), and the extraction cache's fingerprint. Synthetic data
only: every name, word and file here is invented.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import CONFIG, LETTER, assert_no_secrets, cli, outputs, run

from redact_local import check, ledger, pipeline, publish
from redact_local.errors import SafeError

NAMES = "Quentin Fakerton => CLIENT\nMarisol Testwell => MANAGER\n"
FILES = {
    "letter.txt": "Quentin Fakerton wrote to Marisol Testwell about the lease. The gizmo account is overdue.\n",
    "note.txt": "Marisol Testwell called about the deposit.\n",
    "sub/memo.txt": "Memo for Quentin Fakerton about the parking space.\n",
}
OUTPUTS = ["letter.txt.txt", "note.txt.txt", "sub/memo.txt.txt"]
MEMO = str(Path("sub") / "memo.txt")   # as the manifest keys it: with this system's separator


def _matter(tmp_path, profile: str = "client", files: dict | None = None, names_txt: str = NAMES):
    m = tmp_path / "Matter 060"
    (m / "_redact").mkdir(parents=True)
    (m / "_redact" / "names.txt").write_text(names_txt, encoding="utf-8")
    for name, text in (FILES if files is None else files).items():
        (m / name).parent.mkdir(parents=True, exist_ok=True)
        (m / name).write_text(text, encoding="utf-8")
    run(m, profile)
    return m


def _names(m, change) -> None:
    """Edit names.txt as the user would (``change``: text -> text) and save it."""
    p = m / "_redact" / "names.txt"
    p.write_text(change(p.read_text(encoding="utf-8")), encoding="utf-8")


def _plant(m, text: str, name: str = "letter.txt.txt") -> None:
    """Add text to an output file, as if the run had written it that way: the manifest's hash
    of the output is brought along (clear leaves alone an output someone edited by hand)."""
    out = m / "redacted" / name
    out.write_text(out.read_text(encoding="utf-8") + text, encoding="utf-8")
    path = m / "_redact" / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    for rec in manifest["sources"].values():
        if rec["output"].replace("\\", "/") == name:
            rec["output_sha256"] = ledger.file_hash(out)
    path.write_text(json.dumps(manifest), encoding="utf-8")


def _public(m) -> dict:
    return json.loads((m / "redacted" / ledger.PUBLIC).read_text(encoding="utf-8"))


def _states(m) -> dict:
    c = ledger.overview(m / "_redact").counts()
    return {k: v for k, v in c.items() if v and k != "total"}


def _cleared(tmp_path, profile: str = "client", **kw):
    """A matter run, checked and cleared: every file."""
    m = _matter(tmp_path, profile, **kw)
    check.run_check(m, CONFIG)
    done = ledger.clear(m)
    assert done.cleared_now == done.cleared_total == len(ledger.overview(m / "_redact").outputs) and not done.waiting
    return m


# ── Intervals ──────────────────────────────────────────────────────────────


def test_intervals_merge_and_subtract():
    assert ledger.merge([(5, 9), (1, 3), (3, 4), (8, 12), (20, 20)]) == [[1, 4], [5, 12]]
    assert ledger.subtract([(0, 10), (20, 30)], [(2, 4), (8, 22), (29, 40)]) == [[0, 2], [4, 8], [22, 29]]
    assert ledger.subtract([(0, 10)], []) == [[0, 10]] and ledger.subtract([(3, 7)], [(0, 10)]) == []


def test_state_of_a_file_against_its_record():
    rec = {"sha256": "a", "text_sha256": "t", "name_sha256": "n", "covered": [[0, 5], [10, 20]],
           "name_covered": [[[0, 3]]], "left_in": [], "name_left_in": [[]]}
    entry = {k: rec[k] for k in ("sha256", "text_sha256", "name_sha256", "covered", "name_covered")}
    assert ledger.state_of(None, rec) == (ledger.NEW, False)
    assert ledger.state_of(entry, rec) == (ledger.CLEARED, False)
    assert ledger.state_of(entry, {**rec, "covered": [[0, 30]]}) == (ledger.CLEARED, False)       # more: fine
    assert ledger.state_of(entry, {**rec, "sha256": "b"}) == (ledger.CHANGED, False)
    assert ledger.state_of(entry, {**rec, "text_sha256": "u"}) == (ledger.READ, False)
    assert ledger.state_of(entry, {**rec, "covered": [[0, 5], [10, 14]]}) == (ledger.LESS, False)
    # The place that shows again lies inside a value left in on purpose: still cleared.
    left = {**rec, "covered": [[0, 5], [10, 14]], "left_in": [[12, 25]]}
    assert ledger.state_of(entry, left) == (ledger.CLEARED, True)
    # Only part of it does: re-opened.
    assert ledger.state_of(entry, {**left, "left_in": [[16, 25]]}) == (ledger.LESS, False)
    # A file-name part that was redacted and no longer is.
    assert ledger.state_of(entry, {**rec, "name_covered": [[]]}) == (ledger.LESS, False)
    assert ledger.state_of(entry, {**rec, "name_covered": [[]], "name_left_in": [[[0, 3]]]}) == (ledger.CLEARED, True)
    # Nothing recorded to compare with (a manifest from before, a record cut short): not vouched for.
    assert ledger.state_of(entry, None)[0] == ledger.READ
    assert ledger.state_of(entry, {**rec, "name_covered": []})[0] == ledger.READ


# ── The manifest, the ledger and the public list hold no values ────────────


def test_the_manifest_records_each_source_without_values(tmp_path):
    m = _matter(tmp_path)
    manifest = json.loads((m / "_redact" / "manifest.json").read_text(encoding="utf-8"))
    assert set(manifest["sources"]) == set(manifest["outputs"]) == {"letter.txt", "note.txt", MEMO}
    rec = manifest["sources"]["letter.txt"]
    assert set(rec) == {"sha256", "text_sha256", "name_sha256", "covered", "name_covered", "left_in", "name_left_in",
                        "above_address", "decision", "output", "output_sha256", "copy_sha256", "copy", "copy_basis", "miss_keys"}
    assert rec["copy"] is None and rec["copy_basis"] == ""         # a .txt source has no copy
    text = FILES["letter.txt"]
    assert rec["sha256"] == ledger.file_hash(m / "letter.txt") and len(rec["text_sha256"]) == 64
    assert [text[a:b] for a, b in rec["covered"]] == ["Quentin Fakerton", "Marisol Testwell"]
    assert rec["name_covered"] == [[]] and rec["output"] == "letter.txt.txt"
    assert rec["output_sha256"] == ledger.file_hash(m / "redacted" / "letter.txt.txt") and rec["copy_sha256"] == ""
    assert len(manifest["sources"][MEMO]["name_covered"]) == 2         # a folder part and the file's name
    assert all(len(k) == 12 for r in manifest["sources"].values() for k in r["miss_keys"])
    assert_no_secrets(json.dumps(list(manifest["sources"].values())))
    # A run on one file leaves the other files' records as they were.
    before = dict(manifest["sources"])
    (m / "note.txt").write_text("Marisol Testwell called again about the deposit.\n", encoding="utf-8")
    run(m, target=m / "note.txt")
    after = json.loads((m / "_redact" / "manifest.json").read_text(encoding="utf-8"))["sources"]
    assert after["letter.txt"] == before["letter.txt"] and after["note.txt"]["sha256"] != before["note.txt"]["sha256"]


def test_a_redacted_file_name_is_recorded_and_the_public_list_shows_only_the_redacted_name(tmp_path):
    m = _matter(tmp_path, files={"Quentin_Fakerton letter.txt": LETTER, "plain.txt": "A note about the lease.\n"})
    rec = json.loads((m / "_redact" / "manifest.json").read_text(encoding="utf-8"))["sources"]["Quentin_Fakerton letter.txt"]
    assert rec["name_covered"] == [[[0, len("Quentin Fakerton")]]] and rec["output"] == "[CLIENT] letter.txt.txt"
    proc = cli("check", str(m), "--config", str(CONFIG), cwd=tmp_path)
    done = cli("clear", str(m), "--as-is", cwd=tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Cleared: 2 files (2 cleared in all). Nothing is waiting." in done.stdout
    status = cli("status", str(m), cwd=tmp_path)
    assert status.returncode == 0 and "Files: 2 cleared (not listed), 0 new, 0 reopened" in status.stdout
    assert "Needs your eye: 0 findings in 0 files" in status.stdout
    assert "Open to read now: 2 output files (cleared, nothing open); 0 waiting" in status.stdout
    for p in (proc, done, status):
        assert_no_secrets(p.stdout + p.stderr)
    # What Claude may read: redacted output names and counts.
    raw = (m / "redacted" / ledger.PUBLIC).read_text(encoding="utf-8")
    assert_no_secrets(raw)
    public = json.loads(raw)
    assert public["cleared"] == ["[CLIENT] letter.txt.txt", "plain.txt.txt"] and public["waiting"] == 0
    assert public["checked"] is True and public["files"]["cleared"] == 2
    assert all((m / "redacted" / rel).is_file() for rel in public["cleared"])
    # The ledger: its keys are the originals' names (it is private, like the manifest); nothing else.
    saved = json.loads((m / "_redact" / ledger.LEDGER).read_text(encoding="utf-8"))
    assert set(saved) == {"version", "note", "sources", "misses_seen"} and saved["version"] == 1
    entry = saved["sources"]["Quentin_Fakerton letter.txt"]
    assert set(entry) == {"sha256", "text_sha256", "name_sha256", "covered", "name_covered", "seen", "cleared_at",
                          "build"}
    assert entry["covered"] == rec["covered"] and entry["sha256"] == rec["sha256"]
    assert set(saved["misses_seen"]) >= set(rec["miss_keys"])
    assert_no_secrets(json.dumps([list(saved["sources"].values()), saved["misses_seen"], saved["note"]]))


# ── Clear, then rerun ──────────────────────────────────────────────────────


def test_clear_then_rerun_stays_cleared(tmp_path):
    m = _matter(tmp_path)
    first = _public(m)                                         # no check yet: nothing is listed
    assert (first["checked"], first["cleared"], first["waiting"]) == (False, [], 3)
    res = check.run_check(m, CONFIG)
    assert (res.file_states["cleared"], res.file_states["new"], res.file_states["reopened"]) == (0, 3, 0)
    assert _public(m)["cleared"] == [] and _public(m)["waiting"] == 3 and _public(m)["checked"] is True
    done = ledger.clear(m)
    assert (done.cleared_now, done.cleared_total, done.waiting, done.waiting_findings) == (3, 3, 0, 0)
    assert _public(m)["cleared"] == OUTPUTS and _public(m)["waiting"] == 0
    # Clearing again changes nothing: the records keep the time they were first cleared.
    before = (m / "_redact" / ledger.LEDGER).read_text(encoding="utf-8")
    assert ledger.clear(m).cleared_now == 0 and (m / "_redact" / ledger.LEDGER).read_text(encoding="utf-8") == before
    # A rerun: still cleared, but nothing is listed as open to read until its check has run.
    run(m)
    assert _states(m) == {"cleared": 3}
    assert _public(m)["cleared"] == [] and _public(m)["waiting"] == 3 and _public(m)["checked"] is False
    res = check.run_check(m, CONFIG)
    assert (res.file_states["cleared"], res.file_states["new"], res.file_states["reopened"]) == (3, 0, 0)
    assert _public(m)["cleared"] == OUTPUTS and _public(m)["waiting"] == 0
    # Only clear writes the ledger.
    assert (m / "_redact" / ledger.LEDGER).read_text(encoding="utf-8") == before


def test_a_new_file_waits_and_the_cleared_ones_stay_open_to_read(tmp_path):
    m = _cleared(tmp_path)
    (m / "new.txt").write_text("Quentin Fakerton sent the keys back.\n", encoding="utf-8")
    run(m)
    res = check.run_check(m, CONFIG)
    assert (res.file_states["cleared"], res.file_states["new"], res.file_states["reopened"]) == (3, 1, 0)
    assert _public(m)["cleared"] == OUTPUTS and _public(m)["waiting"] == 1
    assert ledger.clear(m, "new.txt").cleared_now == 1 and _public(m)["waiting"] == 0


def test_more_redaction_stays_cleared(tmp_path):
    m = _cleared(tmp_path)
    assert "gizmo account" in outputs(m)["letter.txt.txt"]
    _names(m, lambda t: t + "VALUE: gizmo account => ACCOUNT\n")
    run(m)
    assert "gizmo account" not in outputs(m)["letter.txt.txt"] and "[ACCOUNT]" in outputs(m)["letter.txt.txt"]
    assert _states(m) == {"cleared": 3}
    check.run_check(m, CONFIG)
    assert _public(m)["cleared"] == OUTPUTS


def test_edited_bytes_reopen_the_file(tmp_path):
    m = _cleared(tmp_path)
    (m / "note.txt").write_text(FILES["note.txt"] + "She asked for a receipt.\n", encoding="utf-8")
    run(m)
    assert _states(m) == {"cleared": 2, "reopened": 1, "changed_on_disk": 1}
    res = check.run_check(m, CONFIG)
    assert ledger.files_line(res.file_states) == ("Files: 2 cleared (not listed), 0 new, 1 reopened "
                                                  "(1 changed on disk, 0 less redacted, 0 read differently)")
    assert _public(m)["cleared"] == ["letter.txt.txt", "sub/memo.txt.txt"] and _public(m)["waiting"] == 1
    # Cleared again, on what it holds now.
    assert ledger.clear(m).cleared_now == 1 and _states(m) == {"cleared": 3}


def test_less_redaction_reopens_the_file(tmp_path):
    m = _cleared(tmp_path, names_txt=NAMES + "VALUE: gizmo account => ACCOUNT\n")
    assert "gizmo account" not in outputs(m)["letter.txt.txt"]
    # The line is deleted: what it redacted is back in view, and nobody decided that file by file.
    _names(m, lambda t: t.replace("VALUE: gizmo account => ACCOUNT\n", ""))
    run(m)
    assert "gizmo account" in outputs(m)["letter.txt.txt"]
    assert _states(m) == {"cleared": 2, "reopened": 1, "less_redacted": 1}
    check.run_check(m, CONFIG)
    assert _public(m)["cleared"] == ["note.txt.txt", "sub/memo.txt.txt"] and _public(m)["waiting"] == 1
    # Redacted again: as it was when it was cleared, so cleared.
    _names(m, lambda t: t + "VALUE: gizmo account => ACCOUNT\n")
    run(m)
    assert _states(m) == {"cleared": 3}


def test_a_commented_out_value_line_reopens(tmp_path):
    # Not one of the decisions the left-in test knows (the opt-in state lists placeholders of
    # found values, and a VALUE line has none there), so it errs toward re-opening.
    m = _cleared(tmp_path, names_txt=NAMES + "VALUE: gizmo account => ACCOUNT\n")
    _names(m, lambda t: t.replace("VALUE: gizmo", "# VALUE: gizmo"))
    run(m)
    assert _states(m) == {"cleared": 2, "reopened": 1, "less_redacted": 1}


def test_text_read_differently_reopens_the_file(tmp_path, monkeypatch):
    from redact_local import extract

    m = _cleared(tmp_path)
    real = extract.extract

    def reread(p):
        ex = real(p)
        ex.text = ex.text.replace("deposit", "dep0sit")        # the same bytes, read another way
        return ex

    monkeypatch.setattr(extract, "extract", reread)
    run(m)
    assert _states(m) == {"cleared": 3}                        # the cached text is used: nothing changed
    monkeypatch.setattr(extract, "EXTRACT_SCHEMA", extract.EXTRACT_SCHEMA + 1)   # bumped on purpose
    run(m)
    assert _states(m) == {"cleared": 2, "reopened": 1, "read_differently": 1}
    assert ledger.overview(m / "_redact").states["note.txt"] == ledger.READ


# ── Values left in on purpose ──────────────────────────────────────────────


def test_a_value_left_in_on_purpose_does_not_reopen(tmp_path):
    # Opt-in: the person the scan found is listed commented out, and redacted until the user
    # saves names.txt. The files are cleared in that state.
    m = _cleared(tmp_path, files={"call.txt": "I spoke with Robert Fakename about the appeal.\n",
                                  "other.txt": "The appeal is due in March.\n"})
    assert "Fakename" not in outputs(m)["call.txt.txt"]
    _names(m, lambda t: t + "\n")                              # saved as it is: the commented line is left in
    result = run(m)
    assert result.left_in == (1, 1) and "Robert Fakename" in outputs(m)["call.txt.txt"]
    view = ledger.overview(m / "_redact")
    assert set(view.states.values()) == {ledger.CLEARED} and view.shows_left == {"call.txt"}
    res = check.run_check(m, CONFIG)
    assert res.file_states["cleared"] == 2 and res.file_states["showing_left_in"] == 1 and not res.findings
    assert _public(m)["cleared"] == ["call.txt.txt", "other.txt.txt"]
    assert _public(m)["files"]["cleared_showing_values_left_in_on_purpose"] == 1
    proc = cli("status", str(m), cwd=tmp_path)
    assert "Files: 2 cleared (not listed), 0 new, 0 reopened" in proc.stdout
    assert "Left in on purpose since they were cleared: 1 cleared file now shows a value" in proc.stdout
    assert_no_secrets(proc.stdout + proc.stderr)
    # Redacted again later (the line uncommented): more redaction, still cleared, nothing to report.
    _names(m, lambda t: t.replace("# Robert Fakename =>", "Robert Fakename =>"))
    run(m)
    view = ledger.overview(m / "_redact")
    assert set(view.states.values()) == {ledger.CLEARED} and not view.shows_left


def test_a_name_redacted_through_its_line_and_then_commented_out_does_not_reopen(tmp_path, monkeypatch):
    # The line was active when the files were cleared, so the names.txt matcher redacted the
    # surname on its own too. Commented out again, no detector finds those places: the key's
    # spellings of the placeholder say they are the value the user left in.
    m = _matter(tmp_path, files={"call.txt": "I spoke with Robert Fakename about the appeal.\nFAKENAME, R. signed.\n"
                                             "The fakename file is closed.\n"})
    _names(m, lambda t: t.replace("# Robert Fakename =>", "Robert Fakename =>"))
    run(m)
    assert "fakename" not in outputs(m)["call.txt.txt"].lower()
    check.run_check(m, CONFIG)
    assert ledger.clear(m, as_is=True).cleared_total == 1
    _names(m, lambda t: t.replace("Robert Fakename =>", "# Robert Fakename =>"))
    run(m)
    out = outputs(m)["call.txt.txt"]
    assert "Robert Fakename" in out and "FAKENAME" in out and "fakename file" in out
    view = ledger.overview(m / "_redact")
    assert view.states == {"call.txt": ledger.CLEARED} and view.shows_left == {"call.txt"}
    # Without the key's spellings, the places only the names.txt line found would re-open it.
    monkeypatch.setattr(pipeline, "_left_in_matchers", lambda registry, left_in: [])
    run(m)
    assert ledger.overview(m / "_redact").states == {"call.txt": ledger.LESS}


@pytest.mark.parametrize("how", ["KEEP line", "keep.txt"])
def test_a_value_marked_keep_does_not_reopen_in_any_profile(tmp_path, how):
    m = _cleared(tmp_path, "strict", files={"call.txt": "I spoke with Robert Fakename about the appeal.\n"})
    assert "Fakename" not in outputs(m)["call.txt.txt"]
    if how == "KEEP line":
        _names(m, lambda t: t + "Robert Fakename => KEEP\n")
    else:
        (m / "_redact" / "keep.txt").write_text("Robert Fakename\n", encoding="utf-8")
    run(m, "strict")
    assert "Robert Fakename" in outputs(m)["call.txt.txt"]
    view = ledger.overview(m / "_redact")
    assert view.states == {"call.txt": ledger.CLEARED} and view.shows_left == {"call.txt"}


# ── Findings in cleared files ──────────────────────────────────────────────


def test_a_seen_finding_is_hidden_and_a_new_one_in_a_cleared_file_is_shown(tmp_path):
    m = _matter(tmp_path)
    _plant(m, "\n[CLIENT], Zelphine signed too.\n")
    res = check.run_check(m, CONFIG)
    assert [f.value for f in res.open] == ["Zelphine"]
    # Without --as-is a file with an open finding waits.
    done = ledger.clear(m, "letter.txt")
    assert (done.cleared_now, done.cleared_total, done.held_back, done.waiting, done.waiting_findings) == (0, 0, 1, 3, 1)
    # The user has read it in check.txt and it is fine: that file is cleared as it is.
    done = ledger.clear(m, "letter.txt", as_is=True)
    assert (done.cleared_now, done.cleared_total, done.waiting, done.waiting_findings) == (1, 1, 2, 0)
    assert _public(m)["cleared"] == ["letter.txt.txt"] and _public(m)["waiting"] == 2
    data = json.loads((m / "_redact" / check.CHECK_JSON).read_text(encoding="utf-8"))
    assert [(f["open"], f["seen_places"]) for f in data["findings"]] == [(False, 1)]      # clear brings it up to date
    # The next check: counted, not listed, not open.
    res = check.run_check(m, CONFIG)
    assert res.open == [] and [f.value for f in res.seen] == ["Zelphine"] and res.findings[0].hidden
    report = res.report.read_text(encoding="utf-8")
    assert "Zelphine" not in report and "Findings you saw when you cleared their files: 1." in report
    data = json.loads(res.data.read_text(encoding="utf-8"))
    assert [(f["value"], f["open"], f["seen_places"], f["places"]) for f in data["findings"]] == [("Zelphine", False, 1, 1)]
    assert _public(m)["cleared"] == ["letter.txt.txt"]
    # The same word beside another person's placeholder in that file is the finding already seen
    # (the key leaves the placeholder out, so a role renamed with 'roles' brings nothing back).
    _plant(m, "[MANAGER], Zelphine noted it.\n")
    res = check.run_check(m, CONFIG)
    assert res.open == [] and len(res.seen) == 2
    assert check._seen_key("neighbour", ("CLIENT", "zelphine")) == check._seen_key("neighbour", ("TENANT", "zelphine"))
    assert check._seen_key("known", ("zelphine",)) != check._seen_key("neighbour", ("CLIENT", "zelphine"))
    # A finding the file didn't have when it was cleared is shown and graded as usual.
    _plant(m, "[CLIENT], Quillby paid the fee.\n[CLIENT] Misc charges were added.\n")
    res = check.run_check(m, CONFIG)
    assert [(f.id, f.value) for f in res.open] == [("F1", "Quillby")] and [f.value for f in res.low] == ["Misc"]
    assert {f.value for f in res.seen} == {"Zelphine"} and [f.id for f in res.seen] == ["F3", "F4"]
    report = res.report.read_text(encoding="utf-8")
    assert "value: 'Quillby'" in report and "value: 'Zelphine'" not in report
    assert _public(m)["cleared"] == [] and _public(m)["waiting"] == 3
    status = ledger.status(m)
    assert (status.open_findings, status.open_files, status.listed, status.waiting) == (1, 1, 0, 3)
    # The same word in a file that is not cleared is a place nobody has seen: the finding is
    # listed with that place only.
    _plant(m, "\n[CLIENT], Zelphine wrote.\n", "note.txt.txt")
    res = check.run_check(m, CONFIG)
    partly = next(f for f in res.open if f.value == "Zelphine")
    assert (partly.placeholder, len(partly.hits), partly.seen_places, len(partly.places())) == ("CLIENT", 2, 1, 1)
    block = res.report.read_text(encoding="utf-8").split("value: 'Zelphine'", 1)[1].split("\n\n", 1)[0]
    assert block.count("found in") == 1 and "found in note.txt.txt" in block
    assert "plus 1 place(s) in cleared files" in block
    # check --all lists everything, and opens nothing more.
    everything = check.run_check(m, CONFIG, show_all=True)
    assert [f.value for f in everything.open] == [f.value for f in res.open] and len(everything.seen) == 1
    report = everything.report.read_text(encoding="utf-8")
    assert "SEEN WHEN THEIR FILES WERE CLEARED (1)" in report and "(seen when that file was cleared)" in report


def test_a_new_known_value_in_a_cleared_file_is_shown(tmp_path):
    # No planting here: a document added later brings a person into the key, and a file cleared
    # earlier turns out to hold that name where no detector saw it (run together, lower case).
    m = _cleared(tmp_path, files={**FILES, "old.txt": "Filed under robertfakename last year.\n"})
    assert "robertfakename" in outputs(m)["old.txt.txt"]
    (m / "new.txt").write_text("I spoke with Robert Fakename about the appeal.\n", encoding="utf-8")
    run(m)
    assert _states(m) == {"cleared": 4, "new": 1}
    res = check.run_check(m, CONFIG)
    assert [(f.kind, f.grade, [h.file for h in f.hits]) for f in res.open] == [("known", "eye", ["old.txt.txt"])]
    assert not res.seen
    # The cleared file with something new in it is not open to read until the user has dealt with it.
    assert _public(m)["cleared"] == OUTPUTS and _public(m)["waiting"] == 2
    done = ledger.clear(m)
    assert (done.cleared_now, done.held_back, done.waiting, done.waiting_findings) == (1, 1, 1, 1)


def test_clear_refuses_unless_the_check_is_of_the_current_output(tmp_path):
    m = _matter(tmp_path)
    with pytest.raises(SafeError, match="No check results"):
        ledger.clear(m)
    check.run_check(m, CONFIG)
    run(m)                                                     # a rerun, and no check since
    with pytest.raises(SafeError, match="changed since the check you read"):
        ledger.clear(m)
    assert not (m / "_redact" / ledger.LEDGER).exists()
    check.run_check(m, CONFIG)
    _plant(m, "\nmore text\n")                                 # the output edited since the check
    with pytest.raises(SafeError, match="changed since the check you read"):
        ledger.clear(m)
    res = check.run_check(m, CONFIG)
    # A check that couldn't read a copy back, or one from before findings recorded their files.
    data = json.loads(res.data.read_text(encoding="utf-8"))
    res.data.write_text(json.dumps({**data, "copies_unreadable": 1}), encoding="utf-8")
    with pytest.raises(SafeError, match="couldn't read a redacted copy back"):
        ledger.clear(m)
    res.data.write_text(json.dumps({**data, "findings": [{"id": "F1", "kind": "known"}]}), encoding="utf-8")
    with pytest.raises(SafeError, match="older version"):
        ledger.clear(m)
    res.data.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(SafeError, match="isn't inside this matter"):
        ledger.clear(m, tmp_path)
    assert ledger.clear(m).cleared_now == 3
    # A damaged ledger: nothing counts as cleared, and clear won't write over it.
    (m / "_redact" / ledger.LEDGER).write_text("{not json", encoding="utf-8")
    assert _states(m) == {"new": 3, "ledger_unreadable": True}
    res = check.run_check(m, CONFIG)
    assert _public(m)["cleared"] == [] and _public(m)["waiting"] == 3
    with pytest.raises(SafeError, match="could not be read"):
        ledger.clear(m)


def test_clear_takes_a_file_or_a_subfolder(tmp_path):
    m = _matter(tmp_path)
    check.run_check(m, CONFIG)
    assert ledger.clear(m, "sub").cleared_now == 1 and _states(m) == {"cleared": 1, "new": 2}
    assert _public(m)["cleared"] == ["sub/memo.txt.txt"] and _public(m)["waiting"] == 2
    assert ledger.clear(m, str(m / "letter.txt")).cleared_total == 2
    assert ledger.clear(m / "note.txt").cleared_total == 3          # as run takes a path inside the matter


def test_a_finding_in_a_redacted_copy_belongs_to_its_source_file(tmp_path):
    import docx

    m = tmp_path / "Matter 061"
    (m / "_redact").mkdir(parents=True)
    (m / "_redact" / "names.txt").write_text(NAMES, encoding="utf-8")
    d = docx.Document()
    d.add_paragraph("Form for Quentin Fakerton about the lease.")
    d.save(str(m / "form.docx"))
    (m / "note.txt").write_text(FILES["note.txt"], encoding="utf-8")
    run(m)
    check.run_check(m, CONFIG)
    assert ledger.clear(m).cleared_total == 2 and _public(m)["cleared"] == ["form.docx.txt", "note.txt.txt"]
    view = ledger.overview(m / "_redact")
    assert view.source_of("copies\\form.docx") == view.source_of("copies\\form.docx [metadata]") == "form.docx"
    assert view.source_of("form.docx.txt") == "form.docx" and view.source_of("copies\\other.docx") is None
    # Something the copy holds that nobody has seen: the file's text output is not open to read
    # either, though the text itself has nothing new.
    copy = m / "_redact" / "copies" / "form.docx"
    changed = docx.Document(str(copy))
    changed.add_paragraph("Signed: Quentin Fakerton")
    changed.save(str(copy))
    res = check.run_check(m, CONFIG)
    assert res.open and all(h.file.startswith("copies") for f in res.open for h in f.hits)
    assert _public(m)["cleared"] == ["note.txt.txt"] and _public(m)["waiting"] == 1
    assert ledger.clear(m).held_back == 1
    # Cleared as it is: those findings are then seen for that file, copy and all.
    assert ledger.clear(m, as_is=True).waiting == 0
    res = check.run_check(m, CONFIG)
    assert res.open == [] and res.seen and _public(m)["cleared"] == ["form.docx.txt", "note.txt.txt"]


def test_an_output_edited_by_hand_is_not_cleared(tmp_path):
    # The next run would write the file again without the edit: not what the user looked at.
    m = _matter(tmp_path)
    out = m / "redacted" / "note.txt.txt"
    out.write_text(out.read_text(encoding="utf-8").replace("deposit", "[taken out by hand]"), encoding="utf-8")
    check.run_check(m, CONFIG)
    done = ledger.clear(m, as_is=True)
    assert (done.cleared_now, done.edited, done.waiting) == (2, 1, 1) and _states(m) == {"cleared": 2, "new": 1}
    assert _public(m)["cleared"] == ["letter.txt.txt", "sub/memo.txt.txt"]
    proc = cli("clear", str(m), cwd=tmp_path)
    assert proc.returncode == 0 and "1 file not cleared: the output was edited by hand" in proc.stdout


def test_a_stray_text_file_in_the_output_folder_counts_as_waiting(tmp_path):
    m = _cleared(tmp_path)
    (m / "redacted" / "left behind.txt").write_text("An earlier output nobody removed.\n", encoding="utf-8")
    check.run_check(m, CONFIG)
    assert _public(m)["cleared"] == OUTPUTS and _public(m)["waiting"] == 1
    assert ledger.status(m).waiting == 1


# ── publish ────────────────────────────────────────────────────────────────


def test_publish_waits_only_on_open_findings(tmp_path):
    m = _matter(tmp_path)
    _names(m, lambda t: t + "\n")                              # the user's save
    run(m)
    _plant(m, "\n[CLIENT], Zelphine signed too.\n")
    check.run_check(m, CONFIG)
    with pytest.raises(SafeError, match="1 finding"):
        publish.publish(m, tmp_path / "Published")
    ledger.clear(m, as_is=True)
    # The list of cleared outputs is not part of what check fingerprints: clear wrote it, and
    # publish still sees the output that was checked.
    done = publish.publish(m, tmp_path / "Published")
    assert (done.published, done.findings_seen, done.findings_reviewed, done.findings_low) == (3, 1, 0, 0)
    side = json.loads((tmp_path / "Published" / "redact-local.json").read_text(encoding="utf-8"))
    assert side["last_publish"]["check_findings_seen_when_cleared"] == 1
    assert not (tmp_path / "Published" / ledger.PUBLIC).exists()
    assert publish.publish(m, tmp_path / "Published").findings_seen == 1 and check.run_check(m, CONFIG).open == []
    # A check.json from before the field: today's rule (every finding not reviewed, not graded low).
    path = m / "_redact" / check.CHECK_JSON
    data = json.loads(path.read_text(encoding="utf-8"))
    for f in data["findings"]:
        del f["open"]
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(SafeError, match="neither fixed nor marked reviewed"):
        publish.publish(m, tmp_path / "Published")


# ── Strict (voter data) ────────────────────────────────────────────────────


def test_strict_hides_nothing_until_the_user_clears(tmp_path):
    m = _matter(tmp_path, "strict")
    _plant(m, "\n[CLIENT], Zelphine signed too.\n[CLIENT] Misc charges were added.\n")
    for _again in range(2):                                    # however often it is checked
        res = check.run_check(m, CONFIG)
        assert res.review == "full" and len(res.open) == 2 and not res.seen and not res.low
        assert _states(m) == {"new": 3} and _public(m)["cleared"] == []
    # Nothing clears a file with an open finding unless the user says so.
    assert ledger.clear(m).held_back == 1 and _states(m) == {"cleared": 2, "new": 1}
    assert len(check.run_check(m, CONFIG).open) == 2
    ledger.clear(m, as_is=True)
    res = check.run_check(m, CONFIG)
    assert res.review == "full" and res.open == [] and len(res.seen) == 2
    # A new finding in the cleared file is open, as every finding is in a full review.
    _plant(m, "[CLIENT] Transmision work was done.\n")
    res = check.run_check(m, CONFIG)
    assert [f.value for f in res.open] == ["Transmision"] and res.open[0].grade == "eye"


# ── The console ────────────────────────────────────────────────────────────


def test_console_lines_for_check_clear_and_status(tmp_path):
    m = _matter(tmp_path)
    _plant(m, "\n[CLIENT], Zelphine signed too.\n")
    proc = cli("check", str(m), "--config", str(CONFIG), cwd=tmp_path)
    assert proc.returncode == 5 and "Files: 0 cleared, 3 new, 0 reopened" in proc.stdout
    assert "Needs your eye: 1 finding in 1 file" in proc.stdout
    assert "Once you have reviewed the 3 files not cleared yet: redact-local clear" in proc.stdout
    done = cli("clear", str(m), cwd=tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert ("Cleared: 2 files (2 cleared in all). Still waiting: 1 file with 1 finding that needs your eye."
            in done.stdout)
    assert "--as-is" in done.stdout
    status = cli("status", str(m), cwd=tmp_path)
    assert "Files: 2 cleared (not listed), 1 new, 0 reopened" in status.stdout
    assert "Needs your eye: 1 finding in 1 file" in status.stdout
    assert "Open to read now: 2 output files (cleared, nothing open); 1 waiting" in status.stdout
    as_is = cli("clear", str(m), "letter.txt", "--as-is", cwd=tmp_path)
    assert "Cleared: 1 file (3 cleared in all). Nothing is waiting." in as_is.stdout
    again = cli("check", str(m), "--config", str(CONFIG), cwd=tmp_path)
    assert again.returncode == 0, again.stdout + again.stderr
    assert "Files: 3 cleared (not listed), 0 new, 0 reopened" in again.stdout
    assert "Needs your eye: 0 findings in 0 files" in again.stdout
    assert "Seen when you cleared their files: 1 finding" in again.stdout and "Nothing new found" in again.stdout
    assert "Capitalized words next to a person's placeholder: 0" in again.stdout
    everything = cli("check", str(m), "--config", str(CONFIG), "--all", cwd=tmp_path)
    assert everything.returncode == 0 and "(seen when cleared)" in everything.stdout
    # After a run nothing has been checked: status says so, and the run prints the Files line.
    (m / "note.txt").write_text(FILES["note.txt"] + "She asked for a receipt.\n", encoding="utf-8")
    rerun = cli("run", str(m), "--config", str(CONFIG), "--no-check", cwd=tmp_path)
    line = "Files: 2 cleared (not listed), 0 new, 1 reopened (1 changed on disk, 0 less redacted, 0 read differently)"
    assert line in rerun.stdout
    status = cli("status", str(m), cwd=tmp_path)
    assert line in status.stdout and "Needs your eye: not known." in status.stdout
    assert "Open to read now: 0 output files (cleared, nothing open); 3 waiting" in status.stdout
    refused = cli("clear", str(m), cwd=tmp_path)
    assert refused.returncode == 1 and "changed since the check you read" in refused.stderr
    # A full run checks its own output: the same lines, in its check section.
    full = cli("run", str(m), "--config", str(CONFIG), cwd=tmp_path)
    assert full.returncode == 0, full.stdout + full.stderr
    assert line in full.stdout.split("Check (run as part of this run):")[1]
    for p in (proc, done, status, as_is, again, everything, rerun, refused, full):
        assert_no_secrets(p.stdout + p.stderr)


def test_status_loads_no_model(tmp_path):
    m = _cleared(tmp_path)
    code = ("import sys\nfrom redact_local import cli\ncode = cli.main(['status', sys.argv[1]])\n"
            "heavy = sorted(n for n in ('spacy', 'presidio_analyzer', 'rapidocr_onnxruntime', 'onnxruntime') "
            "if n in sys.modules)\nprint('LOADED', heavy, code)\n")
    proc = subprocess.run([sys.executable, "-I", "-c", code, str(m)], capture_output=True, text=True, timeout=120)
    assert "LOADED [] 0" in proc.stdout, proc.stdout + proc.stderr
    assert "Files: 3 cleared (not listed), 0 new, 0 reopened" in proc.stdout
    with pytest.raises(SafeError, match="no redacted output yet"):
        ledger.status(tmp_path)


# ── The extraction cache's fingerprint ─────────────────────────────────────


def test_the_fingerprint_follows_the_schema_and_the_ocr_models_not_the_version(tmp_path, monkeypatch):
    from redact_local import extract

    first = pipeline._extractor_fingerprint()
    monkeypatch.setattr(pipeline, "__version__", "99.0.0")
    assert pipeline._extractor_fingerprint() == first
    monkeypatch.setattr(extract, "EXTRACT_SCHEMA", extract.EXTRACT_SCHEMA + 1)
    bumped = pipeline._extractor_fingerprint()
    assert bumped != first and pipeline._earlier_fingerprints() == ()
    monkeypatch.undo()
    assert extract.EXTRACT_SCHEMA == 7 and "rapidocr-onnxruntime" in extract.ocr_models_id()
    monkeypatch.setenv("REDACT_LOCAL_MODELS", str(tmp_path / "no models here"))
    without = pipeline._extractor_fingerprint()
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / extract.CYRILLIC_MODEL).write_bytes(b"not a model")
    monkeypatch.setenv("REDACT_LOCAL_MODELS", str(tmp_path / "models"))
    assert pipeline._extractor_fingerprint() != without and "cyrillic none" not in extract.ocr_models_id()


def test_a_cache_entry_written_by_0_4_0_is_taken_over_not_read_again(tmp_path, monkeypatch):
    import hashlib
    import pickle

    from redact_local import extract

    src = tmp_path / "letter.txt"
    src.write_text("Quentin Fakerton wrote about the lease.\n", encoding="utf-8")
    cache = tmp_path / "cache"
    cache.mkdir()
    old, schema = pipeline._earlier_fingerprints()[6]   # [0] to [5]: schema 6's to 1's (test_searchable_scan.py)
    assert len(pipeline._earlier_fingerprints()) == 8 and schema == 1 and old != pipeline._extractor_fingerprint()
    old_key = hashlib.sha256(old.encode() + src.read_bytes()).hexdigest()
    with (cache / f"{old_key}.pkl").open("wb") as fh:
        pickle.dump(extract.extract(src), fh)
    calls = []
    real = extract.extract
    monkeypatch.setattr(extract, "extract", lambda p: calls.append(p) or real(p))
    used: set[str] = set()
    ex = pipeline._extract_cached(src, cache, pipeline._extractor_fingerprint(), used)
    assert not calls and "lease" in ex.text
    assert [p.stem for p in cache.glob("*.pkl")] == list(used) != [old_key]         # renamed to today's key
    # Under any other schema an old entry is not recognized: the file is read again.
    with (cache / f"{old_key}.pkl").open("wb") as fh:
        pickle.dump(ex, fh)
    monkeypatch.setattr(extract, "EXTRACT_SCHEMA", 8)
    pipeline._extract_cached(src, cache, pipeline._extractor_fingerprint(), set())
    assert len(calls) == 1 and (cache / f"{old_key}.pkl").is_file()
