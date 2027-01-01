"""Look for personal data a run left in the output, before anyone reads it.

    redact-local check <matter> [--ok F3 F7 neighbour ...] [--clear-ok] [--all]

Reads the matter's redacted output, ``key.csv`` and ``names.txt`` and looks for the
following. The redacted copies in ``_redact\\copies`` (Word, PDF, images) are read the way a
run reads an original (text layer and OCR), and their metadata is searched too, as
"copies\\<file> [metadata]".

1. Known values: a spelling the key holds, or an alias on any names.txt line (commented-out
   suggestions too), still in the output. It was redacted somewhere, so finding it elsewhere
   is a miss. Not in an opt-in run for a value the run left in on purpose (its names.txt
   line is commented out and the user has seen it): those are skipped in every check.
2. Name words: one word of a person's known spelling, capitalized, on its own.
3. Neighbours: a capitalized word right next to a person's placeholder ("[PERSON-3], Jane",
   "JANE' [PERSON-3]"): usually the half of the name nobody listed.
4. Shapes: the run's own pattern detectors (addresses, VINs, plates, emails, phones...) run
   again over the output, plus SSNs and card numbers.
5. Local AI (localai.py): a model running on this computer reads the output and points at
   personal data the detectors missed. Each item must be found in the text; then it is a
   finding like the others. Off, or skipped with a note, when no model is running.
6. names.txt problems: one role on several lines (numbered as different people), a role typed
   on a line that is still commented out, two lines carrying the same suggestion note.

Ordinary English words, keep-list terms, form labels and citations are skipped.

The console gets counts, finding ids, placeholders and names.txt line numbers only. Each
finding, with its text, file and line, goes to ``_redact/check.txt`` (for the user, never for
Claude) and ``_redact/check.json`` (for ``adopt``, which adds a finding's word to that
person's names.txt line without anyone typing it).

Reviewed marks: once the user has read a finding in check.txt and decided it is fine,
``--ok F3 F7`` (or a kind: ``--ok neighbour``) marks it reviewed. Marks go to
``_redact/check-ok.json`` as hashes only (no values): the finding (kind and value) and each
place it was found (file and surrounding text). A finding stays reviewed across reruns
until it turns up somewhere new. ``publish`` refuses while a finding of kinds 1-4 is
neither fixed nor marked; names.txt problems don't hold up publish.

Grades (profile ``review``, see profiles.toml). In "full" review every finding is open, as
above. In "focused" review each finding gets a grade and the rule that gave it (``_Grader``):

- "eye": needs the user's eye. Open: exit code 5, ``publish`` and the run's own fixes
  (autofix.py) act on these.
- "low": probably nothing. A capitalized word beside a placeholder that is a month, ordinary
  or keep-list words run together, one letter off an ordinary word, the start of one, or a
  single word in OCR'd text. One line each at the end of check.txt, with the rule. Never
  given to a word close to a listed name, or beside a person listed by one name only.

Focused review also leaves out what is not a finding at all: a contraction or possessive of
an ordinary word ("I'm", "What's"), ordinary and calendar words joined by hyphens
("October-November"), a known value made only of ordinary words where it isn't capitalized
(an ordinary phrase an older run stored in the key as someone's spelling), and the second
report of one place (a word beside a placeholder that is already a known value there).
``check --full-review`` and ``run --full-review`` use full review whatever the profile says.

Cleared files (ledger.py). Once the user has cleared a file (``redact-local clear``), a
finding that file had when it was cleared is hidden there: counted, not listed, and never
open. A finding with a new key in a cleared file is shown and graded as usual; so is every
finding in a file that is new or has re-opened. A finding with places in both is listed
with its new places only. ``--all`` lists everything, in the report and on the console;
nothing it adds becomes open. This is the same in every profile: only ``clear`` hides
anything, and only the user runs it.
"""

from __future__ import annotations

import bisect
import hashlib
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from redact_local import build, citations, ledger, names, patterns
from redact_local.config import (
    config_dir, flexible_term_regex, load_common_words, load_keep_terms, load_profile, normalize_term,
)
from redact_local.errors import SafeError
from redact_local.pipeline import COPIES, OUT_NAME, PRIVATE, matter_paths
from redact_local.placeholders import Registry

CHECK_TXT, CHECK_JSON, CHECK_OK = "check.txt", "check.json", "check-ok.json"
GATED = ("known", "neighbour", "word", "shape", "ai")   # possible personal data: publish waits on these
_PH = re.compile(r"\[([A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*)\]")
_CONTACT_SUFFIX = re.compile(r"-(?:EMAIL|PHONE|HANDLE)(?:-\d+)?$")
_NOTE = re.compile(r"#\s*\[([A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*)\]")
_WORD = r"[^\W\d_](?:[^\W\d_]|['’-])*"   # any script: a Cyrillic surname beside a placeholder counts too
# Words that sit next to a name without being part of it.
_BESIDE_NAMES = {
    "dear", "hi", "hello", "hey", "mr", "mrs", "ms", "miss", "mx", "dr", "attn", "re", "fwd", "fw",
    "cc", "bcc", "from", "to", "by", "per", "thanks", "regards", "sincerely", "via", "and", "or",
}
# Months and weekdays, and how they are shortened.
_CALENDAR = frozenset("""
    january february march april may june july august september october november december
    jan feb mar apr jun jul aug sep sept oct nov dec
    monday tuesday wednesday thursday friday saturday sunday mon tue tues wed thu thur thurs fri sat sun
""".split())
# What follows the apostrophe in a contraction or a possessive: I'm, I've, What's, We'd, Don't.
_CONTRACTION_TAILS = frozenset({"s", "m", "d", "t", "re", "ve", "ll"})
_CONTRACTION = re.compile(r"(.+)['’]([^\W\d_]{1,2})")
_INNER_CAPITAL = re.compile(r"[a-z][A-Z]")
_LEADING_HUMP = re.compile(r"[A-Z][a-z]+(?=[A-Z])")
GRADES = ("eye", "low")
_SSN = re.compile(r"(?<![\d-])\d{3}-\d{2}-\d{4}(?![\d-])")
_CARD = re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)")
_DIGIT_CATEGORIES = patterns.DIGIT_CATEGORIES


@dataclass
class Hit:
    file: str
    line: int
    context: str
    seen: bool = False       # in a cleared file that had this finding when it was cleared


@dataclass
class Finding:
    id: str
    kind: str                # known | word | neighbour | shape | ai | names
    placeholder: str = ""    # whose it is, if anyone's
    names_line: int = 0      # names.txt line, if known
    category: str = ""
    value: str = ""          # private: check.txt / check.json only
    note: str = ""           # names.txt problems: a description without values
    hits: list[Hit] = field(default_factory=list)
    key: str = ""            # hash of kind and value: what a reviewed mark is filed under
    reviewed: bool = False   # marked reviewed (check --ok) and found nowhere new since
    grade: str = "eye"       # eye (needs the user's eye) | low (probably nothing): see _Grader
    why: str = ""            # the rule that gave the grade, without values
    typed_hits: int = 0      # places outside OCR'd text (a neighbour only in OCR text can be OCR noise)
    seen_key: str = ""       # what a cleared file's "seen" set holds for this finding (_seen_key)

    @property
    def files(self) -> int:
        return len({h.file for h in self.hits})

    @property
    def seen_places(self) -> int:
        """Places in cleared files that had this finding when they were cleared."""
        return sum(1 for h in self.hits if h.seen)

    @property
    def hidden(self) -> bool:
        """Every place is one the user has already cleared: counted, not listed, never open."""
        return bool(self.hits) and all(h.seen for h in self.hits)

    def places(self, everything: bool = False) -> list[Hit]:
        """The places to list: the new ones, or with ``everything`` (check --all) all of them."""
        return self.hits if everything else [h for h in self.hits if not h.seen]

    def hit_hashes(self) -> list[str]:
        return sorted({_hash(h.file.replace("\\", "/").casefold(), h.context) for h in self.hits})


@dataclass
class CheckResult:
    matter: Path
    files: int
    findings: list[Finding]
    skipped_values: int      # ordinary words, keep-list terms and form labels not searched
    report: Path
    data: Path
    left_in: int = 0         # opt-in: values the run left in on purpose, not reported
    copies: int = 0          # redacted copies (Word, PDF, images) read back and checked
    copies_unreadable: int = 0
    metadata_findings: int = 0   # findings in a copy's metadata
    marked: int = 0          # findings this call marked reviewed (--ok)
    ai: object = None        # localai.Status, or None when the review is off
    review: str = "full"     # full (every finding open) | focused (graded): how this check was made
    # Focused review: names.txt lines of people listed by one name only. A word beside their
    # placeholder is never graded "low": it may be the half of the name nobody listed.
    one_name_lines: list[int] = field(default_factory=list)
    timing: dict = field(default_factory=dict)   # seconds: check, copies_read_back
    words: object = None     # the _Words this check used, for autofix
    # Where the matter's files stand (ledger.View.counts): cleared, new, reopened and why.
    file_states: dict = field(default_factory=dict)
    show_all: bool = False   # check --all: list the findings seen when their files were cleared too

    def of(self, kind: str) -> list[Finding]:
        return [f for f in self.findings if f.kind == kind]

    @property
    def reviewed(self) -> list[Finding]:
        return [f for f in self.findings if f.kind in GATED and f.reviewed]

    @property
    def open(self) -> list[Finding]:
        """Possible personal data nobody has fixed or marked reviewed, graded "eye" (in full
        review every finding is), with a place the user hasn't cleared: publish, exit code 5
        and the run's own fixes wait on these."""
        return [f for f in self.findings if f.kind in GATED and not f.reviewed and f.grade == "eye" and not f.hidden]

    @property
    def low(self) -> list[Finding]:
        """Focused review: findings graded "probably nothing" and not marked reviewed. Listed
        in the report, one line each; nothing waits on them."""
        return [f for f in self.findings if f.kind in GATED and not f.reviewed and f.grade == "low" and not f.hidden]

    @property
    def seen(self) -> list[Finding]:
        """Findings whose every place is in a cleared file that had them when it was cleared."""
        return [f for f in self.findings if f.hidden]


def _hash(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:32]


def _seen_key(kind: str, key: tuple) -> str:
    """What a cleared file's "seen" set holds for a finding: its kind and value. A word beside
    a placeholder is filed without the placeholder, so renaming a person (``roles``) doesn't
    make the findings the user has already seen look new."""
    if kind == "neighbour":
        key = key[1:]
    return _hash("seen", kind, *map(str, key))


def _load_marks(private: Path) -> dict[str, set[str]]:
    path = private / CHECK_OK
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {str(k): {str(x) for x in v} for k, v in data["marks"].items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise SafeError("The reviewed-marks file (_redact\\check-ok.json) could not be read. Delete it and mark "
                        "the findings again, or run check with --clear-ok.") from None


def _save_marks(private: Path, marks: dict[str, set[str]]) -> None:
    (private / CHECK_OK).write_text(json.dumps(
        {"version": 1, "note": "Findings marked reviewed by 'check --ok'. Hashes only.",
         "marks": {k: sorted(v) for k, v in sorted(marks.items())}}, indent=1), encoding="utf-8")


def _mark(private: Path, current: str, tokens: list[str], marks: dict[str, set[str]]) -> int:
    """Add the findings ``tokens`` names (ids or kinds, from the last check) to ``marks``."""
    from redact_local.errors import UsageError

    path = private / CHECK_JSON
    if not path.is_file():
        raise SafeError("No check results for this matter yet. Run 'redact-local check', read check.txt, then mark "
                        "findings reviewed.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        last = {f["id"]: f for f in data["findings"]}
    except (OSError, ValueError, KeyError, TypeError):
        raise SafeError("The check results file could not be read. Run 'redact-local check' again.") from None
    if data.get("fingerprint") != current:
        raise SafeError("The output has changed since the check you read (a rerun?), so its finding ids may mean "
                        "something else now. Run 'redact-local check', read check.txt, then mark findings.")
    chosen: dict[str, dict] = {}
    for tok in tokens:
        t = tok.strip().casefold()
        if t in GATED:
            chosen.update({i: f for i, f in last.items() if f.get("kind") == t})
            continue
        f = last.get(tok.strip().upper())
        if f is None:
            raise UsageError("One of those isn't a finding id from the last check (F1, F2 ...) or a kind ("
                             f"{', '.join(GATED)}). Nothing was marked.")
        if f.get("kind") not in GATED:
            raise UsageError(f"{f['id']} is a names.txt problem: fix names.txt instead of marking it.")
        chosen[f["id"]] = f
    n = 0
    for f in chosen.values():
        if not f.get("mark_key"):
            raise SafeError("The last check was made by an older version. Run 'redact-local check' again, then mark "
                            "findings.")
        before = set(marks.get(f["mark_key"], set()))
        marks.setdefault(f["mark_key"], set()).update(f.get("mark_hits", []))
        n += marks[f["mark_key"]] != before or not before
    return n


def current_lines(names_path: Path, registry: Registry) -> dict[int, str]:
    """names.txt line number -> the placeholder that active line produces now."""
    from redact_local.detect import ident_for

    out = {}
    if not names_path.is_file():
        return out
    nf = names.parse(names_path, existing=registry.primary, retired=registry.retired)   # as a run does
    for e in nf.entries:
        ph = e.placeholder_base or registry.by_ident.get(ident_for("PERSON", e.canonical)) or e.known_as
        if ph:
            out[e.line_no] = ph
    for v in nf.values:
        ph = v.placeholder_base or registry.by_ident.get(ident_for("VALUE", v.canonical))
        if ph:
            out[v.line_no] = ph
    return out


def key_spellings(registry: Registry) -> dict[str, list[str]]:
    return {ph: [v for v in [registry.primary.get(ph), *values] if v] for ph, values in registry.rows.items()}


class _Pool:
    """Word sets looked up as one (for ``names._glue_segments``), without one word."""

    def __init__(self, *sets, without: str = ""):
        self.sets, self.without = sets, without

    def __contains__(self, word) -> bool:
        return word != self.without and any(word in s for s in self.sets)


class _Words:
    """Ordinary-word, keep-list and form-label tests, shared by every check.

    ``focused`` (the profile's ``review``): ``skip_word`` also skips contractions,
    possessives and hyphen compounds of ordinary words (``compound``)."""

    def __init__(self, english: set[str], common: set[str], keep_terms: list[str], focused: bool = False):
        self.english, self.common = english, common
        self.keep_norm = {normalize_term(t) for t in keep_terms}
        self.keep_res = [re.compile(flexible_term_regex(t), re.I) for t in keep_terms]
        self.focused = focused
        # The words of keep-list terms that are no ordinary words (the "Example" of "Example
        # Legal"), to spot a kept name run together ("Examplelegal").
        self.keep_words = {w.lower() for t in keep_terms for w in re.findall(r"[^\W\d_]{3,}", t)
                           if not self.ordinary(w)}
        self._sorted: list[str] | None = None

    def ordinary(self, word: str) -> bool:
        w = word.lower().strip("'’-.")
        forms = {w, w[:-1] if w.endswith("s") else w, w[:-2] if w.endswith("es") else w}
        return any(f in self.english or f in self.common for f in forms if f)

    def label(self, word: str) -> bool:
        return word.lower().strip("'’-.:") in names._FIELD_LABELS

    def kept(self, value: str) -> bool:
        return normalize_term(value) in self.keep_norm

    def plain_skip(self, word: str) -> bool:
        """A word that is no finding in any review: ordinary, a form label, a keep-list term,
        a greeting or title, a name particle or suffix, or one letter."""
        w = word.strip("'’-.")
        low = w.lower()
        return (len(w) < 2 or self.ordinary(w) or self.label(w) or self.kept(w)
                or low in _BESIDE_NAMES or low in names._PARTICLES or low in names._SUFFIXES)

    def skip_word(self, word: str) -> bool:
        return self.plain_skip(word) or (self.focused and self.compound(word))

    def compound(self, word: str) -> bool:
        """A contraction or possessive of an ordinary word ("I'm", "I've", "What's", "Don't"),
        or ordinary and calendar words joined by hyphens ("October-November", "Follow-Up")."""
        w = word.strip("'’-.")

        def plain(part: str) -> bool:
            return self.plain_skip(part) or part.lower() in _CALENDAR

        if "-" in w:
            return all(p and plain(p) for p in w.split("-"))
        m = _CONTRACTION.fullmatch(w)
        if not m or m.group(2).lower() not in _CONTRACTION_TAILS:
            return False
        head = m.group(1)
        if m.group(2).lower() == "t":            # "Don't", "Isn't", "Can't": the n belongs to "not"
            return head[-1:].lower() == "n" and (plain(head) or plain(head[:-1]))
        return plain(head)

    def calendar(self, word: str) -> bool:
        return word.lower().strip("'’-.") in _CALENDAR

    def run_together(self, word: str) -> bool:
        """Ordinary or keep-list words run into one token (``names._glue_segments``), with
        something to show it: a capital inside ("TransFluid"), or a keep-list word among them
        ("Examplelegal" when "Example Legal" is kept). Without either, a surname made of two
        words ("Goldman", "Newsome") would pass for a run-together phrase; "McDonald" and
        "VanHorn" (a name prefix before the capital) are not taken either. Words OCR ran
        together with neither sign ("Iwould") are graded by being in OCR'd text."""
        if not word.isalpha():
            return False
        low = word.lower()
        pool = _Pool(self.english, self.common, self.keep_words, without=low)
        if not names._glue_segments(low, pool, False):
            return False
        hump = _LEADING_HUMP.match(word)
        if hump and hump.group(0).lower() in names._NAME_PREFIXES:
            return False
        if _INNER_CAPITAL.search(word):
            return True
        # A keep-list word (one that is no ordinary word) with ordinary or keep-list words
        # around it.
        for kw in self.keep_words:
            i = low.find(kw) if kw != low else -1
            while i >= 0:
                if (names._glue_segments(low[:i], pool, False)
                        and names._glue_segments(low[i + len(kw):], pool, False)):
                    return True
                i = low.find(kw, i + 1)
        return False

    def near_ordinary(self, word: str) -> bool:
        """One edit (a letter dropped, added, wrong, or two swapped) from an ordinary word of
        six letters or more: a misspelled word ("Transmision"), far more often than a name."""
        from redact_local.detect import _edit_distance

        low = word.lower()
        if not (low.isascii() and low.isalpha()) or len(low) < 5:
            return False
        letters = "abcdefghijklmnopqrstuvwxyz"
        near = set()
        for i in range(len(low) + 1):
            near.update(low[:i] + c + low[i:] for c in letters)
            if i < len(low):
                near.update(low[:i] + c + low[i + 1:] for c in letters)
                near.add(low[:i] + low[i + 1:])
            if i < len(low) - 1:
                near.add(low[:i] + low[i + 1] + low[i] + low[i + 2:])
        near.discard(low)
        return any(len(c) >= 6 and self.ordinary(c) and _edit_distance(low, c, 1) <= 1 for c in near)

    def cut_short(self, word: str) -> bool:
        """Three to five letters that start a longer ordinary word ("Trans", "Approx")."""
        low = word.lower()
        if not low.isalpha() or not 3 <= len(low) <= 5:
            return False
        if self._sorted is None:
            self._sorted = sorted({*self.english, *self.common})
        i = bisect.bisect_right(self._sorted, low)
        return i < len(self._sorted) and self._sorted[i].startswith(low)

    def junk_name(self, value: str) -> bool:
        """What must never be written to names.txt as a person or a person's spelling: under
        three letters, a contraction, ordinary words only, or words run together. As a name
        line, each of its words would be redacted wherever the documents use it."""
        tokens = re.findall(_WORD, value)
        if sum(c.isalpha() for c in value) < 3 or not tokens:
            return True
        if all(self.plain_skip(t) or self.compound(t) for t in tokens):
            # Ordinary words only. Two or more, each with a capital, can still be a name
            # ("Will Grant"): that one is written, as it always was.
            return not (len(tokens) > 1 and all(t[0].isupper() for t in tokens))
        return len(tokens) == 1 and self.run_together(tokens[0].strip("'’-"))

    def keep_spans(self, text: str) -> list[tuple[int, int]]:
        return [m.span() for rx in self.keep_res for m in rx.finditer(text)]

    def mostly_kept(self, value: str) -> bool:
        """A keep-list term plus ordinary words ("Example Brakes" when "Example" is kept)."""
        rest = value
        for rx in self.keep_res:
            rest = rx.sub(" ", rest)
        if rest == value:
            return False
        return all(self.skip_word(t) for t in re.findall(r"[^\W\d_]+", rest))


class _Doc:
    """One output file: its text, the same text with placeholders and the header blanked,
    and a line-number lookup."""

    def __init__(self, path: Path | None, rel: str, text: str | None = None):
        self.rel = rel
        self.text = path.read_text(encoding="utf-8", errors="replace") if text is None else text
        masked = _PH.sub(lambda m: " " * len(m.group(0)), self.text)
        if self.text.startswith("[redact-local "):
            end = self.text.find("\n")
            end = len(self.text) if end < 0 else end
            masked = " " * end + masked[end:]
        self.masked = masked
        self.starts = [0] + [m.end() for m in re.finditer("\n", self.text)]
        self._folded: str | None = None

    @property
    def folded(self) -> str:
        """The masked text with case folded (``patterns.fold``), made once: a value whose
        longest word isn't in it can't be in this file, so its pattern isn't run over it."""
        if self._folded is None:
            self._folded = patterns.fold(self.masked)
        return self._folded

    def line_of(self, pos: int) -> int:
        return bisect.bisect_right(self.starts, pos)

    def hit(self, a: int, b: int) -> Hit:
        ctx = self.text[max(0, a - 60):b + 60].replace("\r", "").replace("\n", " / ")
        return Hit(self.rel, self.line_of(a), ctx)


def _value_regex(value: str, category: str) -> re.Pattern | None:
    return patterns.known_value_regex(value, category)


def _capitalized(s: str) -> bool:
    first = next((c for c in s if c.isalpha()), "")
    return bool(first) and first.isupper()


def _names_lines(names_path: Path, registry: Registry) -> list[tuple[int, str, bool, list[str], str]]:
    """(line number, placeholder, active, aliases, role or "") for every person line."""
    if not names_path.is_file():
        return []
    current = current_lines(names_path, registry)
    out = []
    for no, raw in enumerate(names_path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if raw.rstrip() in names._BOILERPLATE or raw.startswith(names.SUGGEST_HEADER) or not raw.strip():
            continue
        active = not raw.lstrip().startswith("#")
        if names._PAGES_LINE.match(raw.strip()):
            continue              # "PAGES 6-7: Loan docs": pages to blank, not a person
        if _is_value_line(raw):
            continue              # a value matched whole (_value_lines), not a person
        aliases, _note = names._line_parts(names.normalize_entry(raw))
        if not aliases or (not active and "=>" not in raw):
            continue              # a plain comment, not a person line
        note = _NOTE.search(raw)
        ph = current.get(no) or (note.group(1) if note else "")
        out.append((no, ph, active, [names._strip_quotes(a) for a in aliases], names._line_role(raw) or ""))
    return out


def _is_value_line(raw: str) -> bool:
    body = raw.strip().lstrip("#").strip()
    return bool(names._VALUE_LINE.match(body)) or names._FROM_AI.search(raw) is not None


def _value_lines(names_path: Path, registry: Registry) -> list[tuple[int, str, bool, list[str], str]]:
    """(line number, placeholder now, active, forms, placeholder in the line's note) for each
    line matched whole: "VALUE:" lines and the local AI's lines."""
    if not names_path.is_file():
        return []
    current = current_lines(names_path, registry)
    out = []
    for no, raw in enumerate(names_path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not _is_value_line(raw):
            continue
        active = not raw.lstrip().startswith("#")
        noted = names.note_placeholder(names.normalize_entry(raw)) or ""
        body = names._INLINE_COMMENT.sub("", " " + raw.strip().lstrip("#").strip()).strip()
        m = names._VALUE_LINE.match(body)
        body = m.group(1) if m else body
        body = body.rsplit("=>", 1)[0] if "=>" in body else body
        forms = [names._strip_quotes(f) for f in body.split("|") if f.strip()]
        out.append((no, current.get(no, ""), active, forms, noted))
    return out


@dataclass(frozen=True)
class Known:
    """A value the matter knows, a spelling the key holds or a form on a names.txt line, and how
    to look for it."""
    value: str
    placeholder: str         # "" for a line whose value was never redacted
    category: str
    regex: re.Pattern
    word: str                # patterns.longest_word: a folded text without it can't hold the value
    capitals: str = ""       # "first": counts only where it starts with a capital ("Will" the person,
    #                          not "will" the word); "each": where each of its words does; "": always

    def accepts(self, match: str) -> bool:
        if self.capitals == "first":
            return _capitalized(match)
        return not self.capitals or all(t[0].isupper() for t in re.findall(r"[^\W_]+", match))

    def shown_in(self, text: str, folded: str) -> bool:
        """Whether ``text`` holds the value. ``folded``: ``patterns.fold(text)``."""
        return self.word in folded and any(self.accepts(m.group(0)) for m in self.regex.finditer(text))


def _all_values(registry: Registry, lines, vlines) -> dict[str, tuple[str, str, str]]:
    """Key spellings and names.txt aliases: casefolded value -> (value, placeholder, category)."""
    values: dict[str, tuple[str, str, str]] = {}
    # A line the local AI wrote as a person line before its finds became VALUE lines: the key still
    # holds the single words a person line redacted, which are not to be looked for any more.
    stale = {noted for _no, ph, _a, _f, noted in vlines if noted and noted != ph}
    # A VALUE placeholder exists only through its line: commented out or gone, the value is left
    # in on purpose (a "# VALUE:" line has no "=>" or note, so the opt-in state doesn't list it).
    active_values = {ph for _no, ph, active, _f, _n in vlines if active and ph}
    stale |= {ph for ph, cat in registry.category.items() if cat == "VALUE" and ph not in active_values}
    for _no, ph, active, forms, _noted in vlines:
        if active:
            for v in forms:
                values.setdefault(v.casefold(), (v, ph, "VALUE"))
    for ph, spellings in key_spellings(registry).items():
        if ph in stale:
            continue
        for v in spellings:
            values.setdefault(v.strip().casefold(), (v.strip(), ph, registry.category.get(ph, "")))
    for _no, ph, _active, aliases, role in lines:
        if role.upper() == names.KEEP_ROLE or ph in stale:
            continue
        for a in aliases:
            kind = names._classify(a).kind
            cat = {"email": "EMAIL", "phone": "PHONE", "handle": "HANDLE"}.get(kind, "NAME")
            if ph and names.is_identifier(ph):
                cat = registry.category.get(ph, cat)      # "# 1HGCM... =>  # [VIN-1]" is a VIN, not a name
            values.setdefault(a.casefold(), (a, ph, cat))
    return values


def _kept_lines(lines) -> set[str]:
    return {ph for _no, ph, active, _a, role in lines if ph and active and role.upper() == names.KEEP_ROLE}


def _to_look_for(values, words: _Words, left_in: set[str], keep_phs: set[str], focused: bool) -> tuple[list[Known], int]:
    """The values to look for, of those ``_all_values`` gives, and how many are skipped: ordinary
    words, keep-list terms and form labels. A value left in on purpose is neither."""
    out, skipped = [], 0
    for value, ph, cat in values.values():
        if ph in left_in:
            continue
        tokens = re.findall(r"[^\W_]+", value)
        if (ph in keep_phs or words.kept(value) or words.mostly_kept(value)
                or (len(tokens) == 1 and cat not in _DIGIT_CATEGORIES and words.skip_word(tokens[0]))):
            skipped += 1
            continue
        rx = _value_regex(value, cat)
        if rx is None:
            skipped += 1
            continue
        capitals = ""
        if cat in {"PERSON", "NAME"} and len(tokens) == 1:
            capitals = "first"       # "will" the word, not Will the person
        elif focused and cat in {"PERSON", "NAME"} and all(words.skip_word(t) for t in tokens):
            # Focused review: a person's "spelling" made only of ordinary words ("said hello",
            # which an older run stored in the key when a name ran on into the sentence) counts
            # only where each of its words has a capital.
            capitals = "each"
        out.append(Known(value, ph, cat, rx, patterns.longest_word(value, cat), capitals))
    return out, skipped


def known_values(names_path: Path, registry: Registry, words: _Words, left_in: set[str]) -> list[Known]:
    """What ``check`` looks for as a known value, for the redacted copies: a copy is made with
    the same list it is checked against. A phrase of ordinary words counts only with its
    capitals, as in focused review, so that a copy doesn't lose ordinary phrases."""
    lines = _names_lines(names_path, registry)
    values = _all_values(registry, lines, _value_lines(names_path, registry))
    return _to_look_for(values, words, left_in, _kept_lines(lines), focused=True)[0]


class _Grader:
    """Focused review: grade a finding "eye" or "low", with the rule that decided.

    Only a capitalized word beside a person's placeholder is ever "low": a known value, a
    word of a known name, an identifier shape and what the local AI points at are always
    "eye". The tests run in this order, and the first to answer wins:

    1. The person is listed by one name only: eye. The word may be the other half.
    2. The word is close to a listed name (``detect.name_word_match``, as the run matches
       OCR misreadings: that person's name words first, then every listed person's): eye.
    3. A month or weekday; ordinary or keep-list words run together; one edit from an
       ordinary word of six letters or more; three to five letters that start an ordinary
       word; or every place it was found is OCR'd text: low.
    4. Anything else: eye.
    """

    def __init__(self, words: _Words, one_name: set[str], own: dict[str, list[tuple[str, str]]],
                 listed: list[tuple[str, str]]):
        self.words, self.one_name, self.own, self.listed = words, one_name, own, listed

    def close_to_a_name(self, placeholder: str, word: str) -> bool:
        """The word, or a part of it before an apostrophe or between hyphens ("Fakertn's",
        "Fakertn-Jones"), is close to a name word of this person or of anyone listed."""
        from redact_local.detect import name_word_match

        tokens = self.own.get(placeholder, []) + self.listed
        if not tokens:
            return False
        parts = {word, *(p for p in re.split(r"['’-]", word) if len(p) >= 3)}
        return any(name_word_match(p, tokens, self.words.ordinary, self.words.kept) is not None for p in parts)

    def grade(self, f: Finding) -> tuple[str, str]:
        if f.kind != "neighbour":
            return "eye", {"known": "a known value", "word": "a word of a known person's name",
                           "shape": "an identifier shape", "ai": "pointed at by the local AI"}.get(f.kind, "")
        w = f.value.strip("'’-")
        if f.placeholder in self.one_name:
            return "eye", "this person is listed by one name only, so the word may be the other half"
        if self.close_to_a_name(f.placeholder, w):
            return "eye", "close to a listed name"
        if self.words.calendar(w):
            return "low", "a month or weekday"
        if self.words.run_together(w):
            return "low", "ordinary or keep-list words run together"
        if self.words.near_ordinary(w):
            return "low", "one letter off an ordinary word"
        if self.words.cut_short(w):
            return "low", "the start of an ordinary word"
        if f.hits and not f.typed_hits:
            return "low", "a single word in OCR'd text"
        return "eye", "a capitalized word beside a person's placeholder that no rule explains"


def _grade(f: Finding, grader: _Grader | None) -> tuple[str, str]:
    """("eye" | "low", the rule). ``grader`` None: full review, where nothing is demoted."""
    if f.kind not in GATED:
        return "eye", ""
    if grader is None:
        return "eye", "full review: every finding is open"
    return grader.grade(f)


def _name_words(values) -> list[str]:
    """The words of names worth matching a misspelling against: letters only, four or more."""
    out = []
    for v in values:
        for tok in names._name_tokens(v):
            t = tok.strip(".").lower()
            if len(t) >= 4 and t.isalpha() and t not in out:
                out.append(t)
    return out


def load_words(matter: Path, config=None, focused: bool = False) -> _Words:
    """The word tests a check of this matter uses (its last run's profile, keep lists,
    names.txt KEEP lines)."""
    from redact_local import detect

    private = matter / PRIVATE
    cfg = config_dir(config)
    profile = load_profile(_last_profile(matter / OUT_NAME), cfg)
    names_path = private / "names.txt"
    nf = names.parse(names_path) if names_path.is_file() else names.NamesFile()
    return _Words(detect.english_words(detect._analyzer(profile.spacy_model), profile.spacy_model),
                  load_common_words(cfg), load_keep_terms(profile, cfg, private) + nf.keep, focused=focused)


def _last_profile(out_dir: Path) -> str:
    try:
        return json.loads((out_dir / "_summary.json").read_text(encoding="utf-8")).get("profile") or "client"
    except (OSError, ValueError):
        return "client"


def run_check(path, config=None, ok: list[str] | None = None, clear_ok: bool = False,
              full_review: bool = False, show_all: bool = False) -> CheckResult:
    """``ok``: finding ids (or kinds) from the last check to mark reviewed first; ``clear_ok``:
    drop every reviewed mark first. ``full_review``: every finding open, whatever the
    profile's ``review`` says (it can only widen: there is no way to ask for less).
    ``show_all``: also list the findings seen when their files were cleared."""
    import time

    from redact_local import detect
    from redact_local.detect import ident_for, ocr_ranges

    started = time.perf_counter()
    matter, _scope = matter_paths(path)
    private, out_dir = matter / PRIVATE, matter / OUT_NAME
    if not out_dir.is_dir() or not (private / "key.csv").is_file():
        raise SafeError("This matter has no redacted output yet. Run it first.")
    marks = {} if clear_ok else _load_marks(private)
    marked = _mark(private, fingerprint(out_dir, private / COPIES), ok, marks) if ok else 0
    if ok or clear_ok:
        _save_marks(private, marks)
    cfg = config_dir(config)
    profile = load_profile(_last_profile(out_dir), cfg)
    # Copies are read back (OCR'd) with the models the run used, so the run's cache serves.
    from redact_local.extract import use_ocr_models

    use_ocr_models(profile.ocr_models)
    focused = profile.review == "focused" and not full_review
    names_path = private / "names.txt"
    nf = names.parse(names_path) if names_path.is_file() else names.NamesFile()
    words = _Words(detect.english_words(detect._analyzer(profile.spacy_model), profile.spacy_model),
                   load_common_words(cfg), load_keep_terms(profile, cfg, private) + nf.keep, focused=focused)
    registry = Registry(private / "key.csv")
    docs = [_Doc(p, str(p.relative_to(out_dir))) for p in sorted(out_dir.rglob("*.txt"))]
    copy_docs, unreadable, read_back_seconds = _copy_docs(private / COPIES, private)
    docs += copy_docs
    person_phs = {ph for ph, cat in registry.category.items()
                  if cat in {"PERSON", "NAME"} and not _CONTACT_SUFFIX.search(ph)}
    person_phs -= {noted for _no, _ph, _a, _f, noted in _value_lines(names_path, registry)}
    lines = _names_lines(names_path, registry)
    line_of_ph, line_of_value = {}, {}
    for no, ph, active, aliases, _role in lines:
        if ph and (active or ph not in line_of_ph):
            line_of_ph[ph] = no
        for a in aliases:
            line_of_value.setdefault(" ".join(re.findall(r"[^\W_]+", a.casefold())), no)

    def names_line(ph: str, value: str) -> int:
        return line_of_ph.get(ph) or line_of_value.get(" ".join(re.findall(r"[^\W_]+", value.casefold())), 0)

    # Opt-in runs: what the last run left in on purpose (commented out in names.txt). Those
    # values are in the key and on names.txt lines, and are not findings.
    state = names.load_state(names_path) if profile.opt_in else None
    left_in = set(state.left_in) if state is not None else set()
    left_spans: dict[str, list[tuple[int, int]]] = defaultdict(list)

    def in_left(rel: str, a: int, b: int) -> bool:
        return any(a < s1 and s0 < b for s0, s1 in left_spans[rel])

    findings: list[Finding] = []
    by_key: dict[tuple, Finding] = {}

    def finding(kind: str, key: tuple, **kw) -> Finding:
        f = by_key.get((kind, *key))
        if f is None:
            f = Finding(id="", kind=kind, key=_hash(kind, *map(str, key)), seen_key=_seen_key(kind, key), **kw)
            by_key[(kind, *key)] = f
            findings.append(f)
        return f

    # 1. Known values: key spellings and names.txt aliases.
    vlines = _value_lines(names_path, registry)
    values = _all_values(registry, lines, vlines)
    keep_phs = _kept_lines(lines)
    for value, ph, cat in values.values():
        if ph not in left_in:
            continue
        # Left in on purpose: remember where, so its words and shape aren't findings either.
        rx = _value_regex(value, cat)
        word = patterns.longest_word(value, cat)
        for d in docs:
            if rx is None or word not in d.folded:
                continue
            for m in rx.finditer(d.masked):
                left_spans[d.rel].append(m.span())
    known_spans: dict[str, list[tuple[int, int]]] = defaultdict(list)
    look_for, skipped = _to_look_for(values, words, left_in, keep_phs, focused)
    for k in look_for:
        # Most values are in few files. A file that doesn't hold the value's longest word (in
        # any case) can't hold the value, and is skipped without running the pattern over it.
        for d in docs:
            if k.word not in d.folded:
                continue
            for m in k.regex.finditer(d.masked):
                if in_left(d.rel, *m.span()) or not k.accepts(m.group(0)):
                    continue      # part of a longer value that was left in, or only the word
                f = finding("known", (k.value.casefold(),), placeholder=k.placeholder,
                            names_line=names_line(k.placeholder, k.value), category=k.category, value=k.value)
                f.hits.append(d.hit(*m.span()))
                known_spans[d.rel].append(m.span())

    # 2. Name words: one word of a person's spelling, capitalized, on its own.
    person_words: dict[str, set[str]] = defaultdict(set)
    for value, ph, cat in values.values():
        if cat not in {"PERSON", "NAME"} or not ph or ph in keep_phs or ph in left_in or words.mostly_kept(value):
            continue
        toks = [names._strip_quotes(t) for t in re.findall(r"[^\W\d_][^\W\d_'’-]*", value)]
        if len(toks) < 2:
            continue
        for t in toks:
            if len(t) >= 3 and not words.skip_word(t) and t.casefold() not in values:
                person_words[t.casefold()].add(ph)
    for word, phs in person_words.items():
        rx = re.compile(rf"(?<![^\W_]){re.escape(word)}(?![^\W_])", re.I)
        ph = sorted(phs)[0]
        folded = patterns.fold(word)
        for d in docs:
            if folded not in d.folded:
                continue
            for m in rx.finditer(d.masked):
                if (not _capitalized(m.group(0)) or any(a <= m.start() < b for a, b in known_spans[d.rel])
                        or in_left(d.rel, *m.span())):
                    continue
                f = finding("word", (word,), placeholder=ph, names_line=line_of_ph.get(ph, 0),
                            category="NAME", value=m.group(0))
                f.hits.append(d.hit(*m.span()))

    # 3. Neighbours: a capitalized word right next to a person's placeholder.
    # Focused review grades them (_Grader). What it needs: who is listed by one name only,
    # and the name words a misspelling is matched against.
    grader, one_name_lines = None, []
    if focused:
        spellings = key_spellings(registry)
        on_line: dict[str, list[str]] = defaultdict(list)       # placeholder -> the names on its active lines
        for no, ph, active, aliases, role in lines:
            if ph and active and role.upper() != names.KEEP_ROLE:
                on_line[ph] += [a for a in aliases if names._classify(a).kind == "name"]
        one_name: set[str] = set()
        for ph in person_phs:
            listed_as = on_line.get(ph) or spellings.get(ph, [])
            if listed_as and all(len(names._name_tokens(v)) <= 1 for v in listed_as):
                one_name.add(ph)
        one_name_lines = sorted(no for no, ph, active, _a, _r in lines if active and ph in one_name and on_line.get(ph))
        own = {ph: [(t, ph) for t in _name_words([*on_line.get(ph, []), *spellings.get(ph, [])])] for ph in person_phs}
        everyone = [(t, f"line {e.line_no}") for e in nf.entries
                    for t in _name_words(a.text for a in e.aliases if a.kind == "name")]
        grader = _Grader(words, one_name, own, everyone)
    ocr_of: dict[str, list[tuple[int, int]]] = {}
    for d in docs:
        t = d.text
        for m in _PH.finditer(t):
            ph = m.group(1)
            if ph not in person_phs:
                continue
            ls = t.rfind("\n", 0, m.start()) + 1
            le = t.find("\n", m.end())
            le = len(t) if le < 0 else le
            before = re.search(rf"({_WORD})[ \t,\"(]{{0,3}}$", t[ls:m.start()])
            after = re.match(rf"[ \t,\"'’(]{{0,3}}({_WORD})", t[m.end():le])
            for grp, a in ((before, ls + before.start(1) if before else 0), (after, m.end() + after.start(1) if after else 0)):
                if not grp:
                    continue
                w = grp.group(1).strip("'’-")
                if not w or not w[0].isupper() or words.plain_skip(w) or _PH.fullmatch(f"[{w}]"):
                    continue
                b = a + len(grp.group(1))
                if in_left(d.rel, a, b):
                    continue
                if grader is not None:
                    # A contraction, a possessive or a hyphen compound of ordinary words is no
                    # finding, unless it is close to a listed name: that test always wins.
                    if words.compound(w) and not grader.close_to_a_name(ph, w):
                        continue
                    if any(a < k1 and k0 < b for k0, k1 in known_spans[d.rel]):
                        continue      # already reported here as a known value
                f = finding("neighbour", (ph, w.casefold()), placeholder=ph, names_line=line_of_ph.get(ph, 0),
                            category="NAME", value=w)
                if w.istitle() and not f.value.istitle():
                    f.value = w        # adopt adds the plainest form
                f.hits.append(d.hit(a, b))
                if d.rel not in ocr_of:
                    ocr_of[d.rel] = ocr_ranges(t)
                f.typed_hits += not any(o0 <= a < o1 for o0, o1 in ocr_of[d.rel])

    # 4. Shapes the run's detectors find again, plus SSNs and card numbers.
    skips: dict[str, list[tuple[int, int]]] = {}
    shape_spans: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for d in docs:
        skip = skips[d.rel] = words.keep_spans(d.masked)
        name_spans, number_spans = citations.citation_spans(d.masked)
        skip += name_spans + number_spans
        if profile.protect_case_numbers:
            skip += citations.case_number_spans(d.masked)
        # Where OCR read the text: from the unmasked text, since masking blanks the "[OCR]" marker.
        # Masking keeps every offset, so the ranges fit the masked text too.
        ocr = ocr_ranges(d.text)
        hits = [(a, b, cat) for det in patterns.ALL for a, b, cat, _n in det(d.masked)]
        hits += [(a, b, cat) for a, b, cat, _n in patterns.capitals_addresses(d.masked, ocr)]
        hits += [(a, b, cat) for a, b, cat, _n in patterns.glued_streets(d.masked, ocr)
                 if not any(a < h1 and h0 < b for h0, h1, _c in hits)]
        hits += [(m.start(), m.end(), "SSN") for m in _SSN.finditer(d.masked)]
        hits += [(m.start(), m.end(), "CARD") for m in _CARD.finditer(d.masked) if _luhn(m.group(0))]
        for a, b, cat in hits:
            if any(s0 <= a and b <= s1 for s0, s1 in skip) or in_left(d.rel, a, b):
                continue
            value = d.masked[a:b]
            if left_in and registry.by_ident.get(ident_for(cat, value)) in left_in:
                continue      # another spelling of a value left in on purpose
            f = finding("shape", (cat, re.sub(r"\s+", " ", value).casefold()), category=cat, value=value)
            f.hits.append(d.hit(a, b))
            shape_spans[d.rel].append((a, b))

    # 5. Local AI.
    ai_status = _ai_review(profile, private, names_path, docs, words, registry, values, left_in, left_spans,
                           skips, known_spans, shape_spans, finding)

    # 6. names.txt problems (described by line number only).
    roles = defaultdict(list)
    notes = defaultdict(list)
    for no, ph, active, _aliases, role in lines:
        if active and role and role.upper() != names.KEEP_ROLE:
            roles[role.upper()].append(no)
        if not active and role:
            finding("names", (no, "commented role"), names_line=no,
                    note=f"line {no}: a role is typed, but the line still starts with '#', so it is ignored"
                         + (" and the value is left in the output" if state is not None else ""))
    if names_path.is_file():
        for no, raw in enumerate(names_path.read_text(encoding="utf-8-sig").splitlines(), 1):
            m = _NOTE.search(raw)
            if m and raw.rstrip() not in names._BOILERPLATE:
                notes[m.group(1)].append(no)
    for _role, nos in roles.items():
        if len(nos) > 1:
            finding("names", (tuple(nos), "role"), names_line=nos[0],
                    note=f"lines {', '.join(map(str, nos))}: the same role on {len(nos)} lines, so they become "
                         f"different people (numbered). One person? Merge them: roles <matter> A+B=ROLE")
    for ph, nos in notes.items():
        if len(nos) > 1:
            finding("names", (tuple(nos), "note"), placeholder=ph, names_line=nos[0],
                    note=f"lines {', '.join(map(str, nos))} both came from [{ph}]: probably one person spelled two ways")

    for f in findings:
        f.grade, f.why = _grade(f, grader)
    # Cleared files (ledger.py): a place in a file the user cleared, which had this finding
    # when it was cleared, is one they have already seen.
    view = ledger.overview(private)
    for f in findings:
        for h in f.hits:
            h.seen = view.seen_in(h.file, f.seen_key)
    order = {"known": 0, "neighbour": 1, "word": 2, "shape": 3, "ai": 4, "names": 5}
    # "Needs your eye" first. In full review every finding is "eye", so the order is as before.
    # Findings with nothing new (every place seen when its file was cleared) go last, so the
    # ids of what is listed still run from F1.
    findings.sort(key=lambda f: (f.hidden, GRADES.index(f.grade), order[f.kind], -len(f.hits), f.placeholder,
                                 f.category))
    for n, f in enumerate(findings, 1):
        f.id = f"F{n}"
        f.reviewed = f.kind in GATED and f.key in marks and set(f.hit_hashes()) <= marks[f.key]
    report, data = private / CHECK_TXT, private / CHECK_JSON
    review = "focused" if focused else "full"
    file_states = view.counts()
    records = _write(report, data, matter, docs, findings, skipped, fingerprint(out_dir, private / COPIES),
                     unreadable, review, file_states, show_all)
    # The outputs open to read now: cleared, with nothing open in them.
    ledger.write_public(private, out_dir, records, view)
    n_copies = sum(1 for d in copy_docs if not d.rel.endswith(METADATA_SUFFIX))
    meta = sum(1 for f in findings if any(h.file.endswith(METADATA_SUFFIX) for h in f.hits))
    took = time.perf_counter() - started
    return CheckResult(matter, len(docs) - len(copy_docs) + n_copies, findings, skipped, report, data,
                       left_in=len(left_in), copies=n_copies, copies_unreadable=unreadable, metadata_findings=meta,
                       marked=marked, ai=ai_status, review=review, one_name_lines=one_name_lines,
                       timing={"check": round(max(0.0, took - read_back_seconds), 2),
                               "copies_read_back": round(read_back_seconds, 2)},
                       words=words, file_states=file_states, show_all=show_all)


# A placeholder anywhere in a model's item: "[ADDRESS-2] FAKERTON WA" is looked for as "FAKERTON WA".
_PH_SPLIT = re.compile(r"\[[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*\]")
_COMMENTED_VALUE = re.compile(r"^\s*#\s*VALUES?\s*:\s*(.*)$", re.I)


def _commented_values(names_path: Path) -> list[str]:
    """The forms on "# VALUE: ..." lines: values the user leaves in."""
    out = []
    if not names_path.is_file():
        return out
    for raw in names_path.read_text(encoding="utf-8-sig").splitlines():
        m = _COMMENTED_VALUE.match(raw)
        if not m:
            continue
        body = names._INLINE_COMMENT.sub("", " " + m.group(1)).strip()
        body = body.rsplit("=>", 1)[0] if "=>" in body else body
        out += [f.strip() for f in body.split("|") if f.strip()]
    return out


def _ai_review(profile, private, names_path, docs, words, registry, values, left_in, left_spans, skips,
               known_spans, shape_spans, finding):
    """Stage 5: ask the local model about each output file (not the copies read back: same
    text). Returns the review's Status, or None when it is off."""
    from redact_local import localai
    from redact_local.detect import ident_for

    s = localai.settings(profile)
    if s.mode == "off":
        return None
    reviewer = localai.Reviewer(s, private / "cache" / "ai")
    left_values = [v for v in _commented_values(names_path)]
    left_forms = {v.casefold() for v, ph, _c in values.values() if ph in left_in} | {v.casefold() for v in left_values}
    for d in docs:
        if d.rel.startswith(COPIES):
            continue
        spans = list(left_spans[d.rel])
        for v in left_values:
            rx = patterns.known_value_regex(v, "VALUE", min_chars=2)
            spans += [m.span() for m in (rx.finditer(d.masked) if rx else ())]
        taken = spans + skips.get(d.rel, []) + known_spans[d.rel] + shape_spans[d.rel]
        start = d.text.find("\n") + 1 if d.text.startswith("[redact-local ") else 0
        for c0, c1 in localai.chunks(d.text, start):
            items = reviewer.items(d.text[c0:c1])
            if items is None:
                return reviewer.status          # the model can't be asked: the reason is in the status
            for it in items:
                reviewer.status.items += 1
                cat = localai.CATEGORY.get(it["kind"], "OTHER")
                found = False
                for piece in _PH_SPLIT.split(it["text"]):
                    piece = piece.strip(" \t\r\n,;:/.-")
                    tokens = re.findall(r"[^\W_]+", piece)
                    alnum = "".join(tokens)
                    if len(alnum) < 4 or (alnum.isdigit() and len(alnum) < 5):
                        continue
                    if all(words.skip_word(t) for t in tokens if not t.isdigit()) and not any(t.isdigit() for t in tokens):
                        continue          # ordinary words, labels and keep-list terms only
                    if cat == "PERSON" and len(tokens) > 4:
                        continue          # five words or more: a business or a phrase, not a name
                    if cat not in {"PERSON", "ADDRESS", "EMAIL"} and not any(c.isdigit() for c in alnum):
                        continue          # an "account number" with no digit is a word
                    if words.kept(piece) or piece.casefold() in left_forms:
                        continue
                    if left_in and registry.by_ident.get(ident_for(cat, piece)) in left_in:
                        continue
                    rx = patterns.known_value_regex(piece, "VALUE", min_chars=4)
                    for m in (rx.finditer(d.masked, c0, c1) if rx else ()):
                        found = True
                        a, b = m.span()
                        if any(a < t1 and t0 < b for t0, t1 in taken):
                            continue
                        f = finding("ai", (cat, " ".join(re.findall(r"[^\W_]+", m.group(0).casefold()))),
                                    category=cat, value=m.group(0))
                        f.hits.append(d.hit(a, b))
                        taken.append((a, b))
                if not found:
                    reviewer.status.dropped += 1
    return reviewer.status


METADATA_SUFFIX = ledger.METADATA_SUFFIX     # " [metadata]"


def _copy_docs(copies_dir: Path, private: Path) -> tuple[list[_Doc], int, float]:
    """The redacted copies, read back as a run reads an original, and their metadata. Also the
    seconds the reading took. The run that made a copy has read it back already and cached
    that (``pipeline.read_copy_back``), so an unchanged copy is not OCR'd again here."""
    import time

    from redact_local.copies import FORMATS, metadata_text
    from redact_local.pipeline import read_copy_back
    from redact_local.textnorm import normalize_text

    docs, unreadable, seconds = [], 0, 0.0
    if not copies_dir.is_dir():
        return docs, unreadable, seconds
    for p in sorted(copies_dir.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in FORMATS:
            continue
        rel = str(Path(COPIES) / p.relative_to(copies_dir))
        t0 = time.perf_counter()
        try:
            docs.append(_Doc(None, rel, read_copy_back(p, private).text))
        except Exception:
            import logging

            logging.getLogger("redact_local.check").exception("a redacted copy could not be read back")
            unreadable += 1
            continue
        finally:
            seconds += time.perf_counter() - t0
        docs.append(_Doc(None, rel + METADATA_SUFFIX, normalize_text(metadata_text(p))))
    return docs, unreadable, seconds


def fingerprint(out_dir: Path, copies_dir: Path | None = None) -> str:
    """One hash over every file in the output folder and the copies folder (names and
    contents). ``publish`` compares it with the one ``check`` recorded, so it only publishes
    what was checked. The list of cleared outputs (``_cleared.json`` in the output folder) is
    left out: check and ``clear`` write it themselves, about the output the hash describes,
    and it is no document."""
    h = hashlib.sha256()
    for label, base in (("out", out_dir), ("copies", copies_dir)):
        if base is None or not base.is_dir():
            continue
        for p in sorted(base.rglob("*"), key=lambda q: str(q.relative_to(base)).casefold()):
            if label == "out" and p.parent == base and p.name == ledger.PUBLIC:
                continue
            if p.is_file():
                h.update(f"{label}/{p.relative_to(base)}".replace("\\", "/").casefold().encode("utf-8") + b"\0")
                h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def _luhn(number: str) -> bool:
    digits = [int(c) for c in number if c.isdigit()]
    total = 0
    for i, dgt in enumerate(reversed(digits)):
        if i % 2:
            dgt = dgt * 2 - 9 if dgt > 4 else dgt * 2
        total += dgt
    return len(digits) >= 13 and total % 10 == 0


_KIND_TEXT = {
    "known": "known value still in the output",
    "neighbour": "capitalized word next to a person's placeholder",
    "word": "word of a person's name on its own",
    "shape": "identifier shape",
    "ai": "possible personal data (local AI)",
    "names": "names.txt problem",
}


def _finding_lines(f: Finding, graded: bool = False, everything: bool = False) -> list[str]:
    """A finding in full: its head line, then the value and each place it was found.
    ``graded``: also the rule that put it under "needs your eye". Places in cleared files that
    had the finding when they were cleared are counted, and listed only with ``everything``."""
    lines = []
    hits = f.places(everything)
    seen = 0 if everything else f.seen_places
    head = f"{f.id}  {_KIND_TEXT[f.kind]}"
    if f.placeholder:
        head += f"  [{f.placeholder}]"
    if f.names_line:
        head += f"  (on names.txt line {f.names_line})"
    if f.category and f.kind in {"shape", "ai"}:
        head += f"  {f.category}"
    if f.reviewed:
        head += "  (marked reviewed)"
    lines.append(head)
    if f.note:
        lines.append(f"    {f.note}")
    if graded and f.why:
        lines.append(f"    why it is here: {f.why}")
    if f.value:
        lines.append(f"    value: {f.value!r}  ({len(hits)} place(s) in {len({h.file for h in hits})} file(s))")
    for h in hits[:8]:
        lines.append(f"    found in {h.file}, line {h.line} of that file: ...{h.context}..."
                     + ("  (seen when that file was cleared)" if h.seen else ""))
    if len(hits) > 8:
        lines.append(f"    ... and {len(hits) - 8} more")
    if seen:
        lines.append(f"    plus {seen} place(s) in cleared files, seen when they were cleared ('check --all' lists them)")
    lines.append("")
    return lines


def _low_line(f: Finding, everything: bool = False) -> str:
    """A "probably nothing" finding on one line: the word, whose placeholder it is beside,
    the rule, and the first place."""
    hits = f.places(everything)
    where = f"; first in {hits[0].file}, line {hits[0].line} of that file" if hits else ""
    return (f"{f.id}  {f.value!r} beside [{f.placeholder}]: {f.why}. {len(hits)} place(s) in "
            f"{len({h.file for h in hits})} file(s){where}" + ("  (marked reviewed)" if f.reviewed else ""))


def _write(report: Path, data: Path, matter: Path, docs, findings: list[Finding], skipped: int,
           output_fingerprint: str = "", copies_unreadable: int = 0, review: str = "full",
           file_states: dict | None = None, show_all: bool = False) -> list[dict]:
    """Write check.txt and check.json. Returns check.json's finding records."""
    hidden = [f for f in findings if f.hidden]
    shown = [f for f in findings if not f.hidden]
    lines = [
        f"redact-local {build()} check, {datetime.now():%Y-%m-%d %H:%M}",
        f"Matter: {matter}",
        "THIS FILE CONTAINS THE ORIGINAL VALUES. It stays on this machine. Don't let Claude open it.",
        f"Output files checked: {len(docs)}. Values skipped as ordinary words, keep-list terms or labels: {skipped}.",
        "",
        "How to act on a finding:",
        "  - A real person, or part of one: add it to names.txt (or: redact-local adopt <matter> <id>).",
        "  - Harmless (a word, a product, a business): '=> KEEP' on its names.txt line, or keep.txt.",
        "  - Fine as it is, this once (you have read it): redact-local check <matter> --ok <id>.",
        "  - A word next to a placeholder may belong to someone else beside that person ('[PERSON-3], Jane'",
        "    where Jane is another person). adopt adds it to the placeholder's names.txt line, so use adopt",
        "    only if it is part of that person's name; otherwise add it to the right person's line yourself.",
        "",
        "Each finding gives the names.txt line of the person it is tied to, if any, then each place it",
        "was found: the output file and the line number in that file (not a names.txt line).",
        "",
    ]
    if file_states:
        lines += [ledger.files_line(file_states), *ledger.notes(file_states)]
        if file_states["cleared"] or hidden:
            lines += [
                f"Findings you saw when you cleared their files: {len(hidden)}. "
                + ("They are at the end, marked; nothing waits on them." if show_all else
                   "Not listed, and nothing waits on them ('check --all' lists them)."),
                "In a cleared file only a finding it didn't have when you cleared it is listed.",
            ]
        lines.append("")
    if review == "focused":
        eye = [f for f in shown if f.grade == "eye"]
        low = [f for f in shown if f.grade != "eye"]
        lines += [
            "Review: focused (the profile's 'review' setting). Each finding is graded. Read NEEDS YOUR EYE.",
            "PROBABLY NOTHING, at the end, has one line a finding with the rule that put it there: publish",
            "does not wait on those and the run does not write them into names.txt. If one of them is a",
            "real name, add it to names.txt (or adopt it). 'check --full-review' lists every finding in full.",
            "",
            f"NEEDS YOUR EYE ({len(eye)})",
            "",
        ]
        for f in eye:
            lines += _finding_lines(f, graded=True, everything=show_all)
        lines += [f"PROBABLY NOTHING ({len(low)})", ""]
        lines += [_low_line(f, show_all) for f in low]
    else:
        for f in shown:
            lines += _finding_lines(f, everything=show_all)
    if show_all and hidden:
        lines += ["", f"SEEN WHEN THEIR FILES WERE CLEARED ({len(hidden)})", ""]
        for f in hidden:
            lines += _finding_lines(f, graded=review == "focused", everything=True)
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    records = []
    for f in findings:
        files: dict[str, int] = {}
        for h in f.hits:
            files[h.file] = files.get(h.file, 0) + 1
        records.append({
            "id": f.id, "kind": f.kind, "placeholder": f.placeholder, "names_line": f.names_line,
            "category": f.category, "value": f.value, "places": len(f.hits), "reviewed": f.reviewed,
            "grade": f.grade, "why": f.why,
            # open: publish and exit code 5 wait on it. seen_places: its places in cleared files
            # that had it when they were cleared (when that is all of them, it is not listed).
            "open": f.kind in GATED and not f.reviewed and f.grade == "eye" and not f.hidden,
            "seen_places": f.seen_places,
            # For 'clear' and 'status': the key a cleared file's "seen" set holds for it, and how
            # many places it has in each file.
            "seen_key": f.seen_key, "files": files,
            "mark_key": f.key, "mark_hits": f.hit_hashes()})
    data.write_text(json.dumps({
        "build": build(), "matter": str(matter), "at": datetime.now().isoformat(timespec="seconds"),
        "fingerprint": output_fingerprint, "copies_unreadable": copies_unreadable,
        # "focused": publish waits only on open findings graded "eye". "full": on every open one.
        "review": review,
        "findings": records,
    }, indent=1), encoding="utf-8")
    return records


def load_findings(private: Path) -> dict[str, dict]:
    path = private / CHECK_JSON
    if not path.is_file():
        raise SafeError("No check results for this matter yet. Run 'redact-local check' first.")
    try:
        return {f["id"]: f for f in json.loads(path.read_text(encoding="utf-8"))["findings"]}
    except (ValueError, KeyError, TypeError):
        raise SafeError("The check results file could not be read. Run 'redact-local check' again.") from None
