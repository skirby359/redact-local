"""One ``run`` leaves one NEW block and one FOUND BY CHECK block in names.txt, however many
passes and rounds of check fixes it makes. Synthetic data only."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from conftest import CONFIG, OTHER, PHONE, SSN, assert_no_secrets, outputs, run

from redact_local import autofix, names
from redact_local.check import CheckResult, Finding, Hit

TEXT = f"I spoke with {OTHER} yesterday. Call {PHONE}. SSN {SSN}.\n"
SECOND = "Zelda Mockingham joined the call later.\n"
THIRD = "Call back at (509) 555-0177.\n"


def _s(name: str, ph: str, category: str = "PERSON") -> names.Suggestion:
    return names.Suggestion(name, ph, 1, 1, category)


def _headings(text: str, start: str) -> int:
    return sum(1 for line in text.splitlines() if line.startswith(start))


def _in_order(old: list[str], new: list[str]) -> bool:
    """Every line of ``old`` is in ``new``, unchanged and in the same order: lines were only inserted."""
    it = iter(new)
    return all(any(line == n for n in it) for line in old)


# ── The listing (append_found) ─────────────────────────────────────────────


def _listed_once(tmp_path, name: str) -> Path:
    """A names.txt an earlier run listed and the user then edited."""
    p = tmp_path / name
    names.write_template(p)
    names.append_found(p, [_s("Quentin Fakerton", "PERSON-1"), _s("(206) 555-0142", "PHONE-1", "PHONE")],
                       "client", identifiers_active=True)
    body = p.read_text(encoding="utf-8").replace("# Quentin Fakerton =>", "Quentin Fakerton => CLIENT")
    p.write_text(body + "Marisol Testwell => STAFF   # typed by the user\n", encoding="utf-8")
    return p


PASSES = [
    [_s("Robert Fakename", "PERSON-2")],
    [_s("(509) 555-0177", "PHONE-2", "PHONE"), _s("Zelda Mockingham", "PERSON-3")],
    [_s("1234 Fakewood Ave NE", "ADDRESS-1", "ADDRESS"), _s("219-44-6012", "SSN-1", "SSN"),
     _s("(509) 555-0188", "PHONE-3", "PHONE")],
]


def test_every_pass_of_a_run_lists_its_finds_under_one_heading(tmp_path):
    p = _listed_once(tmp_path, "names.txt")
    before = p.read_text(encoding="utf-8")
    blocks = names.RunBlocks()
    for found in PASSES:
        assert names.append_found(p, found, "client", identifiers_active=True, blocks=blocks) == [s.placeholder for s in found]
    body = p.read_text(encoding="utf-8")
    assert _headings(body, "# NEW on ") == 1
    assert body.startswith(before)                    # the user's lines, and every earlier one, as they were

    # The block is the one a single pass finding all of it would have written: each value under
    # its kind's heading, the kinds in the usual order, the identifier help once.
    one = _listed_once(tmp_path, "single.txt")
    names.append_found(one, [s for found in PASSES for s in found], "client", identifiers_active=True)
    assert body == one.read_text(encoding="utf-8")
    block = body[len(before):]
    assert block.count(names.IDENTIFIER_HELP) == 1
    assert (block.index("# Government and account numbers:") < block.index("# People:")
            < block.index("# Phone numbers:") < block.index("# Addresses:"))
    phones = block[block.index("# Phone numbers:"):block.index("# Addresses:")]
    assert "[PHONE-2]" in phones and "[PHONE-3]" in phones


def test_separate_runs_still_get_their_own_heading(tmp_path):
    p = _listed_once(tmp_path, "names.txt")
    names.append_found(p, PASSES[0], "client", blocks=names.RunBlocks())
    names.append_found(p, PASSES[1], "client", blocks=names.RunBlocks())
    names.append_found(p, PASSES[2], "client")       # no blocks: as before this change
    assert _headings(p.read_text(encoding="utf-8"), "# NEW on ") == 3


def test_lines_inserted_above_the_check_block_move_it_down_and_nothing_else(tmp_path):
    p = _listed_once(tmp_path, "names.txt")
    blocks = names.RunBlocks()
    names.append_found(p, PASSES[0], "client", identifiers_active=True, blocks=blocks)
    entries = ["1988-03-14 =>                           # [DOB-1], dob shape, found by check"]
    fresh = ["#", "# FOUND BY CHECK on 2026-12-20: test", *entries]
    added = names.write_block(p, blocks, "check", fresh, lambda old: {len(old): entries}, keep_state=True)
    p.write_text(p.read_text(encoding="utf-8") + "Pat Example =>\n", encoding="utf-8")   # a line after both blocks
    lines = p.read_text(encoding="utf-8").splitlines()
    watched = [*added, len(lines)]
    texts = [lines[n - 1] for n in watched]
    mark = blocks.mark()

    names.append_found(p, PASSES[1], "client", identifiers_active=True, blocks=blocks)
    new = p.read_text(encoding="utf-8").splitlines()
    assert _in_order(lines, new) and len(new) > len(lines)
    assert [new[n - 1] for n in blocks.moved(watched, mark)] == texts
    # The new lines went into the NEW block, above the check block, not after it.
    assert new.index(next(ln for ln in new if "[PERSON-3]" in ln)) < new.index(fresh[1])

    more = ["1977-01-01 =>                           # [DOB-2], dob shape, found by check"]
    got = names.write_block(p, blocks, "check", fresh, lambda old: {len(old): more}, keep_state=True)
    final = p.read_text(encoding="utf-8").splitlines()
    assert _headings("\n".join(final), "# FOUND BY CHECK") == 1
    assert [final[n - 1] for n in got] == more and final[got[0] - 2] == entries[0]
    assert final[-1] == "Pat Example =>"


def test_a_block_the_user_changed_during_the_run_is_left_alone(tmp_path):
    p = _listed_once(tmp_path, "names.txt")
    blocks = names.RunBlocks()
    names.append_found(p, PASSES[1], "client", identifiers_active=True, blocks=blocks)
    # The user deletes a line of the run's block while the run works.
    body = p.read_text(encoding="utf-8")
    zelda = next(ln for ln in body.splitlines() if "[PERSON-3]" in ln)
    p.write_text(body.replace(zelda + "\n", ""), encoding="utf-8")
    edited = p.read_text(encoding="utf-8")
    names.append_found(p, PASSES[2], "client", identifiers_active=True, blocks=blocks)
    after = p.read_text(encoding="utf-8")
    assert after.startswith(edited) and _headings(after, "# NEW on ") == 2   # a block of its own, as before


def test_a_spelling_added_to_a_line_or_a_line_uncommented_keeps_the_block_found(tmp_path):
    p = _listed_once(tmp_path, "names.txt")
    blocks = names.RunBlocks()
    names.append_found(p, PASSES[1], "client", identifiers_active=True, blocks=blocks)
    names.add_spellings(p, [("PHONE-2", "509.555.0177")], {}, keep_comment=True)
    body = p.read_text(encoding="utf-8")
    p.write_text(body.replace("# Zelda Mockingham =>", "Zelda Mockingham => WITNESS"), encoding="utf-8")
    before = p.read_text(encoding="utf-8").splitlines()
    names.append_found(p, PASSES[2], "client", identifiers_active=True, blocks=blocks)
    after = p.read_text(encoding="utf-8").splitlines()
    assert _headings("\n".join(after), "# NEW on ") == 1 and _in_order(before, after)
    assert any(ln.startswith("Zelda Mockingham => WITNESS") for ln in after)
    assert any("509.555.0177" in ln and "[PHONE-2]" in ln for ln in after)


# ── People suggested with --suggest-names (append_suggestions) ─────────────

SUGGESTED = [
    [_s("Robert Fakename", "PERSON-2")],
    [_s("Zelda Mockingham", "PERSON-3"), _s("Ottoline Quibbleworth", "PERSON-4")],
    [_s("Barnaby Fakesworth", "PERSON-5")],
]


def _suggested_once(tmp_path, name: str) -> Path:
    """A names.txt an earlier run filled with suggestions, then edited by the user."""
    p = tmp_path / name
    names.write_template(p)
    names.append_suggestions(p, [_s("Quentin Fakerton", "PERSON-1")], "strict")
    body = p.read_text(encoding="utf-8").replace("# Quentin Fakerton =>", "Quentin Fakerton => CLIENT")
    p.write_text(body + "Marisol Testwell => STAFF   # typed by the user\n", encoding="utf-8")
    return p


def test_every_pass_with_suggest_names_adds_to_one_more_found_block(tmp_path):
    p = _suggested_once(tmp_path, "names.txt")
    before = p.read_text(encoding="utf-8")
    blocks = names.RunBlocks()
    for found in SUGGESTED:
        assert names.append_suggestions(p, found, "strict", blocks=blocks) == len(found)
    body = p.read_text(encoding="utf-8")
    assert _headings(body, "# More found on ") == 1 and body.startswith(before)
    one = _suggested_once(tmp_path, "single.txt")
    names.append_suggestions(one, [s for found in SUGGESTED for s in found], "strict")
    assert body == one.read_text(encoding="utf-8")          # as one pass finding them all would write it
    # Another run, or a call without blocks: a heading each, as before.
    names.append_suggestions(p, [_s("Wilhelmina Testcase", "PERSON-6")], "strict", blocks=names.RunBlocks())
    names.append_suggestions(p, [_s("Percival Mockley", "PERSON-7")], "strict")
    assert _headings(p.read_text(encoding="utf-8"), "# More found on ") == 3


def test_a_first_run_with_suggest_names_keeps_every_pass_in_its_first_listing(tmp_path):
    p = tmp_path / "names.txt"
    names.write_template(p)
    blocks = names.RunBlocks()
    for found in SUGGESTED:
        names.append_suggestions(p, found, "strict", blocks=blocks)
    body = p.read_text(encoding="utf-8")
    assert body.count(names.SUGGEST_HEADER) == 1 and _headings(body, "# More found on ") == 0
    single = tmp_path / "single.txt"
    names.write_template(single)
    names.append_suggestions(single, [s for found in SUGGESTED for s in found], "strict")
    assert body == single.read_text(encoding="utf-8")


# ── Through the pipeline ───────────────────────────────────────────────────


def _passes(m, blocks):
    """Three passes over a growing matter, with a save by the user before the third."""
    names_txt = m / "_redact" / "names.txt"
    (m / "letter.txt").write_text(TEXT, encoding="utf-8")
    first = run(m, blocks=blocks)
    (m / "second.txt").write_text(SECOND, encoding="utf-8")
    second = run(m, blocks=blocks)
    body = names_txt.read_text(encoding="utf-8")
    assert "# Zelda Mockingham =>" in body
    names_txt.write_text(body.replace("# Zelda Mockingham =>", "Zelda Mockingham =>"), encoding="utf-8")
    (m / "third.txt").write_text(THIRD, encoding="utf-8")
    third = run(m, blocks=blocks)
    nf = names.parse(names_txt)
    state = names.load_state(names_txt)
    entries = sorted(ln for ln in names_txt.read_text(encoding="utf-8").splitlines() if names.note_placeholder(ln))
    decided = (outputs(m), [(r.pending, r.names_suggested, r.left_in) for r in (first, second, third)],
               nf.selected, nf.listed_commented, [e.canonical for e in nf.entries], nf.identifier_forms,
               state.pending, state.left_in, names.user_saved(names_txt, state), entries)
    return decided, names_txt.read_text(encoding="utf-8")


def test_one_block_changes_nothing_that_is_redacted_or_pending(tmp_path):
    (tmp_path / "apart" / "Matter 061").mkdir(parents=True)
    (tmp_path / "one" / "Matter 061").mkdir(parents=True)
    apart, apart_txt = _passes(tmp_path / "apart" / "Matter 061", None)
    one, one_txt = _passes(tmp_path / "one" / "Matter 061", names.RunBlocks())
    assert one == apart
    assert _headings(apart_txt, "# NEW on ") == 2
    assert _headings(one_txt, "# NEW on ") == 0          # every pass in the first listing
    assert "Zelda Mockingham =>" in one_txt and "Mockingham" not in "\n".join(one[0].values())


def _suggest_passes(m, blocks):
    """Two passes over a growing matter with --suggest-names on a profile that isn't opt-in."""
    names_txt = m / "_redact" / "names.txt"
    (m / "letter.txt").write_text(TEXT, encoding="utf-8")
    first = run(m, "strict", suggest_names=True, blocks=blocks)
    (m / "second.txt").write_text(SECOND, encoding="utf-8")
    second = run(m, "strict", suggest_names=True, blocks=blocks)
    text = names_txt.read_text(encoding="utf-8")
    suggested = sorted(ln for ln in text.splitlines() if names.note_placeholder(ln))
    nf = names.parse(names_txt)
    return (outputs(m), first.names_suggested, second.names_suggested, suggested,
            [e.canonical for e in nf.entries]), text


def test_one_suggestion_block_changes_nothing_that_is_redacted(tmp_path):
    (tmp_path / "apart" / "Matter 064").mkdir(parents=True)
    (tmp_path / "one" / "Matter 064").mkdir(parents=True)
    apart, apart_txt = _suggest_passes(tmp_path / "apart" / "Matter 064", None)
    one, one_txt = _suggest_passes(tmp_path / "one" / "Matter 064", names.RunBlocks())
    assert one == apart and one[2] >= 1
    assert _headings(apart_txt, "# More found on ") == 1
    assert _headings(one_txt, "# More found on ") == 0     # the second pass's people in the first listing
    assert "# Zelda Mockingham =>" in one_txt and "Mockingham" not in "\n".join(one[0].values())


# ── A whole run, with check fixes ──────────────────────────────────────────


@pytest.mark.parametrize("extra", [[], ["--profile", "strict", "--suggest-names"]], ids=["opt-in", "suggest-names"])
def test_a_run_with_several_rounds_leaves_one_block_of_each_and_true_line_numbers(tmp_path, monkeypatch, capsys, extra):
    from redact_local import check, cli

    m = tmp_path / "Matter 062"
    m.mkdir()
    (m / "letter.txt").write_text(TEXT, encoding="utf-8")
    real = check.run_check
    looks: list[int] = []

    def scripted(path, config=None, **kw):
        res = real(path, config, **kw)
        hit = [Hit("letter.txt.txt", 1, "")]
        if not looks:
            res.findings.append(Finding("S1", "shape", category="DOB", value="1988-03-14", hits=hit))
            (m / "second.txt").write_text(SECOND, encoding="utf-8")     # the next pass lists a new person
        elif len(looks) == 1:
            res.findings.append(Finding("S2", "shape", category="DOB", value="1977-01-01", hits=hit))
        looks.append(1)
        return res

    monkeypatch.setattr(check, "run_check", scripted)
    cli.main(["run", str(m), "--config", str(CONFIG), *extra])
    out = capsys.readouterr().out
    assert_no_secrets(out)
    assert "1988-03-14" not in out and "1977-01-01" not in out
    assert len(looks) >= 3                                # two rounds of fixes, then a look that found none new

    names_txt = m / "_redact" / "names.txt"
    lines = names_txt.read_text(encoding="utf-8").splitlines()
    body = "\n".join(lines)
    assert _headings(body, "# FOUND BY CHECK on ") == 1
    # The second pass's find went into the first listing.
    assert _headings(body, "# NEW on ") == 0 and _headings(body, "# More found on ") == 0
    zelda = next(i for i, ln in enumerate(lines) if "Zelda Mockingham" in ln)
    assert zelda < next(i for i, ln in enumerate(lines) if ln.startswith("# FOUND BY CHECK on "))

    # The console's line numbers name the lines check added, after the later pass moved them down.
    printed = re.search(r"names\.txt lines: ([\d, ]+)", out)
    assert printed
    numbers = [int(n) for n in printed.group(1).split(", ")]
    added = {i + 1 for i, ln in enumerate(lines) if "found by check" in ln}
    at = [lines[n - 1] for n in numbers]
    assert any("1988-03-14" in ln for ln in at) and any("1977-01-01" in ln for ln in at)
    assert added <= set(numbers)
    assert all(not lines[n - 1].startswith("#") and lines[n - 1].strip() for n in numbers)

    # The new person is redacted. Opt-in: the run's own writes don't count as the user's save,
    # so the new person is still pending.
    assert "Mockingham" not in "\n".join(outputs(m).values())
    if not extra:
        assert not names.user_saved(names_txt, names.load_state(names_txt))


def test_autofix_without_a_run_writes_its_block_as_before(tmp_path):
    m = tmp_path / "Matter 063"
    m.mkdir()
    (m / "letter.txt").write_text(TEXT, encoding="utf-8")
    run(m)
    names_txt = m / "_redact" / "names.txt"
    hit = [Hit("letter.txt.txt", 1, "")]

    def found(value):
        return CheckResult(m, 1, [Finding("F1", "shape", category="DOB", value=value, hits=hit)], 0,
                           m / "_redact" / "check.txt", m / "_redact" / "check.json")

    first = autofix.apply(m, found("1988-03-14"))
    second = autofix.apply(m, found("1977-01-01"))
    lines = names_txt.read_text(encoding="utf-8").splitlines()
    assert _headings("\n".join(lines), "# FOUND BY CHECK on ") == 2
    assert "1988-03-14" in lines[first.lines[0] - 1] and "1977-01-01" in lines[second.lines[0] - 1]

    blocks = names.RunBlocks()
    third = autofix.apply(m, found("1966-06-06"), blocks)
    fourth = autofix.apply(m, found("1955-05-05"), blocks)
    lines = names_txt.read_text(encoding="utf-8").splitlines()
    assert _headings("\n".join(lines), "# FOUND BY CHECK on ") == 3
    assert "1966-06-06" in lines[third.lines[0] - 1] and "1955-05-05" in lines[fourth.lines[0] - 1]
    assert fourth.lines[0] == third.lines[0] + 1
