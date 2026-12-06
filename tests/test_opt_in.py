"""Opt-in redaction (the ``client`` profile): names.txt lists what the scan found, and only
the lines the user uncomments are redacted. Synthetic data only."""

from __future__ import annotations

import json

from conftest import CONFIG, OTHER, PHONE, SSN, assert_no_secrets, cli, outputs, run

from redact_local import check, names

TEXT = f"I spoke with {OTHER} yesterday. Call {PHONE}. SSN {SSN}.\n"
SECOND = "Zelda Mockingham joined the call later.\n"


def _matter(tmp_path, text: str = TEXT):
    m = tmp_path / "Matter 020"
    m.mkdir()
    (m / "letter.txt").write_text(text, encoding="utf-8")
    return m, m / "_redact" / "names.txt"


def _out(m) -> str:
    return "\n".join(outputs(m).values())


def _user_edit(names_txt, old: str, new: str) -> None:
    body = names_txt.read_text(encoding="utf-8")
    assert old in body
    names_txt.write_text(body.replace(old, new), encoding="utf-8")


def _line(names_txt, needle: str) -> str:
    return next(line for line in names_txt.read_text(encoding="utf-8").splitlines() if needle in line)


def test_first_run_lists_everything_and_redacts_everything(tmp_path):
    m, names_txt = _matter(tmp_path)
    result = run(m)
    assert result.opt_in and result.left_in == (0, 0) and result.pending == result.names_suggested >= 3
    body = names_txt.read_text(encoding="utf-8")
    assert names.OPT_IN_MARK in body
    assert f"# {OTHER} =>" in body and "[PHONE-1]" in body and "[SSN-1]" in body
    # The most sensitive group is listed first.
    assert body.index("# Government and account numbers:") < body.index("# People:") < body.index("# Phone numbers:")
    out = _out(m)
    assert OTHER not in out and "555-0142" not in out and SSN not in out
    assert (m / "_redact" / names.STATE_NAME).is_file()


def test_unedited_names_txt_keeps_everything_redacted_on_a_rerun(tmp_path):
    m, names_txt = _matter(tmp_path)
    run(m)
    before = names_txt.read_text(encoding="utf-8")
    result = run(m)
    assert names_txt.read_text(encoding="utf-8") == before and result.names_suggested == 0
    assert result.left_in == (0, 0) and result.pending == 1        # the person; identifiers are chosen
    out = _out(m)
    assert OTHER not in out and "555-0142" not in out and SSN not in out


def test_after_the_user_saves_only_uncommented_lines_are_redacted(tmp_path):
    m, names_txt = _matter(tmp_path)
    run(m)
    _user_edit(names_txt, f"# {OTHER} =>", f"{OTHER} => WITNESS")
    assert not _line(names_txt, "[SSN-1]").startswith("#")    # identifier lines are listed uncommented
    phone_line = _line(names_txt, "[PHONE-1]")
    _user_edit(names_txt, phone_line, f"# {phone_line}")     # the user comments one out to leave it in
    result = run(m)
    out = _out(m)
    assert "[WITNESS]" in out and "Fakename" not in out      # uncommented person: redacted
    assert "[SSN-1]" in out and SSN not in out               # uncommented identifier: redacted
    assert "555-0142" in out and "[PHONE-1]" not in out      # left commented: left in
    assert result.left_in == (1, 1) and result.pending == 0
    assert result.summary["names_txt"]["left_in"] == {"occurrences": 1, "values": 1}
    # An uncommented identifier line is decided by its note: no name matcher is built from it.
    nf = names.parse(names_txt)
    assert "SSN-1" in nf.selected and [e.role for e in nf.entries] == ["WITNESS"]


def test_values_found_later_stay_redacted_until_the_user_saves_again(tmp_path):
    m, names_txt = _matter(tmp_path)
    run(m)
    _user_edit(names_txt, f"# {OTHER} =>", f"{OTHER} =>")
    phone_line = _line(names_txt, "[PHONE-1]")
    _user_edit(names_txt, phone_line, f"# {phone_line}")
    run(m)
    (m / "second.txt").write_text(SECOND, encoding="utf-8")
    result = run(m)
    body = names_txt.read_text(encoding="utf-8")
    assert result.names_suggested == 1 and result.pending == 1
    assert "# NEW on " in body and "# Zelda Mockingham =>" in body
    out = _out(m)
    assert "Mockingham" not in out          # new: redacted although its line is commented out
    assert "555-0142" in out                # seen earlier and left commented: still left in
    # Unchanged names.txt: still pending on the next run.
    assert run(m).pending == 1 and "Mockingham" not in _out(m)
    # Any save by the user settles it.
    _user_edit(names_txt, "# NEW on ", "# Seen, was new on ")
    assert run(m).pending == 0
    assert "Zelda Mockingham" in _out(m)


def test_roles_and_adopt_do_not_count_as_the_users_save(tmp_path):
    m, names_txt = _matter(tmp_path)
    run(m)
    ph = names.note_placeholder(_line(names_txt, f"# {OTHER} =>"))
    proc = cli("roles", str(m), f"{ph}=WITNESS", cwd=tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert_no_secrets(proc.stdout + proc.stderr)
    assert _line(names_txt, OTHER).startswith(OTHER)         # the tool uncommented it
    result = run(m)
    out = _out(m)
    assert "[WITNESS]" in out
    assert "555-0142" not in out and SSN not in out          # nothing was released by the tool's edit
    assert result.left_in == (0, 0)


def test_keep_and_commented_lines_agree(tmp_path):
    m, names_txt = _matter(tmp_path)
    run(m)
    _user_edit(names_txt, f"# {OTHER} =>", f"{OTHER} => KEEP")
    run(m)
    assert OTHER in _out(m) and "555-0142" not in _out(m)         # an identifier stays redacted unless kept


def test_a_matter_from_before_opt_in_stays_redacted_until_converted(tmp_path):
    m, names_txt = _matter(tmp_path)
    run(m, "strict")                                         # as an earlier version left it
    assert not (m / "_redact" / names.STATE_NAME).exists()
    _user_edit(names_txt, "# People the scan found", "# (edited) People the scan found")
    result = run(m)
    assert result.legacy_names and not result.opt_in
    assert OTHER not in _out(m) and "555-0142" not in _out(m)
    proc = cli("run", str(m), "--config", str(CONFIG), cwd=tmp_path)
    assert_no_secrets(proc.stdout + proc.stderr)
    assert "written before opt-in" in proc.stdout and "--convert" in proc.stdout

    result = run(m, convert=True)
    assert result.opt_in and not result.legacy_names and result.left_in == (0, 0) and result.pending >= 1
    assert OTHER not in _out(m) and "555-0142" not in _out(m)    # converted: all pending
    assert "[PHONE-1]" in names_txt.read_text(encoding="utf-8")  # identifiers are listed now
    _user_edit(names_txt, "# (edited) People", "# People")
    assert run(m).pending == 0
    assert OTHER in _out(m)


def test_strict_redacts_everything_whatever_names_txt_says(tmp_path):
    m, names_txt = _matter(tmp_path)
    run(m)
    _user_edit(names_txt, f"# {OTHER} =>", f"# {OTHER}  =>")      # a save that selects nothing
    run(m)
    assert OTHER in _out(m)
    result = run(m, "strict")
    assert not result.opt_in
    out = _out(m)
    assert OTHER not in out and "555-0142" not in out and SSN not in out


def test_a_damaged_state_file_fails_closed(tmp_path):
    m, names_txt = _matter(tmp_path)
    run(m)
    _user_edit(names_txt, f"# {OTHER} =>", f"# {OTHER}  =>")
    run(m)
    assert OTHER in _out(m)
    (m / "_redact" / names.STATE_NAME).write_text("{not json", encoding="utf-8")
    result = run(m)
    assert result.left_in == (0, 0) and OTHER not in _out(m)


def test_check_does_not_report_values_left_in_on_purpose(tmp_path):
    m, names_txt = _matter(tmp_path)
    run(m)
    _user_edit(names_txt, f"# {OTHER} =>", f"# {OTHER}  =>")      # save, selecting nothing
    for ph in ("[PHONE-1]", "[SSN-1]"):
        line = _line(names_txt, ph)
        _user_edit(names_txt, line, f"# {line}")
    run(m)
    out = _out(m)
    assert OTHER in out and "555-0142" in out and SSN in out
    res = check.run_check(m, CONFIG)
    assert res.left_in >= 3
    assert not res.of("known") and not res.of("word") and not res.of("shape"), [
        (f.kind, f.category) for f in res.findings]
    # A value the run never saw is still reported.
    p = next((m / "redacted").rglob("*.txt"))
    p.write_text(p.read_text(encoding="utf-8") + "\nCall 206-555-0199 today.\n", encoding="utf-8")
    assert any(f.category == "PHONE" for f in check.run_check(m, CONFIG).of("shape"))


def test_console_and_summary_show_counts_only(tmp_path):
    m, names_txt = _matter(tmp_path)
    proc = cli("run", str(m), "--config", str(CONFIG), cwd=tmp_path)
    console = proc.stdout + proc.stderr
    assert proc.returncode == 0, console
    assert_no_secrets(console)
    assert "NEW, redacted until you change and save names.txt" in proc.stdout
    assert "Left in (commented out in names.txt): 0 occurrences of 0 values" in proc.stdout
    state = json.loads((m / "_redact" / names.STATE_NAME).read_text(encoding="utf-8"))
    assert set(state) == {"version", "sha256", "pending", "left_in"}
    assert all(names.note_placeholder(f" # [{p}]") == p for p in state["pending"])   # placeholders, no values
    proc = cli("profiles", "--config", str(CONFIG), cwd=tmp_path)
    assert all(f"{name}:" in proc.stdout for name in ("client", "strict", "court-records"))
