"""Every copy of a redacted identifier is redacted, however it is written. The detectors decide
copy by copy, and an identifier line in names.txt builds no matcher of its own, so a copy the
detector missed (here: in lower case) used to stay in the output, where only ``check`` found it.
Synthetic data only."""

from __future__ import annotations

import json

from conftest import CONFIG, assert_no_secrets, cli, outputs, run

from redact_local import check, names

FIRST = "The tenant lives at 1234 Fakewood Ave NE, Seattle, WA 98105.\n"
SECOND = "Records list 1234 fakewood ave ne as the home. Mail goes to the Fakewoodplex office.\n"


def _matter(tmp_path):
    m = tmp_path / "Matter 030"
    m.mkdir()
    (m / "a.txt").write_text(FIRST, encoding="utf-8")
    (m / "b.txt").write_text(SECOND, encoding="utf-8")
    return m, m / "_redact" / "names.txt"


def _out(m) -> dict[str, str]:
    return {k.split(".")[0]: v for k, v in outputs(m).items()}


def _address_line(names_txt) -> tuple[str, str]:
    line = next(ln for ln in names_txt.read_text(encoding="utf-8").splitlines()
                if (names.note_placeholder(ln) or "").startswith("ADDRESS-") and "Fakewood" in ln)
    return line, names.note_placeholder(line)


def _user_edit(names_txt, old: str, new: str) -> None:
    body = names_txt.read_text(encoding="utf-8")
    assert old in body
    names_txt.write_text(body.replace(old, new), encoding="utf-8")


def test_a_copy_in_another_case_gets_the_same_placeholder(tmp_path):
    m, names_txt = _matter(tmp_path)
    result = run(m)
    _line, ph = _address_line(names_txt)
    out = _out(m)
    assert f"[{ph}]" in out["a"] and f"[{ph}]" in out["b"]
    assert "fakewood ave" not in out["b"].lower()
    assert result.summary["redactions"]["other_copies"] >= 1
    assert not check.run_check(m, CONFIG).of("known")


def test_strict_spreads_too(tmp_path):
    m, _names_txt = _matter(tmp_path)
    run(m, "strict")
    assert "fakewood ave" not in _out(m)["b"].lower()


def test_a_selected_identifier_line_redacts_every_copy_and_the_forms_typed_on_it(tmp_path):
    m, names_txt = _matter(tmp_path)
    run(m)
    line, ph = _address_line(names_txt)
    # The user uncomments the address and adds a form the detector never finds.
    assert not line.startswith("#")                     # identifiers are listed uncommented
    value, note = line.split("=>", 1)
    _user_edit(names_txt, line, f"{value.rstrip()} | Fakewoodplex =>{note}")
    run(m)
    out = _out(m)
    assert "fakewood ave" not in out["b"].lower() and "Fakewoodplex" not in out["b"]
    assert out["b"].count(f"[{ph}]") == 2
    assert names.parse(names_txt).identifier_forms[ph][-1] == "Fakewoodplex"


def test_a_value_left_in_is_not_spread(tmp_path):
    m, names_txt = _matter(tmp_path)
    run(m)
    line, _ph = _address_line(names_txt)
    _user_edit(names_txt, line, f"# {line}")                 # the user comments it out: left in
    result = run(m)
    out = _out(m)
    assert "1234 Fakewood Ave NE" in out["a"] and "1234 fakewood ave ne" in out["b"]
    assert result.summary["redactions"]["other_copies"] == 0


def test_a_handle_spreads_only_with_its_at_sign():
    from redact_local.pipeline import _identifier_regex

    rx = _identifier_regex("@qfakerton", "HANDLE")
    assert rx.search("ping @QFakerton today") and not rx.search("qfakerton is a word here")
    assert _identifier_regex("Apt 5", "ADDRESS") is None                    # too short to spread
    assert _identifier_regex("quentin.fakerton@example.com", "EMAIL").search("To: Quentin.Fakerton@Example.com")
    assert not _identifier_regex("quentin.fakerton@example.com", "EMAIL").search("Quentin Fakerton, example.com")


def test_adopt_takes_a_known_identifier_finding(tmp_path):
    m, names_txt = _matter(tmp_path)
    run(m)
    line, ph = _address_line(names_txt)
    # Commented out by a tool write, not the user's save: listed, still redacted until the user saves.
    names.write_keeping_state(names_txt, names_txt.read_text(encoding="utf-8").replace(line, f"# {line}"))
    run(m)
    assert ph not in names.parse(names_txt).identifier_forms
    # A copy the run never saw (as if added to the output by hand): check reports it.
    p = next((m / "redacted").rglob("b*.txt"))
    p.write_text(p.read_text(encoding="utf-8") + "\nAlso 1234 Fakewood-Ave-NE.\n", encoding="utf-8")
    known = [f for f in check.run_check(m, CONFIG).of("known") if f.placeholder == ph]   # and check.json
    assert known
    proc = cli("adopt", str(m), known[0].id, cwd=tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert_no_secrets(proc.stdout + proc.stderr)
    assert ph in names.parse(names_txt).identifier_forms              # the line is active now


def test_console_shows_the_count_only(tmp_path):
    m, _names_txt = _matter(tmp_path)
    proc = cli("run", str(m), "--config", str(CONFIG), cwd=tmp_path)
    console = proc.stdout + proc.stderr
    assert proc.returncode == 0, console
    assert_no_secrets(console)
    assert "another copy of an address, phone or other identifier" in proc.stdout
    summary = json.loads((m / "redacted" / "_summary.json").read_text(encoding="utf-8"))
    assert summary["redactions"]["other_copies"] >= 1
