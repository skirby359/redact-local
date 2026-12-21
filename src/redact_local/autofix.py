"""Put what ``check`` found into names.txt, so names.txt stays the one list the user edits.

Called by ``run`` (profile ``check_after_run``) after the output is written:

- A known value written another way (an OCR spelling of a listed address, a name in
  capitals): the spelling goes onto that value's own line, which keeps its state. An active
  line redacts the new spelling on the next pass; a commented-out line stays commented out.
- A word beside a person's placeholder, or a word of a person's name on its own, and an
  identifier shape the scan missed (a date of birth, a licence or account number, an address
  OCR ran together): a new line, UNcommented, so it is redacted. The user comments a line out
  to leave the value in.

- What the local AI review points at: a new ``VALUE:`` line (matched as written, never split
  into words, so a garbled phone or address works and a business the model took for a person
  doesn't redact its words everywhere), uncommented and noted "found by local AI".

Findings marked reviewed (``check --ok``) are left alone. So are findings a focused review
graded "probably nothing" (check.py), and findings whose every place is in a file the user
cleared and was there when they cleared it (ledger.py): only open "needs your eye" findings
are acted on.

Never written as a person line or a person's spelling, in any review: a value under three
letters, a contraction, ordinary words only, or words run together (``check._Words.junk_name``).
A name line redacts each of its words wherever the documents use them, so "said hello" or
"Iwould" as a person would take ordinary words out of every file. Such a finding stays open.

Values are written to names.txt, key.csv and check.txt only: never printed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from redact_local import names
from redact_local.placeholders import Registry

HEADING = ("# FOUND BY CHECK on {day}: missed by the scan, so redacted now. To leave one in, put \"# \" in front "
           "of it.")


@dataclass
class FixResult:
    spellings: int = 0          # spellings added to existing lines
    people: int = 0             # new lines for words beside or of a person's name
    identifiers: int = 0        # new lines for identifier shapes
    left_open: int = 0          # findings that could not be put on a line
    from_ai: int = 0            # of the new lines, those the local AI found
    rounds: int = 1             # rounds of fixes a run made
    lines: list[int] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.spellings or self.people or self.identifiers)


def merge(a: FixResult, b: FixResult) -> FixResult:
    """Two rounds' fixes as one, for the console."""
    return FixResult(spellings=a.spellings + b.spellings, people=a.people + b.people,
                     identifiers=a.identifiers + b.identifiers, left_open=b.left_open,
                     lines=sorted({*a.lines, *b.lines}), from_ai=a.from_ai + b.from_ai, rounds=a.rounds + b.rounds)


def _clean(value: str) -> str:
    return " ".join(re.sub(r"=>|[|#\[\]]", " ", value).split()).strip(" ,;:")


def apply(matter: Path, result, blocks: names.RunBlocks | None = None) -> FixResult:
    """``result``: a ``check.CheckResult`` for the matter's current output. ``blocks``: the
    run's blocks in names.txt, so a later round adds to the FOUND BY CHECK block the first
    round wrote instead of starting another under the same heading."""
    from redact_local import check
    from redact_local.detect import ident_for
    from redact_local.pipeline import PRIVATE

    private = matter / PRIVATE
    names_path = private / "names.txt"
    fix = FixResult()
    if not names_path.is_file():
        return fix
    registry = Registry(private / "key.csv")
    current = check.current_lines(names_path, registry)
    spellings = check.key_spellings(registry)
    index = names._NamesIndex(names_path.read_text(encoding="utf-8-sig"), spellings, current)

    attach: list[tuple[str, str]] = []
    new: list[names.Suggestion] = []
    value_lines: list[str] = []
    seen: set[str] = set()
    words = getattr(result, "words", None)

    def junk(value: str) -> bool:
        """Not to be written as a person or a person's spelling (see the module docstring)."""
        nonlocal words
        if words is None:
            words = check.load_words(matter)
        return words.junk_name(value)

    # result.open: not marked reviewed, not seen when its files were cleared and, in a focused
    # review, graded "needs your eye".
    for f in result.open:
        value = _clean(f.value)
        if not value or value.casefold() in seen:
            fix.left_open += 1
            continue
        seen.add(value.casefold())
        person = f.kind in {"word", "neighbour"} or (f.kind == "known" and f.category in {"PERSON", "NAME"})
        if person and junk(value):
            fix.left_open += 1
            continue
        if f.kind == "known" and f.placeholder:
            idxs, _extra = index.lines_for(f.placeholder)
            if idxs:
                if index.lines[idxs[0]].lstrip().startswith("#"):
                    fix.left_open += 1          # its line is commented out: the user decides that value
                else:
                    attach.append((f.placeholder, value))
                continue
            if registry.category.get(f.placeholder) == "VALUE":
                fix.left_open += 1              # a VALUE line the user commented out or deleted: their call
                continue
            if names.is_identifier(f.placeholder):
                new.append(names.Suggestion(value, f.placeholder, len(f.hits), f.files,
                                            registry.category.get(f.placeholder, f.category or "OTHER"),
                                            note="another spelling, found by check"))
                continue
            fix.left_open += 1
            continue
        if f.kind in {"word", "neighbour"}:
            ident = ident_for("PERSON", value)
            if registry.known(ident):
                fix.left_open += 1              # already a known spelling: its own line decides
                continue
            ph = registry.assign(ident, "PERSON", value)
            beside = f"beside [{f.placeholder}]" if f.kind == "neighbour" else f"part of [{f.placeholder}]'s name"
            new.append(names.Suggestion(value, ph, len(f.hits), f.files, "PERSON",
                                        note=f"{beside}, found by check"))
            continue
        if f.kind == "shape":
            ident = ident_for(f.category, value)
            known = registry.by_ident.get(ident)
            if known:
                idxs, _extra = index.lines_for(known)
                if idxs and not index.lines[idxs[0]].lstrip().startswith("#"):
                    attach.append((known, value))
                else:
                    fix.left_open += 1
                continue
            ph = registry.assign(ident, f.category, value)
            new.append(names.Suggestion(value, ph, len(f.hits), f.files, f.category,
                                        note=f"{f.category.lower()} shape, found by check"))
            continue
        if f.kind == "ai":
            # A VALUE line, matched as written and never split into words: a model's "name" can be
            # a business or a phrase, and a person line would redact each of its words everywhere.
            # Also works whatever the OCR did (a garbled phone has too few digits for a phone line).
            kind = "name" if f.category == "PERSON" else f.category.lower()
            value_lines.append(f"VALUE: {value}   # {kind}, found by local AI, "
                               f"{len(f.hits)} place(s) in {f.files} file(s)")
            continue
        fix.left_open += 1

    if new:
        registry.save()
    if attach:
        res = names.add_spellings(names_path, attach, check.key_spellings(registry), current, keep_comment=True)
        fix.spellings = res.added
        fix.lines += res.lines
    if new or value_lines:
        entries = [names._suggestion_line(s, active=True) for s in new] + value_lines
        fresh = ["#", HEADING.format(day=date.today().isoformat()), *entries]
        mark = blocks.mark() if blocks is not None else 0
        added = names.write_block(names_path, blocks, "check", fresh, lambda old: {len(old): entries},
                                  keep_state=True)
        if blocks is not None:
            fix.lines = blocks.moved(fix.lines, mark)   # a spelling's line below the block moved down
        fix.lines += added[-len(entries):]
        fix.people = sum(1 for s in new if s.category == "PERSON")
        fix.identifiers = len(new) - fix.people + len(value_lines)
        fix.from_ai = len(value_lines) + sum(1 for s in new if "local AI" in (s.note or ""))
    fix.lines.sort()
    return fix
