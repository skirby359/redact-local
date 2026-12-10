"""The review sheet's "Possible misses" in a focused review: only what is new and worth
reading is listed open; the rest is folded away with counts. A full review lists every value
under its level, as it always did. Synthetic data only: every name, word and number is invented.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

from conftest import CONFIG, assert_no_secrets, cli, run

from redact_local import check, cli as console, detect, ledger, review

NAMES = "Quentin Fakerton => CLIENT\n"
LETTER = ("Quentin Fakerton wrote about the lease.\nThe dial showed 482077 that day.\n"
          "Notes for the Subject Matter Index follow.\nBest,\nYlvarra Qzm\n")
NUMBER = "long number left in"
PROPER = "proper noun not on any list"


def _matter(tmp_path, profile: str = "client"):
    m = tmp_path / "Matter 080"
    (m / "_redact").mkdir(parents=True)
    (m / "_redact" / "names.txt").write_text(NAMES, encoding="utf-8")
    (m / "letter.txt").write_text(LETTER, encoding="utf-8")
    return m


def _summary(m) -> dict:
    return json.loads((m / "redacted" / "_summary.json").read_text(encoding="utf-8"))


def _section(m) -> str:
    sheet = (m / "_redact" / "review.html").read_text(encoding="utf-8")
    return sheet.split("<h2>Possible misses", 1)[1].split("<h2>", 1)[0]


def _open(section: str) -> str:
    """What the sheet shows without a click: everything outside its folded lists."""
    return re.sub(r"(?s)<details>.*?</details>", "", section)


def _folded(section: str, title: str) -> str:
    return re.search(rf"(?s)<details><summary>{re.escape(title)} \(\d+\)</summary>(.*?)</details>", section).group(1)


# ── The groups, from made-up misses ────────────────────────────────────────


def _file(source: str, misses: list[tuple[str, str, str]]):
    """A file result with these possible misses: (value, why, level)."""
    a = detect.Analysis(text="")
    a.misses = [(0, 0, value, why, level) for value, why, level in misses]
    return SimpleNamespace(source=source, analysis=a, name_analyses=[], extracted=SimpleNamespace(kind="text", notes=[]),
                           error=None, output=source + ".txt", copy=None)


FILES = [
    _file("a.txt", [("Ylvarra Qzm", PROPER, "likely"), ("482077", NUMBER, "check"), ("Vqzpl", PROPER, "check"),
                    ("Heading", "not in the English word list", "low"), ("Brshnlp", PROPER, "check")]),
    _file("b.txt", [("ylvarra  qzm", PROPER, "check"), ("913355", NUMBER, "likely"), ("Vqzpl", PROPER, "check"),
                    ("Wbxx", PROPER, "likely"), ("Brshnlp", PROPER, "likely")]),
]


def _values(rows) -> list[str]:
    return [m["value"] for m in rows]


def test_a_focused_sheet_splits_the_values_four_ways():
    misses = review.miss_values(FILES)
    assert len(misses) == 7 and misses["ylvarra qzm"]["count"] == 2 and misses["ylvarra qzm"]["level"] == "likely"
    assert all(m["key"] == ledger.miss_key(m["value"]) for m in misses.values())       # the manifest's function
    assert misses["ylvarra qzm"]["key"] == ledger.miss_key("YLVARRA\tQZM")
    groups = review.miss_groups(misses, set())
    # Likely first, then the long numbers that are only worth a look by their level.
    assert _values(groups[review.NEW]) == ["Brshnlp", "ylvarra qzm", "913355", "Wbxx", "482077"]
    assert _values(groups[review.LOOK]) == ["Vqzpl"] and _values(groups[review.ORDINARY]) == ["Heading"]
    assert groups[review.SEEN] == []
    # Seen when a file was cleared: folded away whatever its level, wherever it turns up.
    seen = {ledger.miss_key(v) for v in ("Ylvarra Qzm", "482077", "Vqzpl")}
    groups = review.miss_groups(misses, seen)
    assert _values(groups[review.NEW]) == ["Brshnlp", "913355", "Wbxx"]
    assert sorted(_values(groups[review.SEEN])) == ["482077", "Vqzpl", "ylvarra qzm"]
    assert review.miss_counts(FILES, seen, focused=True) == {
        "review": "focused", "on_sheet": 7, review.NEW: 3, review.LOOK: 0, review.ORDINARY: 1, review.SEEN: 3}
    assert review.miss_counts(FILES, seen, focused=False) == {"review": "full", "on_sheet": 7}


def _write(tmp_path, **kw) -> str:
    path = tmp_path / "review.html"
    review.write(path, matter=Path("Matter 081"), out_dir=Path("Matter 081") / "redacted",
                 profile=SimpleNamespace(name="client", description="", spacy_model="model"), files=FILES, skipped=[],
                 names_info={"entries": 1}, keep_count=0,
                 totals={"files": 2, "skipped": 0, "failed": 0, "redactions": 0, "distinct": 0, "misses": 10, "blocked": 0},
                 **kw)
    return path.read_text(encoding="utf-8").split("<h2>Possible misses", 1)[1].split("<h2>", 1)[0]


def test_the_sheet_lists_open_only_what_is_new_and_worth_reading(tmp_path):
    seen = {ledger.miss_key(v) for v in ("Ylvarra Qzm", "482077")}
    section = _write(tmp_path, focused=True, misses_seen=seen)
    shown = _open(section)
    assert "<h3>New and worth reading (3)</h3>" in shown and section.startswith(" (7)</h2>")
    for value in ("Brshnlp", "913355", "Wbxx"):
        assert f"<td>{value}</td>" in shown
    for value in ("ylvarra qzm", "482077", "Vqzpl", "Heading"):
        assert value not in shown
    assert "<td>Vqzpl</td>" in _folded(section, "Worth a look")
    assert "<td>Heading</td>" in _folded(section, "Probably ordinary words")
    assert "<td>ylvarra qzm</td>" in _folded(section, "Seen before") and "<td>482077</td>" in _folded(section, "Seen before")
    assert "<h3>Likely" not in section
    # Nothing new: the open list says so, and every value is still on the sheet.
    everything = {m["key"] for m in review.miss_values(FILES).values()}
    section = _write(tmp_path, focused=True, misses_seen=everything)
    assert "<h3>New and worth reading (0)</h3>\n" in section and "<td>" not in _open(section)
    assert _folded(section, "Seen before").count("<tr><td>") == 7


def test_a_full_sheet_lists_every_value_under_its_level_whatever_was_seen(tmp_path):
    everything = {m["key"] for m in review.miss_values(FILES).values()}
    plain = _write(tmp_path)
    assert _write(tmp_path, focused=False, misses_seen=everything) == plain          # seen or not: the same sheet
    assert plain.index("<h3>Likely (4)</h3>") < plain.index("<h3>Worth a look (2)</h3>") \
        < plain.index("<summary>Probably ordinary words (1)</summary>")
    shown = _open(plain)
    for value in ("ylvarra qzm", "913355", "Wbxx", "Brshnlp", "482077", "Vqzpl"):
        assert f"<td>{value}</td>" in shown
    assert "Heading" not in shown and plain.count("<details>") == 1
    assert "New and worth reading" not in plain and "Seen before" not in plain and "focused" not in plain


# ── A matter: seen at clear time, folded away on the next run ──────────────


def test_a_value_seen_when_its_file_was_cleared_is_folded_away_on_the_next_run(tmp_path):
    m = _matter(tmp_path)
    run(m)
    s = _summary(m)["possible_miss_values"]
    section = _section(m)
    assert s["review"] == "focused" and s[review.NEW] >= 1 and s[review.SEEN] == 0
    assert s["on_sheet"] == s[review.NEW] + s[review.LOOK] + s[review.ORDINARY]
    assert "<td>482077</td>" in _open(section) and f"<h3>New and worth reading ({s[review.NEW]})</h3>" in section
    # What the run recorded for the file is what the sheet tests: the same keys.
    rec = json.loads((m / "_redact" / "manifest.json").read_text(encoding="utf-8"))["sources"]["letter.txt"]
    assert ledger.miss_key("482077") in rec["miss_keys"] and len(rec["miss_keys"]) == s["on_sheet"]
    # Not cleared yet: a rerun shows the same.
    run(m)
    assert _summary(m)["possible_miss_values"] == s
    check.run_check(m, CONFIG)
    assert ledger.clear(m, as_is=True).cleared_now == 1
    assert set(rec["miss_keys"]) <= ledger.load(m / "_redact").misses_seen
    run(m)
    after = _summary(m)["possible_miss_values"]
    section = _section(m)
    assert after == {"review": "focused", "on_sheet": s["on_sheet"], review.NEW: 0, review.LOOK: 0, review.ORDINARY: 0,
                     review.SEEN: s["on_sheet"]}
    assert "482077" not in _open(section) and "<td>482077</td>" in _folded(section, "Seen before")
    # A new file: the number seen before stays folded there too; a number nobody has seen is open.
    (m / "second.txt").write_text("The dial showed 482077 again, then 913355 the next day.\n", encoding="utf-8")
    run(m)
    section = _section(m)
    assert "<td>913355</td>" in _open(section) and "482077" not in _open(section)
    assert _summary(m)["possible_miss_values"][review.NEW] >= 1
    # run --full-review: every value under its level, as a full review lists them.
    run(m, full_review=True)
    section = _section(m)
    full = _summary(m)["possible_miss_values"]
    assert full["review"] == "full" and set(full) == {"review", "on_sheet"} and full["on_sheet"] > after["on_sheet"]
    assert "<h3>Likely (" in section and "<td>482077</td>" in _open(section) and "Seen before" not in section


def test_strict_shows_every_value_however_many_files_were_cleared(tmp_path):
    m = _matter(tmp_path)
    run(m, "strict")
    before, levels = _section(m), _summary(m)["possible_misses_by_level"]
    assert "<h3>Likely (" in before and "<td>482077</td>" in _open(before)
    check.run_check(m, CONFIG)
    ledger.clear(m, as_is=True)
    assert ledger.miss_key("482077") in ledger.load(m / "_redact").misses_seen
    run(m, "strict")
    assert _section(m) == before and _summary(m)["possible_misses_by_level"] == levels
    assert _summary(m)["possible_miss_values"] == {"review": "full", "on_sheet": before.count("<tr><td>")}


# ── The console ────────────────────────────────────────────────────────────


def test_console_lines_for_possible_misses_and_reuse(tmp_path):
    focused = {"possible_misses": 6631, "possible_misses_by_level": {"likely": 212, "check": 3000, "low": 3419},
               "possible_miss_values": {"review": "focused", "on_sheet": 5471, review.NEW: 31}}
    assert console._misses_line(focused) == "Possible misses: 5,471 values on the sheet; 31 new and worth reading"
    one = {**focused, "possible_miss_values": {"review": "focused", "on_sheet": 1, review.NEW: 0}}
    assert console._misses_line(one) == "Possible misses: 1 value on the sheet; 0 new and worth reading"
    full = {**focused, "possible_miss_values": {"review": "full", "on_sheet": 5471}}
    assert console._misses_line(full).startswith("Possible misses to check: 6631 (212 likely, 3000 worth a look, ")
    assert console._misses_line({"possible_misses": 0}) == "Possible misses to check: 0"          # an older summary
    # Files: what the first pass found new or changed; an unchanged file any pass wrote again.
    names = [f"f{n}" for n in range(146)]
    first = {"new": set(names[:2]), "changed": {names[2]}, "rewritten": {names[3]}, "kept": set(names[4:])}
    second = {"new": set(), "changed": set(), "rewritten": {names[0], names[4], names[5]}, "kept": set(names) - {
        names[0], names[4], names[5]}}
    assert console._reuse_line([first, second]) == (
        "Files: 146 (2 new, 1 changed, 143 unchanged: 140 kept as they were, 3 rewritten)")
    assert console._reuse_line([first]) == "Files: 146 (2 new, 1 changed, 143 unchanged: 142 kept as they were, 1 rewritten)"
    assert console._reuse_line([]) == ""
    # In a run.
    m = _matter(tmp_path)
    proc = cli("run", str(m), "--config", str(CONFIG), "--no-check", cwd=tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert re.search(r"(?m)^Possible misses: \d+ values? on the sheet; \d+ new and worth reading$", proc.stdout)
    assert "Files: 1 (1 new, 0 changed, 0 unchanged: 0 kept as they were, 0 rewritten)" in proc.stdout
    assert "Possible misses to check" not in proc.stdout
    proc2 = cli("run", str(m), "--config", str(CONFIG), "--no-check", "--full-review", cwd=tmp_path)
    assert "Possible misses to check: " in proc2.stdout and "on the sheet" not in proc2.stdout
    assert "Files: 1 (0 new, 0 changed, 1 unchanged: 1 kept as they were, 0 rewritten)" in proc2.stdout
    for p in (proc, proc2):
        assert_no_secrets(p.stdout + p.stderr)
