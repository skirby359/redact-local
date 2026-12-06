"""publish: copy checked, redacted output out of the matter. Synthetic documents only."""

from __future__ import annotations

import json

import pytest
from conftest import CLIENT, CONFIG, LETTER, NAMES_TXT, SECRETS, assert_no_secrets, cli, run

from redact_local import check, publish
from redact_local.errors import SafeError


def leaked(text: str) -> list[str]:
    return [s for s in SECRETS if s.lower() in text.lower()]


def make_matter(base):
    import docx

    m = base / "Matter 001"
    (m / "_redact").mkdir(parents=True)
    (m / "_redact" / "names.txt").write_text(NAMES_TXT, encoding="utf-8")
    (m / "letter.txt").write_text(LETTER, encoding="utf-8")
    (m / "Fakerton notes.md").write_text(f"Notes on {CLIENT}.\n", encoding="utf-8")
    (m / "sub").mkdir()
    (m / "sub" / "inner.txt").write_text(f"Inner note for {CLIENT}.\n", encoding="utf-8")
    d = docx.Document()
    d.add_paragraph(f"Form for {CLIENT}.")
    d.core_properties.author = CLIENT
    d.save(str(m / "form.docx"))
    return m


@pytest.fixture
def checked(tmp_path):
    """A strict-profile matter, run and checked."""
    m = make_matter(tmp_path)
    run(m, "strict")
    check.run_check(m, CONFIG)
    return m


def test_publishes_with_original_names_and_provenance(checked, tmp_path):
    dest = tmp_path / "Published"
    result = publish.publish(checked, dest)
    names = sorted(str(p.relative_to(dest)).replace("\\", "/") for p in dest.rglob("*") if p.is_file())
    assert names == ["[CLIENT] notes (redacted).md", "form (redacted).docx", "letter (redacted).txt",
                     "redact-local.json", "sub/inner (redacted).txt"]
    assert result.published == 4 and result.as_copy == 1 and result.as_text == 3
    for p in dest.rglob("*"):
        if p.is_file() and p.suffix != ".docx":
            assert not leaked(p.read_text(encoding="utf-8")), p.name
    side = json.loads((dest / "redact-local.json").read_text(encoding="utf-8"))
    assert side["last_publish"]["files"] == 4 and side["last_publish"]["checked_at"]
    assert set(side["files"]) == set(names) - {"redact-local.json"}
    assert all(len(v["sha256"]) == 64 for v in side["files"].values())


def test_refuses_before_check(tmp_path):
    m = make_matter(tmp_path)
    run(m, "strict")
    with pytest.raises(SafeError, match="check hasn't run"):
        publish.publish(m, tmp_path / "Published")


def test_refuses_after_a_rerun_until_checked_again(checked, tmp_path):
    run(checked, "strict")
    with pytest.raises(SafeError, match="changed since check"):
        publish.publish(checked, tmp_path / "Published")
    check.run_check(checked, CONFIG)
    assert publish.publish(checked, tmp_path / "Published").published == 4


def test_refuses_when_names_txt_changed_since_the_run(checked, tmp_path):
    with (checked / "_redact" / "names.txt").open("a", encoding="utf-8") as fh:
        fh.write("# a note\n")
    with pytest.raises(SafeError, match="names.txt has changed"):
        publish.publish(checked, tmp_path / "Published")


def test_refuses_new_values_not_yet_saved(tmp_path):
    m = make_matter(tmp_path)
    result = run(m)                     # client profile: values found are NEW until names.txt is saved
    assert result.pending
    check.run_check(m, CONFIG)
    with pytest.raises(SafeError, match="NEW value"):
        publish.publish(m, tmp_path / "Published")


def test_refuses_a_destination_inside_the_matter(checked):
    with pytest.raises(SafeError, match="inside the matter"):
        publish.publish(checked, checked / "out")


def _plant(m, text):
    """Add text to an output file, as if the run had missed it."""
    out = m / "redacted" / "letter.txt.txt"
    out.write_text(out.read_text(encoding="utf-8") + text, encoding="utf-8")


def test_refuses_open_findings_until_marked_reviewed(checked, tmp_path):
    _plant(checked, f"\n{CLIENT}\n")
    first = check.run_check(checked, CONFIG)
    assert first.open and not first.reviewed
    with pytest.raises(SafeError, match="neither fixed nor marked reviewed"):
        publish.publish(checked, tmp_path / "Published")
    ids = [f.id for f in first.open]
    marked = check.run_check(checked, CONFIG, ok=ids)
    assert marked.marked == len(ids) and not marked.open and len(marked.reviewed) == len(ids)
    result = publish.publish(checked, tmp_path / "Published")
    assert result.findings_reviewed == len(ids)
    side = json.loads((tmp_path / "Published" / "redact-local.json").read_text(encoding="utf-8"))
    assert side["last_publish"]["check_findings_marked_reviewed"] == len(ids)
    # The marks file holds hashes only.
    assert not leaked((checked / "_redact" / check.CHECK_OK).read_text(encoding="utf-8"))


def test_a_reviewed_finding_reopens_when_it_turns_up_somewhere_new(checked):
    _plant(checked, f"\n{CLIENT}\n")
    first = check.run_check(checked, CONFIG)
    known = [f.id for f in first.of("known")]
    assert known
    again = check.run_check(checked, CONFIG, ok=["known"])
    assert all(f.reviewed for f in again.of("known"))
    # Same text again, same place: still reviewed after another check.
    assert check.run_check(checked, CONFIG).of("known")[0].reviewed
    _plant(checked, f"\nA new paragraph mentions {CLIENT} somewhere else entirely.\n")
    reopened = check.run_check(checked, CONFIG)
    assert not reopened.of("known")[0].reviewed and reopened.open
    assert check.run_check(checked, CONFIG, clear_ok=True).reviewed == []


def test_marking_refuses_stale_ids_and_unknown_ones(checked):
    from redact_local.errors import UsageError

    _plant(checked, f"\n{CLIENT}\n")
    first = check.run_check(checked, CONFIG)
    with pytest.raises(UsageError, match="Nothing was marked"):
        check.run_check(checked, CONFIG, ok=["F999"])
    _plant(checked, "\nmore text\n")            # the output changed since the check that was read
    with pytest.raises(SafeError, match="changed since the check you read"):
        check.run_check(checked, CONFIG, ok=[first.open[0].id])


def test_refuses_when_check_could_not_read_a_copy(checked, tmp_path):
    data = json.loads((checked / "_redact" / check.CHECK_JSON).read_text(encoding="utf-8"))
    data["copies_unreadable"] = 1
    (checked / "_redact" / check.CHECK_JSON).write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(SafeError, match="couldn't read a redacted copy back"):
        publish.publish(checked, tmp_path / "Published")


def test_cli_check_ok_marks_and_prints_no_values(checked, tmp_path):
    _plant(checked, f"\n{CLIENT}\n")
    proc = cli("check", str(checked), "--config", str(CONFIG))
    assert proc.returncode == 5 and "open" in proc.stdout and "--ok" in proc.stdout
    ok = cli("check", str(checked), "--config", str(CONFIG), "--ok", "known", "neighbour", "word", "shape")
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "Marked reviewed:" in ok.stdout and "(marked reviewed)" in ok.stdout
    bad = cli("check", str(checked), "--config", str(CONFIG), "--ok", CLIENT)
    assert bad.returncode != 0
    for p in (proc, ok, bad):
        assert_no_secrets(p.stdout + p.stderr)
    assert cli("publish", str(checked), str(tmp_path / "Published")).returncode == 0


def test_republish_overwrites_its_own_files_and_spares_others(checked, tmp_path):
    dest = tmp_path / "Published"
    dest.mkdir()
    (dest / "letter (redacted).txt").write_text("someone else's file", encoding="utf-8")
    first = publish.publish(checked, dest)
    assert first.renamed == 1
    assert (dest / "letter (redacted).txt").read_text(encoding="utf-8") == "someone else's file"
    assert (dest / "letter (redacted) (2).txt").is_file()
    second = publish.publish(checked, dest)
    assert second.overwritten == 4 and second.renamed == 1


def test_cli_publish_prints_counts_only(checked, tmp_path):
    proc = cli("publish", str(checked), str(tmp_path / "Published"))
    assert proc.returncode == 0, proc.stderr
    assert "Published 4 files" in proc.stdout
    assert_no_secrets(proc.stdout + proc.stderr)
    refused = cli("publish", str(checked), str(checked / "inside"))
    assert refused.returncode == 1 and "inside the matter" in refused.stderr
    assert_no_secrets(refused.stdout + refused.stderr)


def test_files_with_values_left_in_are_named_partly_redacted(tmp_path):
    from conftest import OTHER, PHONE, SSN

    m = tmp_path / "Matter 021"
    m.mkdir()
    (m / "call.txt").write_text(f"I spoke with {OTHER}. Call {PHONE}. SSN {SSN}.\n", encoding="utf-8")
    (m / "plain.txt").write_text(f"{OTHER} wrote back.\n", encoding="utf-8")
    run(m)                                              # client profile: opt-in
    names_txt = m / "_redact" / "names.txt"
    body = names_txt.read_text(encoding="utf-8")
    phone_line = next(line for line in body.splitlines() if "[PHONE-1]" in line)
    body = body.replace(f"# {OTHER} =>", f"{OTHER} => WITNESS").replace(phone_line, f"# {phone_line}")
    names_txt.write_text(body, encoding="utf-8")        # the phone number's line commented out: left in
    run(m)
    check.run_check(m, CONFIG)
    dest = tmp_path / "Published"
    proc = cli("publish", str(m), str(dest))
    assert proc.returncode == 0, proc.stderr
    assert sorted(p.name for p in dest.iterdir()) == ["call (partly redacted).txt", "plain (redacted).txt",
                                                      "redact-local.json"]
    assert "leaves 1 value in on purpose" in proc.stdout and "1 published file holds some" in proc.stdout
    assert_no_secrets(proc.stdout + proc.stderr)
    side = json.loads((dest / "redact-local.json").read_text(encoding="utf-8"))
    assert side["last_publish"]["values_left_in"] == 1 and side["last_publish"]["partly_redacted_files"] == 1
    assert side["files"]["call (partly redacted).txt"]["partly_redacted"] is True
    assert side["files"]["call (partly redacted).txt"]["occurrences_left_in"] == 1
    assert side["files"]["plain (redacted).txt"]["partly_redacted"] is False
