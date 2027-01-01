"""names.txt: the people you want removed, written by you.

Format, one person per line:

    Jane Example | Janie | @jexample | jane@example.com => CLIENT
    Pat Staffer => STAFF
    Sam Otherperson

- Aliases are separated by ``|``. The first one is the name ``restore`` puts back.
- ``=> ROLE`` is optional. With a role, the person becomes ``[ROLE]``; their
  emails, handles and phone numbers become ``[ROLE-EMAIL]``, ``[ROLE-HANDLE]``
  and ``[ROLE-PHONE]``. If two lines share a role they are numbered:
  ``[STAFF-1]``, ``[STAFF-2]``.
- Without a role, the person gets the next ``[PERSON-n]``.
- Matching ignores case. Name variants (``Example, Jane``, ``J. Example``,
  ``Jane`` on its own...) are generated as the profile's ``name_variants`` says.
- A line starting with ``#`` is a comment, and so is anything after `` #`` on a line.
- ``=> KEEP`` means "not a person" (``Dexron VI => KEEP``): the value joins the
  matter's keep list for the run instead of being redacted.

The first run also lists the people the scan found, commented out
(``# Jane Example =>    # [PERSON-1], 3 mentions in 2 files``), so the user
uncomments the real ones instead of typing the list from scratch.

Opt-in profiles (``client``) go further: every run lists every value it found, people and
identifiers (``# (206) 555-0142 =>    # [PHONE-1], ...``), and a value is redacted only
when its line is uncommented. A commented-out line means "leave it in", once the user has
saved the file since the line was added (``names.state.json`` tracks that). An identifier
line is matched by the placeholder in its note, not by its text.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from redact_local.config import normalize_term
from redact_local.errors import SafeError, UsageError
from redact_local.textnorm import normalize_entry

TEMPLATE = """\
# names.txt: people to remove from this matter's documents.
# This file stays on your machine. Claude must never open it.
#
# One person per line. Separate aliases with |. Add a role after => if you like.
#
#   Jane Example | Janie | @jexample | jane@example.com => CLIENT
#   Pat Staffer => STAFF
#   Sam Otherperson
#
# With a role, the person shows up as [CLIENT] and their email as [CLIENT-EMAIL].
# Without one, they get the next [PERSON-n].
# Matching ignores case. "Example, Jane", "J. Example", "Jane" and "Example"
# are matched automatically (see name_variants in config/profiles.toml).
"""

# "Jane Example => CLIENT   # a note": the note is a comment. Needs whitespace before
# the #, so a # inside a value isn't cut.
_INLINE_COMMENT = re.compile(r"\s#.*$")

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
_HANDLE = re.compile(r"^[@＠][A-Za-z0-9][\w.-]*$")
_PHONE = re.compile(r"^[+()\d\s.-]{7,}$")
_PROFILE_URL = re.compile(r"^(?:https?://)?(?:www\.)?[\w.-]+\.\w+/(?:in/|user/|u/|@)?([A-Za-z0-9][\w.-]*)/?$")
_PARTICLES = {"van", "von", "der", "den", "de", "del", "della", "da", "di", "du", "la", "le", "st", "st.", "bin", "ibn", "al", "el"}
_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "esq", "md", "phd", "dds", "cpa"}
_SUFFIX_TAIL = re.compile(r"(?:,?\s+(?:jr|sr|ii|iii|iv|esq|md|ph\.?d|dds|cpa)\.?)+\s*$", re.I)


def _role_label(raw: str, line_no: int) -> str | None:
    from redact_local.placeholders import PREFIX

    label = re.sub(r"[^A-Z0-9]+", "-", raw.strip().strip("[]").upper()).strip("-")
    if not label:
        return None
    # The message names the line, never the role text: a mistyped role could be a name.
    if not label[0].isalpha():
        raise SafeError(f"names.txt line {line_no}: a role must start with a letter.")
    reserved = "|".join(re.escape(p) for p in set(PREFIX.values()))
    if re.fullmatch(rf"(?:{reserved})(?:-\d+)?", label) or re.search(r"-(?:EMAIL|HANDLE|PHONE)(?:-\d+)?$", label):
        raise SafeError(
            f"names.txt line {line_no}: that role clashes with a built-in placeholder "
            "(PERSON, EMAIL, PHONE, HANDLE, ADDRESS...). Pick another role name."
        )
    return label


@dataclass
class Alias:
    text: str
    kind: str  # name | email | handle | phone


@dataclass
class NameEntry:
    line_no: int
    aliases: list[Alias]
    role: str | None = None
    placeholder_base: str | None = None  # "[CLIENT]" stem without brackets, after numbering
    known_as: str | None = None  # without a role: the "PERSON-n" key.csv already has for this person

    @property
    def canonical(self) -> str:
        names = [a.text for a in self.aliases if a.kind == "name"]
        return names[0] if names else self.aliases[0].text

    @property
    def spellings(self) -> list[str]:
        return [a.text for a in self.aliases if a.kind == "name"]


@dataclass
class ValueEntry:
    """A "VALUE: ..." line: text redacted exactly as typed, never split into words. For what
    is not a person and has no detector: an employer, an account number, "Credit score 712"."""
    line_no: int
    forms: list[str]
    role: str | None = None
    placeholder_base: str | None = None

    @property
    def canonical(self) -> str:
        return self.forms[0]

    @property
    def spellings(self) -> list[str]:
        return self.forms


KEEP_ROLE = "KEEP"


@dataclass
class NamesFile:
    entries: list[NameEntry] = field(default_factory=list)
    bad_lines: int = 0
    exists: bool = False
    # "Dexron VI => KEEP": not a person. Added to this run's keep list, so it stays in the output.
    keep: list[str] = field(default_factory=list)
    # Placeholders in the "# [PHONE-2]" note of active lines, and of commented-out
    # suggestion lines. Opt-in profiles decide by these (pipeline._apply_opt_in).
    selected: set[str] = field(default_factory=set)
    listed_commented: set[str] = field(default_factory=set)
    # Active identifier lines ("1234 Fakewood Ave NE | 1234 FAKEWOOD AVE =>  # [ADDRESS-2]"):
    # placeholder -> the forms on the line. No name matcher is built from them (it would split
    # an address into words); the run redacts every copy of each, whatever its case
    # (pipeline._redact_known_identifiers).
    identifier_forms: dict[str, list[str]] = field(default_factory=dict)
    # "PAGES 6-7: Loan docs": pages blanked whole in files whose name contains the text
    # (casefolded, forward slashes). None for every page.
    withhold_pages: list[tuple[str, set[int] | None]] = field(default_factory=list)
    # "VALUE: Example Widgets Inc => EMPLOYER": redacted whole (detect.Engine).
    values: list[ValueEntry] = field(default_factory=list)
    # Placeholders key.csv has under a name that is now another spelling on one line, or that
    # the line's first name fills out: placeholder -> (the line's first name, its line number).
    renamed: dict[str, tuple[str, int]] = field(default_factory=dict)
    # Of a person on one of these lines: an earlier placeholder -> the one the line makes now.
    retired: dict[str, str] = field(default_factory=dict)
    # Role lines given a new number although the role has placeholders no line answers to any
    # more: (line number, new placeholder, those placeholders).
    relabeled: list[tuple[int, str, list[str]]] = field(default_factory=list)


# "PAGES 6-7, 9: Loan docs" or "PAGES ALL: scan of licence"
_PAGES_LINE = re.compile(r"(?i)^PAGES?\s+(ALL|\d[\d\s,\-]*?)\s*:\s*(\S.*?)\s*$")
_FROM_AI = re.compile(r"\s#.*\bfound by local AI\b")
# "VALUE: Example Widgets Inc | EXAMPLE WIDGETS => EMPLOYER"
_VALUE_LINE = re.compile(r"(?i)^VALUES?\s*:\s*(.*?)\s*$")


def _page_set(spec: str) -> set[int] | None:
    if spec.strip().upper() == "ALL":
        return None
    out: set[int] = set()
    for part in re.split(r"[,\s]+", spec.strip()):
        if not part:
            continue
        if "-" in part:
            a, _, b = part.partition("-")
            if a.isdigit() and b.isdigit() and int(a) <= int(b) <= int(a) + 2000:
                out.update(range(int(a), int(b) + 1))
        elif part.isdigit():
            out.add(int(part))
    return out


# The "# [PERSON-3], 2 mentions in 1 file" note a suggestion line ends with.
_NOTE = re.compile(r"\s#\s*\[([A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*)\]")


def note_placeholder(line: str) -> str | None:
    """The placeholder in a names.txt line's trailing note, or None."""
    m = _NOTE.search(line)
    return m.group(1) if m else None


def is_identifier(placeholder: str) -> bool:
    """True for a placeholder of a pattern-matched value (PHONE-2, VIN-1), not a person."""
    from redact_local.placeholders import PREFIX

    return re.sub(r"-\d+$", "", placeholder) in set(PREFIX.values()) - {"PERSON"}


# Quote marks a name picks up when it is copied from an email header, a signature or OCR
# text: "Example, Jane" in quotes, or "Jane' Example". Left in, the name only matched where
# the same mark followed it, so "Example, Jane" in a header stayed. An apostrophe inside a
# word is part of the name and stays (O'Brien, D'Angelo).
_QUOTES = "'\"`´‘’‚‛“”„‟"


def _strip_quotes(text: str) -> str:
    """Quote marks around the alias and at either end of each word removed."""
    words = (w.strip(_QUOTES) for w in text.strip().strip(_QUOTES).split())
    return " ".join(w for w in words if w)


def _classify(alias: str) -> Alias:
    a = alias.strip().strip(_QUOTES).strip()
    if _EMAIL.match(a):
        return Alias(a, "email")
    if _HANDLE.match(a):
        return Alias(a, "handle")
    m = _PROFILE_URL.match(a)
    if m and "/" in a:
        return Alias("@" + m.group(1), "handle")
    if _PHONE.match(a) and sum(c.isdigit() for c in a) >= 7:
        return Alias(a, "phone")
    return Alias(_strip_quotes(a), "name")


def parse(path: Path, existing: dict[str, str] | None = None, retired: dict[str, str] | None = None) -> NamesFile:
    """Read names.txt. ``existing`` maps placeholders already in key.csv to their values, and
    ``retired`` those a person's line no longer makes to the one it makes instead."""
    nf = NamesFile(exists=path.is_file())
    if not nf.exists:
        return nf
    for no, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = normalize_entry(raw).strip()
        if not line:
            continue
        noted = note_placeholder(line)
        # A name line the local AI review wrote before its finds became VALUE lines: matched whole too.
        from_ai = _FROM_AI.search(line) is not None
        if line.startswith("#"):
            if noted and "=>" in line and raw.rstrip() not in _BOILERPLATE:
                nf.listed_commented.add(noted)
            continue
        if noted:
            nf.selected.add(noted)
        line = _INLINE_COMMENT.sub("", line).strip()
        if not line:
            continue
        pm = _PAGES_LINE.match(line)
        if pm:
            frag = pm.group(2).replace("\\", "/").casefold()
            pages = _page_set(pm.group(1))
            if frag and (pages is None or pages):
                nf.withhold_pages.append((frag, pages))
            else:
                nf.bad_lines += 1
            continue
        if re.match(r"(?i)^PAGES?\s+\S[^=|]*:", line):
            nf.bad_lines += 1           # meant as a PAGES line, but the pages can't be read
            continue
        vm = _VALUE_LINE.match(line)
        if vm:
            body, role = vm.group(1), None
            if "=>" in body:
                body, role_raw = body.rsplit("=>", 1)
                role = _role_label(role_raw, no)
            forms = [f.strip() for f in body.split("|") if f.strip()]
            if not forms:
                nf.bad_lines += 1
            elif role == KEEP_ROLE:
                nf.keep.extend(forms)
            else:
                nf.values.append(ValueEntry(no, forms, role))
            continue
        role = None
        if "=>" in line:
            line, role_raw = line.rsplit("=>", 1)
            role = _role_label(role_raw, no)
        aliases = [_classify(a) for a in line.split("|") if a.strip()]
        if not aliases:
            nf.bad_lines += 1
            continue
        if role == KEEP_ROLE:
            nf.keep.extend(a.text.strip() for a in aliases)
            nf.selected.discard(noted)
            continue
        if from_ai and not (noted and is_identifier(noted)):
            nf.values.append(ValueEntry(no, [a.text.strip() for a in aliases], role))
            continue
        if noted and is_identifier(noted):
            # "509-555-0100 =>   # [PHONE-2]": the note says to redact it. A name matcher would
            # split an address into words, so the run looks for each form whole instead.
            nf.identifier_forms.setdefault(noted, []).extend(a.text.strip() for a in aliases)
            continue
        nf.entries.append(NameEntry(no, aliases, role))
    assign_placeholders(nf, existing or {}, retired or {})
    return nf


def assign_placeholders(nf: NamesFile, existing: dict[str, str], retired: dict[str, str]) -> None:
    """Give each role entry its placeholder, keeping the ones key.csv already has.

    A role used once is ``[ROLE]``; a shared role is numbered. Numbers stick to
    the person (matched by their first alias), so adding someone to names.txt
    never renumbers the people already there, and old drafts still restore.

    A person whose first alias was corrected keeps their number too, when the old name is
    still on the line or the new one fills it out, and no other line of the role could claim
    it (see ``_answers_to``). Otherwise the line counts as someone new, and ``nf.relabeled``
    says so: two different people must never end up under one placeholder.
    """
    by_role: dict[str, list[NameEntry | ValueEntry]] = defaultdict(list)
    for e in [*nf.entries, *nf.values]:
        if e.role:
            by_role[e.role].append(e)
    for role, entries in by_role.items():
        pattern = re.compile(rf"{re.escape(role)}(?:-\d+)?")
        taken = {ph: v for ph, v in existing.items() if pattern.fullmatch(ph)}
        claimed: set[str] = set()
        fresh: list[NameEntry | ValueEntry] = []
        for e in entries:
            key = normalize_term(e.canonical)
            match = next((ph for ph in _in_order(taken, retired)
                          if ph not in claimed and normalize_term(taken[ph]) == key), None)
            if match:
                e.placeholder_base = match
                claimed.add(match)
            else:
                fresh.append(e)
        for ph in _in_order(set(taken) - claimed - set(retired)):
            same = [e for e in entries if _answers_to(e, taken[ph], filled_out=True)]
            if len(same) == 1 and same[0] in fresh:
                same[0].placeholder_base = ph
                claimed.add(ph)
                fresh.remove(same[0])
        unanswered = _in_order(set(taken) - claimed - set(retired))
        used = set(taken) | claimed
        if len(entries) == 1 and fresh and role not in used:
            fresh[0].placeholder_base = role
            continue
        n = 2 if role in used else 1
        for e in fresh:
            while f"{role}-{n}" in used:
                n += 1
            e.placeholder_base = f"{role}-{n}"
            used.add(e.placeholder_base)
            if unanswered:
                nf.relabeled.append((e.line_no, e.placeholder_base, unanswered))
    _know_people(nf, existing, retired)
    _find_renamed(nf, existing, retired)


_PERSON_LABEL = re.compile(r"PERSON-\d+")


def _in_order(labels, retired=()) -> list[str]:
    """[ROLE] before [ROLE-2] before [ROLE-10], and those in ``retired`` after the rest."""
    def number(ph: str) -> tuple[bool, int, str]:
        m = re.search(r"-(\d+)$", ph)
        return (ph in retired, int(m.group(1)) if m else 0, ph)

    return sorted(labels, key=number)


def _name_words(name: str) -> list[str]:
    return re.findall(r"[^\W_]+", name.casefold())


def _answers_to(entry: NameEntry | ValueEntry, old: str, filled_out: bool = False) -> bool:
    """Whether the line lists ``old`` as one of its spellings or, with ``filled_out``, starts
    with a name that has every word of it ("Example", now "Jane Example"). A corrected
    spelling with the old one gone from the line answers to neither: from here it can't be
    told from another person's name."""
    if normalize_term(old) in {normalize_term(s) for s in entry.spellings}:
        return True
    words = _name_words(old)
    return filled_out and bool(words) and set(words) <= set(_name_words(entry.canonical))


def _know_people(nf: NamesFile, existing: dict[str, str], retired: dict[str, str]) -> None:
    """The [PERSON-n] of each line without a role, when key.csv has one under its first name
    or (that one being no other line's) under another spelling on it. Every name a run finds
    gets such a placeholder, not just the listed ones, so a name that only fills the old one
    out is not enough here: "Jane" in a file may be someone else."""
    people = [e for e in nf.entries if not e.role]
    taken = {ph: v for ph, v in existing.items() if _PERSON_LABEL.fullmatch(ph)}
    first = {}
    for ph in _in_order(taken, retired):
        first.setdefault(normalize_term(taken[ph]), ph)
    for e in people:
        e.known_as = first.get(normalize_term(e.canonical))
    claimed = {e.known_as for e in people}
    for ph in _in_order(set(taken) - claimed - set(retired)):
        same = [e for e in nf.entries if _answers_to(e, taken[ph])]
        if len(same) == 1 and not same[0].role and not same[0].known_as:
            same[0].known_as = ph


def _find_renamed(nf: NamesFile, existing: dict[str, str], retired: dict[str, str]) -> None:
    """Fill ``nf.renamed`` and ``nf.retired``. Besides the placeholder a line has now, an
    earlier one of the same person counts ([PERSON-4] before the line had a role, [BUYER]
    where the corrected name became [BUYER-2]): a draft that uses it should restore the
    corrected name as well."""
    entries = [*nf.entries, *nf.values]
    now = {e.placeholder_base or getattr(e, "known_as", None): e for e in entries}
    for ph in _in_order(existing):
        old, e = existing[ph], now.get(ph) or now.get(retired.get(ph, ""))
        if e is None:
            # One word is too little to go by: it may be anyone's, and a draft may use it for
            # half of a name.
            role = re.sub(r"-\d+$", "", ph)
            if len(_name_words(old)) < 2:
                continue
            same = [x for x in entries if _answers_to(x, old)
                    and (x.role == role or (_PERSON_LABEL.fullmatch(ph) and isinstance(x, NameEntry)))]
            if len(same) != 1:
                continue
            e = same[0]
        label = e.placeholder_base or getattr(e, "known_as", None)
        if label and label != ph:
            nf.retired[ph] = label
        if e.canonical != old:
            nf.renamed[ph] = (e.canonical, e.line_no)


def write_template(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(TEMPLATE, encoding="utf-8")


# A matter folder named by date and matter, "26.03.14ExampleLease": the first word is
# usually the client's surname.
_FOLDER_DATE = re.compile(r"^\s*\d{2,4}[.\-_]\d{1,2}[.\-_]\d{1,2}[\s._-]*")
_FOLDER_WORD = re.compile(r"([A-Z][a-z'’]+)([A-Z][a-z'’]+)?")
SEED_NOTE = "# from the matter folder name: delete this line if it is not the client's surname"


def folder_surname(folder_name: str) -> str:
    """The first word after the date in a matter folder's name ("" if it has no such shape).
    "McExampleLease" gives "McExample"."""
    m = _FOLDER_DATE.match(folder_name)
    w = _FOLDER_WORD.match(folder_name, m.end()) if m else None
    if not w:
        return ""
    word = w.group(1)
    if word.lower() in _NAME_PREFIXES and w.group(2):
        word += w.group(2)
    return word if len(word) >= 3 else ""


def seed_client(path: Path, surname: str) -> None:
    """Add an active CLIENT line for ``surname`` to a names.txt the run has just created."""
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"\n{(surname + ' => CLIENT').ljust(_SUGGEST_COLUMN)}  {SEED_NOTE}\n")


def is_untouched_template(path: Path) -> bool:
    """True if names.txt is still exactly the template (nobody has edited it)."""
    try:
        return path.read_text(encoding="utf-8-sig") == TEMPLATE
    except (OSError, UnicodeDecodeError):
        return False


# ── Suggestions: people the scan found, written in commented out ───────────

SUGGEST_HEADER = "# ── Suggested by redact-local "
_SUGGEST_COLUMN = 40
_SUGGEST_HELP = [
    "# lines is used yet: each one starts with \"# \".",
    "#",
    "#  - A real person: delete the \"# \" at the start of the line. To give them a",
    "#    role, type it after the =>, e.g.   Jane Example => CLIENT",
    "#  - The same person spelled several ways: put every spelling on ONE line,",
    "#    separated by |, e.g.   Jane Example | J. Q. Exampel => CLIENT",
    "#    (Separate lines become separate placeholders. redact-local roles can merge",
    "#    them: PERSON-1+PERSON-3=CLIENT.)",
    "#  - Not a person (a part name, a line of work notes, a business, a place):",
    "#    delete the \"# \" and type KEEP after the =>, e.g.   Dexron VI => KEEP",
    "#    The next run leaves it in the output and stops suggesting it.",
    "#    Or leave it commented out: it stays redacted.",
    "#",
    "# The [PERSON-n] note is the placeholder it had in review.html when suggested.",
    "#",
]
# Instruction lines from earlier versions, still in names.txt files they wrote.
_LEGACY_HELP = [
    "#    Without a role they keep the [PERSON-n] shown.",
    "#  - The same person on two lines: keep one, and put the other spelling after",
    "#    a |, e.g.   Jane Example | J. Q. Example => CLIENT",
    "# The [PERSON-n] note is the placeholder it has in review.html today.",
    "#  - Not a person (a business, a place, an OCR misread): leave it commented",
    "#    out or delete it. To stop it being redacted, add it to _redact\\keep.txt.",
]
# Opt-in profiles: the header says "(opt-in)", and the help states the opt-in rule.
OPT_IN_MARK = "(opt-in) "
_OPT_IN_HELP = [
    "# each line starts with \"# \".",
    "#",
    "#  - To REDACT a value: delete the \"# \" at the start of its line. For a person you",
    "#    can type a role after the =>, e.g.   Jane Example => CLIENT",
    "#  - Every line you leave commented out is LEFT IN the output, once you have",
    "#    changed and saved this file. Until then everything listed here stays redacted.",
    "#  - Values a later run adds are redacted until you save this file again.",
    "#  - Don't delete lines you don't need: a deleted value is listed again as new.",
    "#  - The same person spelled several ways: put every spelling on ONE line,",
    "#    separated by |, e.g.   Jane Example | J. Q. Exampel => CLIENT",
    "#  - Leave the [XXX-n] note at the end of a line alone: the line is matched by it.",
    "#",
]
# Headings of the opt-in list, most sensitive first. Categories not named go under "Other".
_GROUPS = [
    ("# Government and account numbers:", ("SSN", "DRIVER-LICENSE", "CARD", "IBAN", "DOB")),
    ("# People:", ("PERSON",)),
    ("# Emails and handles:", ("EMAIL", "HANDLE")),
    ("# Phone numbers:", ("PHONE",)),
    ("# Addresses:", ("ADDRESS",)),
    ("# Vehicles (VINs and plates):", ("VIN", "PLATE")),
    ("# Other (ticket and order numbers, IP addresses, ...):", ()),
]
# Our own instruction lines, whose example names must not count as "already listed".
_BOILERPLATE = {line.rstrip() for line in [*TEMPLATE.splitlines(), *_SUGGEST_HELP, *_LEGACY_HELP, *_OPT_IN_HELP,
                                           *(g for g, _c in _GROUPS)]}


@dataclass
class Suggestion:
    name: str          # the fullest form the scan saw, e.g. "Jane Example"
    placeholder: str   # what it is in review.html today, without brackets
    mentions: int
    files: int
    category: str = "PERSON"
    note: str = ""     # replaces "N mentions in M files" in the line's note (check's findings say where)


# ── Whose save was last: names.state.json (opt-in profiles) ────────────────
#
# A commented-out line is left in the output only once the user has seen it. The state
# file records names.txt as the tool last wrote it (a hash) and the placeholders it has
# added since the user last saved ("pending"). A names.txt that differs from the hash was
# saved by the user, so nothing is pending any more. Placeholders only: no values.

STATE_NAME = "names.state.json"


@dataclass
class NamesState:
    sha256: str = ""
    pending: set[str] = field(default_factory=set)
    unreadable: bool = False   # the file is damaged: treat every commented line as pending
    # What the last run left in the output, so ``check`` judges the output by the run that
    # wrote it and not by a names.txt edited since.
    left_in: set[str] = field(default_factory=set)


def state_path(names_path: Path) -> Path:
    return names_path.with_name(STATE_NAME)


def file_hash(path: Path) -> str:
    import hashlib

    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def load_state(names_path: Path) -> NamesState | None:
    """The state beside names.txt, or None if there is none (a matter from before opt-in)."""
    import json

    p = state_path(names_path)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return NamesState(str(data["sha256"]), {str(x) for x in data.get("pending", [])},
                          left_in={str(x) for x in data.get("left_in", [])})
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return NamesState(unreadable=True)


def save_state(names_path: Path, pending: set[str], left_in: set[str] = frozenset(), sha256: str | None = None) -> None:
    """``sha256``: the hash to record instead of the file's own (to leave a save by the
    user, made while a run worked, visible to the next run)."""
    import json

    data = {"version": 2, "sha256": file_hash(names_path) if sha256 is None else sha256,
            "pending": sorted(pending), "left_in": sorted(left_in)}
    state_path(names_path).write_text(json.dumps(data, indent=1), encoding="utf-8")


def user_saved(names_path: Path, state: NamesState) -> bool:
    """True if names.txt changed since the tool last wrote it: the user has saved it."""
    return not state.unreadable and file_hash(names_path) != state.sha256


def write_keeping_state(names_path: Path, text: str) -> None:
    """Write names.txt for the tool (``roles``, ``adopt``) without it counting as the user's
    save: if the file was as the tool left it, it still is afterwards."""
    state = load_state(names_path)
    ours = state is not None and not state.unreadable and not user_saved(names_path, state)
    names_path.write_text(text, encoding="utf-8")
    if ours:
        save_state(names_path, state.pending, state.left_in)


def _person_key(text: str) -> str:
    """Compare names ignoring case, punctuation and "Last, First" order."""
    tokens = _name_tokens(text)
    return " ".join(re.findall(r"[^\W_]+", " ".join(tokens).casefold()))


def known_aliases(path: Path) -> set[str]:
    """Every name on every line of names.txt, active or commented out, as a comparison key."""
    if not path.is_file():
        return set()
    out: set[str] = set()
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if line.rstrip() in _BOILERPLATE:
            continue
        line = _INLINE_COMMENT.sub("", normalize_entry(line).strip().lstrip("#").strip())
        if "=>" in line:
            line = line.rsplit("=>", 1)[0]
        out.update(k for k in (_person_key(a) for a in line.split("|")) if k)
    return out


# Words that label a field in a form or an email header. A detection made only of these
# ("Email", "Full Name") is the label the model took for a person.
_FIELD_LABELS = {
    "email", "e-mail", "mail", "phone", "tel", "telephone", "mobile", "cell", "fax", "name", "full",
    "first", "last", "middle", "surname", "address", "street", "city", "state", "zip", "country",
    "subject", "from", "to", "cc", "bcc", "sent", "date", "reply", "forward", "attachment",
    "attachments", "message", "details", "password", "username", "user", "login", "account",
    "company", "title", "customer", "signature",
}
# Where an inner capital starts a real name: McDonald, MacArthur, FitzGerald, and the
# particles (DeShawn, LaToya, DiCaprio, VanHorn).
_NAME_PREFIXES = _PARTICLES | {"mc", "mac", "fitz", "o"}
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")


def _is_ordinary(word: str, ordinary: set[str]) -> bool:
    w = word.lower()
    return w in ordinary or any(w.endswith(s) and w[: -len(s)] in ordinary for s in ("s", "es", "ed", "d", "ing", "er"))


def _looks_like_code(token: str, ordinary: set[str]) -> bool:
    """An identifier made of ordinary words run together: IsChecked, UseLayoutRounding.

    Real names with an inner capital start with a name prefix (McDonald, DeShawn) or
    have a piece that isn't an ordinary word (JaVale), so they don't match.
    """
    pieces = _CAMEL.split(token.strip(".,;:*()"))
    if len(pieces) < 2 or pieces[0].lower() in _NAME_PREFIXES:
        return False
    return all(_is_ordinary(p, ordinary) for p in pieces)


def clean_suggestion(value: str, ordinary: set[str] = frozenset()) -> str:
    """A detected value made safe to put on a names.txt line ("" if it can't be, or if it
    is plainly not a person: a form label, or code). ``ordinary`` is the English word list.

    Only suggestions are filtered. A value dropped or shortened here is still redacted in the
    output as it was found.
    """
    v = " ".join(re.sub(r"=>|[|#]", " ", value).split()).lstrip("@＠").strip(" ,;:.")
    # A form label the model swept into the name ("Jane Example Address") is not part of it.
    v = _strip_label_words(v).strip(" ,;:.")
    if not re.search(r"[^\W\d_]{2}", v) or _EMAIL.match(v) or _HANDLE.match(v):
        return ""
    toks = v.split()
    # A leftover "Jr" or "van" (the rest of the name was matched by names.txt) is not a person.
    if all(t.lower().strip(".,") in _SUFFIXES | _PARTICLES for t in toks):
        return ""
    if all(t.lower().strip(".,:*") in _FIELD_LABELS for t in toks):
        return ""
    if ordinary and any(_looks_like_code(t, ordinary) for t in toks):
        return ""
    return v


def _suggestion_line(s: Suggestion, active: bool = False) -> str:
    left = f"{'' if active else '# '}{s.name} =>"
    if s.note:
        note = f"# [{s.placeholder}], {s.note}"
    else:
        note = (f"# [{s.placeholder}], {s.mentions} mention{'' if s.mentions == 1 else 's'} "
                f"in {s.files} file{'' if s.files == 1 else 's'}")
    return f"{left.ljust(_SUGGEST_COLUMN)}  {note}"


IDENTIFIER_HELP = ("# Identifiers (numbers, addresses, emails, dates of birth) are listed WITHOUT \"# \": they are "
                   "redacted. To leave one in, put \"# \" in front of it.")
_BOILERPLATE.add(IDENTIFIER_HELP)


def activate_identifiers(path: Path) -> int:
    """Uncomment every commented-out identifier line (``run --redact-identifiers``): numbers,
    addresses, emails and dates of birth become redacted until the user comments one out
    again. People's lines are not touched. Returns how many lines changed. Written as the
    tool's own change, not the user's save."""
    if not path.is_file():
        return 0
    text = path.read_text(encoding="utf-8-sig")
    out, changed = [], 0
    for line in text.splitlines():
        ph = note_placeholder(normalize_entry(line))
        if (line.lstrip().startswith("#") and "=>" in line and ph and is_identifier(ph)
                and line.rstrip() not in _BOILERPLATE and not line.startswith(SUGGEST_HEADER)):
            line = re.sub(r"^(\s*)#\s?", r"\1", line, count=1)
            changed += 1
        out.append(line)
    if changed:
        path.with_suffix(".txt.bak").write_text(text, encoding="utf-8")
        write_keeping_state(path, "\n".join(out) + "\n")
    return changed


def noted_placeholders(path: Path) -> set[str]:
    """Every placeholder in a line note of names.txt, on active and commented lines."""
    if not path.is_file():
        return set()
    return {ph for ph in (note_placeholder(normalize_entry(line)) for line in path.read_text(encoding="utf-8-sig").splitlines()
                          if line.rstrip() not in _BOILERPLATE) if ph}


# ── One block per run ──────────────────────────────────────────────────────
#
# ``run`` makes up to four passes and three rounds of check fixes. Each pass that listed a
# value and each round that fixed one used to start a block under its own heading, so one
# run could leave three NEW (or, with --suggest-names, "More found") and three FOUND BY
# CHECK headings for the same day, with the run's new lines scattered between them. A
# ``RunBlocks`` lasts one run: the first write of each kind starts a block as before, and
# the run's later writes of that kind go inside it.
# Lines are only ever inserted into a block this run wrote: no line already in names.txt
# changes, though lines below an insertion get new numbers (``RunBlocks.moved``).


def _split_lines(text: str) -> list[str]:
    """names.txt as read (``\\n`` line ends) in lines. Only ``\\n`` splits, so a line holding
    another separator (a form feed, U+2028) is written back as it was."""
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    return lines


def _block_key(line: str) -> str:
    """How a line of a run's block is known again later: by its note when it has one, so a
    spelling ``add_spellings`` added to it, or a "# " the user took off, doesn't hide it."""
    return _line_parts(line)[1] or line.rstrip()


@dataclass
class _Block:
    start: int           # 0-based index of its first line
    keys: list[str]      # _block_key of each of its lines, as last written


class RunBlocks:
    """The blocks one ``run`` has written to names.txt, by kind: "new" (``append_found``),
    "suggest" (``append_suggestions``, ``--suggest-names``) and "check" (``autofix.apply``)."""

    def __init__(self) -> None:
        self._blocks: dict[str, _Block] = {}
        self._writes: list[list[tuple[int, int]]] = []   # per write: (0-based line, lines put before it)

    def mark(self) -> int:
        """A point to follow line numbers from (``moved``)."""
        return len(self._writes)

    def moved(self, line_nos: list[int], since: int) -> list[int]:
        """1-based names.txt line numbers as they were at ``since`` (a ``mark()``), as they are now."""
        out = []
        for n in line_nos:
            i = n - 1
            for inserted in self._writes[since:]:
                i += sum(count for at, count in inserted if at <= i)
            out.append(i + 1)
        return out

    def find(self, kind: str, lines: list[str]) -> tuple[int, int] | None:
        """(start, length) of this run's ``kind`` block in ``lines``, or None if the run has
        none, or it isn't there as the run left it (the user changed it while the run worked)."""
        b = self._blocks.get(kind)
        if b is None:
            return None
        m = len(b.keys)
        keys = [_block_key(line) for line in lines]
        if keys[b.start:b.start + m] == b.keys:
            return b.start, m
        # Lines the user added above it while the run worked moved it.
        return next(((s, m) for s in range(len(lines) - m + 1) if keys[s:s + m] == b.keys), None)

    def wrote(self, kind: str, start: int, block: list[str], inserted: list[tuple[int, int]]) -> None:
        for b in self._blocks.values():
            b.start += sum(count for at, count in inserted if at <= b.start)
        self._blocks[kind] = _Block(start, [_block_key(line) for line in block])
        self._writes.append(inserted)


def write_block(path: Path, blocks: RunBlocks | None, kind: str, fresh: list[str],
                extend: Callable[[list[str]], dict[int, list[str]]], keep_state: bool = False) -> list[int]:
    """Add lines to names.txt: inside this run's ``kind`` block when it has one, else ``fresh``
    as a new block at the end, after a blank line. ``extend(block)`` places the new lines in
    the run's block: {i: lines to put before block[i]}, i == len(block) for after its last line.
    Lines are only inserted, so none already in the file changes.

    ``keep_state``: written as the tool's own change (``write_keeping_state``); otherwise a new
    block is appended to the file as it is. Returns the 1-based line numbers of the lines
    added (not the blank line before a new block).
    """
    text = path.read_text(encoding="utf-8-sig") if path.is_file() else ""
    lines = _split_lines(text)
    found = blocks.find(kind, lines) if blocks is not None else None
    if found is None:
        start = len(lines) + (1 if lines else 0)
        block, added = list(fresh), list(range(len(fresh)))
        inserted = [(len(lines), start - len(lines) + len(fresh))]
        new_lines = [*lines, *([""] if lines else []), *fresh]
    else:
        start, length = found
        old = lines[start:start + length]
        where = extend(old)
        block, added, inserted = [], [], []
        for i in range(length + 1):
            put = where.get(i, [])
            if put:
                inserted.append((start + i, len(put)))
            for line in put:
                added.append(len(block))
                block.append(line)
            if i < length:
                block.append(old[i])
        new_lines = [*lines[:start], *block, *lines[start + length:]]
    new_text = "\n".join(new_lines) + "\n"
    if keep_state:
        write_keeping_state(path, new_text)
    elif new_text.startswith(text):
        with path.open("a", encoding="utf-8") as fh:
            fh.write(new_text[len(text):])
    else:
        path.write_text(new_text, encoding="utf-8")
    if blocks is not None:
        blocks.wrote(kind, start, block, inserted)
    return [start + a + 1 for a in added]


def _found_line(s: Suggestion, identifiers_active: bool) -> str:
    return _suggestion_line(s, identifiers_active and s.category != "PERSON")


def _extend_found(block: list[str], new: list[Suggestion], identifiers_active: bool) -> dict[int, list[str]]:
    """Where later finds go in the run's own listing block: each at the end of its kind's group,
    a group heading added (in the usual order) where the kind is new to the block."""
    where: dict[int, list[str]] = {}
    group_headings = {g for g, _c in _GROUPS}
    heads = {line.rstrip(): i for i, line in enumerate(block) if line.rstrip() in group_headings}
    if identifiers_active and any(s.category != "PERSON" for s in new) and IDENTIFIER_HELP not in block:
        where.setdefault(min(heads.values(), default=len(block)), []).append(IDENTIFIER_HELP)
    named = {c for _g, cats in _GROUPS for c in cats}
    for pos, (heading_line, cats) in enumerate(_GROUPS):
        group = [_found_line(s, identifiers_active) for s in new
                 if (s.category in cats if cats else s.category not in named)]
        if not group:
            continue
        if heading_line in heads:
            at = min((i for i in heads.values() if i > heads[heading_line]), default=len(block))
            where.setdefault(at, []).extend(group)
        else:
            at = min((heads[g] for g, _c in _GROUPS[pos + 1:] if g in heads), default=len(block))
            where.setdefault(at, []).extend([heading_line, *group])
    return where


def append_found(path: Path, found: list[Suggestion], profile_name: str, identifiers_active: bool = False,
                 heading: str = "", blocks: RunBlocks | None = None) -> list[str]:
    """Opt-in profiles: list every value the scan found that no names.txt line notes yet,
    grouped by kind. People are commented out; with ``identifiers_active``, identifiers are
    written uncommented (redacted unless the user comments them out). Returns the placeholders
    added. ``heading`` replaces the NEW line's wording (check's findings say where they came from).
    ``blocks``: a later pass of the same run adds to the block its first pass wrote.

    Lines are matched to detections by the "# [PHONE-2]" note, so one value is listed once
    however it is spelled. Adds lines only: the user's own lines are never rewritten.
    """
    listed = noted_placeholders(path)
    new = [s for s in found if s.placeholder not in listed]
    if not new:
        return []
    existing = path.read_text(encoding="utf-8-sig") if path.is_file() else ""
    today = date.today().isoformat()
    if OPT_IN_MARK in existing:
        block = ["#", f"# NEW on {today} ({profile_name} profile): "
                      + (heading or "redacted until you save this file.")]
    else:
        block = [
            (SUGGEST_HEADER + OPT_IN_MARK).ljust(78, "─"),
            f"# What the scan found on {today} ({profile_name} profile). Nothing below is chosen yet:",
            *_OPT_IN_HELP,
        ]
    if identifiers_active and any(s.category != "PERSON" for s in new):
        block.append(IDENTIFIER_HELP)
    named = {c for _g, cats in _GROUPS for c in cats}
    for heading_line, cats in _GROUPS:
        group = [s for s in new if (s.category in cats if cats else s.category not in named)]
        if group:
            block += [heading_line, *(_found_line(s, identifiers_active) for s in group)]
    write_block(path, blocks, "new", block, lambda old: _extend_found(old, new, identifiers_active))
    return [s.placeholder for s in new]


def append_suggestions(path: Path, suggestions: list[Suggestion], profile_name: str,
                       blocks: RunBlocks | None = None) -> int:
    """Add suggestions not already on any line of names.txt, commented out. Returns how many.
    ``blocks``: a later pass of the same run adds to the block its first pass wrote.

    Adds lines only: the user's own lines are never rewritten.
    """
    known = known_aliases(path)
    new, seen = [], set()
    for s in suggestions:
        key = _person_key(s.name)
        if key and key not in known and key not in seen:
            seen.add(key)
            new.append(s)
    if not new:
        return 0
    existing = path.read_text(encoding="utf-8-sig") if path.is_file() else ""
    today = date.today().isoformat()
    if SUGGEST_HEADER in existing:
        block = ["#", f"# More found on {today} ({profile_name} profile):"]
    else:
        block = [
            SUGGEST_HEADER.ljust(78, "─"),
            f"# People the scan found on {today} ({profile_name} profile). None of these",
            *_SUGGEST_HELP,
        ]
    lines = [_suggestion_line(s) for s in new]
    write_block(path, blocks, "suggest", [*block, *lines], lambda old: {len(old): lines})
    return len(new)


# ── Setting roles by placeholder (``redact-local roles``) ──────────────────

_PLACEHOLDER = re.compile(r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*")


@dataclass
class RolesResult:
    roles: int = 0       # lines given a role
    kept: int = 0        # lines marked KEEP (not a person)
    plain: int = 0       # lines made active with no role (keep their [PERSON-n])
    added: int = 0       # people not on any line, added from key.csv
    merged: int = 0      # lines folded into another line (same person, PERSON-1+PERSON-3=...)
    lines: list[int] = field(default_factory=list)


def _role_for(placeholder: str, role: str) -> str | None:
    role = role.strip()
    if not role:
        return None
    if role.upper() == KEEP_ROLE:
        return KEEP_ROLE
    try:
        return _role_label(role, 0)
    except SafeError:
        raise UsageError(
            f"The role for {placeholder} isn't valid: a role must start with a letter and can't be "
            "a built-in placeholder (PERSON, EMAIL, PHONE, HANDLE, ADDRESS...)."
        ) from None


def _with_role(line: str, role: str | None) -> str:
    """The names.txt line, uncommented, with its role set and any note after it kept."""
    body = line.strip().lstrip("#").strip()
    m = _INLINE_COMMENT.search(body)
    note = body[m.start():].strip() if m else ""
    body = body[:m.start()] if m else body
    if "=>" in body:
        body = body.rsplit("=>", 1)[0]
    new = f"{body.strip()} => {role}" if role else f"{body.strip()} =>"
    return f"{new.ljust(_SUGGEST_COLUMN)}  {note}" if note else new


_LABEL_WORDS = {"address", "name", "customer", "phone", "city", "state", "zip", "date"}


def _strip_label_words(alias: str) -> str:
    """Drop form labels the model swept into a name: "Jane Example Address" -> "Jane Example"."""
    toks = alias.split()
    while len(toks) > 1 and toks[-1].strip(":").lower() in _LABEL_WORDS:
        toks.pop()
    while len(toks) > 1 and toks[0].strip(":").lower() in _LABEL_WORDS:
        toks.pop(0)
    return " ".join(toks)


def _line_parts(line: str) -> tuple[list[str], str]:
    """(aliases, trailing note) of a names.txt line, commented or not."""
    body = line.strip().lstrip("#").strip()
    m = _INLINE_COMMENT.search(body)
    note = body[m.start():].strip() if m else ""
    body = body[:m.start()] if m else body
    if "=>" in body:
        body = body.rsplit("=>", 1)[0]
    return [a.strip() for a in body.split("|") if a.strip()], note


def _merged_line(alias_lists: list[list[str]], role: str | None, note: str) -> str:
    """One line for one person: every spelling, the plainest full name first (restore puts it back)."""
    seen, aliases = set(), []
    for lst in alias_lists:
        for a in lst:
            a = _strip_label_words(a)
            if a and a.casefold() not in seen:
                seen.add(a.casefold())
                aliases.append(a)
    names_only = [a for a in aliases if _classify(a).kind == "name"]
    plain = [a for a in names_only if len(a.split()) >= 2 and all(t[:1].isupper() and t[1:].islower() for t in a.split() if t.isalpha())]
    first = min(plain, key=len) if plain else (names_only[0] if names_only else aliases[0])
    aliases.remove(first)
    body = " | ".join([first, *aliases])
    new = f"{body} => {role}" if role else f"{body} =>"
    return f"{new.ljust(_SUGGEST_COLUMN)}  {note}" if note else new


class _NamesIndex:
    """Which names.txt line(s) hold each placeholder. The order of lookups is explained in
    ``set_roles``; ``where`` and ``add_spellings`` use the same one."""

    def __init__(self, text: str, key_values: dict[str, list[str]], line_placeholders: dict[int, str] | None):
        self.lines = text.splitlines()
        self.ours = [line.rstrip() in _BOILERPLATE or line.startswith(SUGGEST_HEADER) for line in self.lines]
        self.line_keys = []
        for line, skip in zip(self.lines, self.ours):
            aliases, _note = _line_parts(normalize_entry(line))
            self.line_keys.append(set() if skip else {k for k in (_person_key(a) for a in aliases) if k})
        self.line_placeholders = line_placeholders or {}
        self.known_lines = {ln - 1 for ln in self.line_placeholders}
        self.key_values = key_values

    def lines_for(self, ph: str) -> tuple[list[int], list[str]]:
        """(line indexes, spellings to add) for one placeholder."""
        lines, ours = self.lines, self.ours
        found = sorted(ln - 1 for ln, p in self.line_placeholders.items() if p == ph)
        if found:
            return found, []
        note = re.compile(rf"#\s*\[{re.escape(ph)}\](?![\w-])")
        noted = [i for i, line in enumerate(lines) if not ours[i] and "=>" in line and note.search(line)]
        commented = [i for i in noted if lines[i].lstrip().startswith("#")]
        unknown = [i for i in noted if i not in self.known_lines]
        if commented or unknown:
            return [(commented or unknown)[0]], []
        spellings = [s for s in (" ".join(re.sub(r"=>|[|#]", " ", v).split()) for v in self.key_values.get(ph, [])) if s]
        keys = {k for k in (_person_key(s) for s in spellings) if k}
        by_key = [i for i, lk in enumerate(self.line_keys) if lk & keys]
        if by_key:
            return [by_key[0]], []
        if spellings:
            return [], [max(spellings, key=lambda v: (len(v.split()) >= 2, len(v)))]
        return [], []


def _line_role(line: str) -> str | None:
    """The role typed after => on a names.txt line (commented or not), or None."""
    body = _INLINE_COMMENT.sub("", line.strip().lstrip("#").strip())
    if "=>" not in body:
        return None
    return body.rsplit("=>", 1)[1].strip() or None


def _norm_placeholder(raw: str) -> str:
    ph = raw.strip().strip("[]").upper()
    if not _PLACEHOLDER.fullmatch(ph):
        raise UsageError("A placeholder should look like PERSON-4 (with or without the brackets).")
    return ph


@dataclass
class Location:
    lines: list[int]    # 1-based names.txt line numbers
    state: str          # active | commented out | key only | not found
    role: str = ""      # active lines: "no role", "a role" or "KEEP" (the role text is never shown)


def where(path: Path, placeholders: list[str], key_values: dict[str, list[str]],
          line_placeholders: dict[int, str] | None = None) -> dict[str, Location]:
    """The names.txt line each placeholder is on now (line numbers move when lines merge)."""
    ix = _NamesIndex(path.read_text(encoding="utf-8-sig"), key_values, line_placeholders)
    out = {}
    for raw in placeholders:
        ph = _norm_placeholder(raw)
        idxs, extra = ix.lines_for(ph)
        if not idxs:
            out[ph] = Location([], "key only" if extra else "not found")
            continue
        line = ix.lines[idxs[0]]
        if line.lstrip().startswith("#"):
            out[ph] = Location([i + 1 for i in idxs], "commented out")
            continue
        role = _line_role(line)
        out[ph] = Location([i + 1 for i in idxs], "active",
                           "no role" if not role else ("KEEP" if role.upper() == KEEP_ROLE else "a role"))
    return out


@dataclass
class SpellingsResult:
    added: int = 0       # spellings added to existing lines
    activated: int = 0   # commented-out lines made active
    created: int = 0     # new lines (a person in the key but on no line)
    lines: list[int] = field(default_factory=list)


def add_spellings(path: Path, additions: list[tuple[str, str]], key_values: dict[str, list[str]],
                  line_placeholders: dict[int, str] | None = None, keep_comment: bool = False) -> SpellingsResult:
    """Add spellings to the names.txt line of each placeholder: [("PERSON-26", "Jane")].

    The line is found as ``set_roles`` finds it. A commented-out line becomes active (with
    ``keep_comment``, it stays commented out: the run adding an OCR spelling decides nothing);
    its role and note are kept. A placeholder that is only in the key gets a new line. All or
    nothing, and a ``names.txt.bak`` is kept. Used by ``adopt`` so a value never has to be typed."""
    text = path.read_text(encoding="utf-8-sig")
    ix = _NamesIndex(text, key_values, line_placeholders)
    lines = list(ix.lines)
    plan: dict = {}
    missing = []
    for raw, value in additions:
        ph = _norm_placeholder(raw)
        value = _strip_quotes(" ".join(re.sub(r"=>|[|#]", " ", value).split()))
        if not value:
            continue
        idxs, extra = ix.lines_for(ph)
        if idxs:
            plan.setdefault(idxs[0], []).append(value)
        elif extra:
            plan.setdefault(("new", ph), list(extra)).append(value)
        else:
            missing.append(ph)
    if missing:
        raise UsageError(f"Not in names.txt or the key, so nothing was changed: {', '.join(sorted(set(missing)))}.")

    result = SpellingsResult()
    appended = []
    for target, values in plan.items():
        if isinstance(target, int):
            line = lines[target]
            aliases, note = _line_parts(line)
            seen = {a.casefold() for a in aliases}
            new = [v for v in dict.fromkeys(values) if v.casefold() not in seen]
            result.added += len(new)
            commented = line.lstrip().startswith("#")
            if commented and not keep_comment:
                result.activated += 1
            role = _line_role(line)
            body = " | ".join([*aliases, *new])
            body = f"{body} => {role}" if role else f"{body} =>"
            if commented and keep_comment:
                body = "# " + body
            lines[target] = f"{body.ljust(_SUGGEST_COLUMN)}  {note}" if note else body
            result.lines.append(target + 1)
        else:
            appended.append(_merged_line([values], None, ""))
            result.created += 1
    for line in appended:
        lines.append(line)
        result.lines.append(len(lines))
    if not result.lines:
        return result
    backup = path.with_suffix(".txt.bak")
    backup.write_text(text, encoding="utf-8")
    write_keeping_state(path, "\n".join(lines) + "\n")
    try:
        parse(path)
    except SafeError:
        write_keeping_state(path, text)   # put it back as it was
        raise
    result.lines.sort()
    return result


def set_roles(path: Path, assignments: list[tuple[str, str]], key_values: dict[str, list[str]],
              line_placeholders: dict[int, str] | None = None) -> RolesResult:
    """Give names.txt lines roles by placeholder, e.g. [("PERSON-4", "OWNER"), ("PERSON-9", "KEEP")].

    ``PERSON-1+PERSON-3`` names one person under several placeholders: their lines are
    merged into one line (every spelling kept as an alias, form labels like "Address"
    dropped), which then gets the role.

    A placeholder's line is, in order: the active line(s) that produce it now
    (``line_placeholders``: line number -> placeholder, from key.csv); a commented
    suggestion line with that "# [PERSON-4]" note (notes can be stale once lines are
    copied and edited, so active lines are trusted first); any line with a spelling
    key.csv has for it (``key_values``: placeholder -> spellings). Someone in the key but
    on no line is added. All or nothing: if any placeholder can't be found, nothing is
    written. Errors name placeholders only, never a value.
    """
    text = path.read_text(encoding="utf-8-sig")
    ix = _NamesIndex(text, key_values, line_placeholders)
    lines = ix.lines
    lines_for = ix.lines_for

    plans = []        # (line indexes, extra spellings, role, label for errors)
    missing, claimed = [], {}
    for raw_ph, raw_role in assignments:
        phs = [p.strip().strip("[]").upper() for p in raw_ph.split("+") if p.strip()]
        if not phs or not all(_PLACEHOLDER.fullmatch(p) for p in phs):
            raise UsageError("A placeholder should look like PERSON-4 (with or without the brackets); "
                             "join one person's placeholders with +, e.g. PERSON-1+PERSON-3=OWNER.")
        label = "+".join(phs)
        role = _role_for(label, raw_role)
        idxs, extra = [], []
        for ph in phs:
            i, s = lines_for(ph)
            if not i and not s:
                missing.append(ph)
            idxs += [x for x in i if x not in idxs]
            extra += s
        for i in idxs:
            if i in claimed:
                if claimed[i] == (label, role):
                    continue
                raise UsageError(f"{claimed[i][0]} and {label} share a names.txt line with different roles. "
                                 "Give it one role, and join one person's placeholders with +, "
                                 "e.g. PERSON-1+PERSON-3=OWNER.")
            claimed[i] = (label, role)
        if any(p[:3] == (idxs, extra, role) for p in plans):
            continue                                          # the same assignment twice
        plans.append((idxs, extra, role, label))
    if missing:
        raise UsageError(f"Not in names.txt or the key, so nothing was changed: {', '.join(missing)}.")

    result = RolesResult()
    replace: dict[int, str] = {}
    drop: set[int] = set()
    appended: list[str] = []
    for idxs, extra, role, _label in plans:
        if not idxs:
            appended.append(_merged_line([extra], role, ""))
            result.added += 1
        elif len(idxs) == 1 and not extra:
            replace[idxs[0]] = _with_role(lines[idxs[0]], role)
        else:
            parts = [_line_parts(lines[i]) for i in idxs]
            replace[idxs[0]] = _merged_line([a for a, _n in parts] + [extra], role, parts[0][1])
            drop.update(idxs[1:])
            result.merged += len(idxs) - 1
        if role == KEEP_ROLE:
            result.kept += 1
        elif role:
            result.roles += 1
        else:
            result.plain += 1

    new_lines = []
    for i, line in enumerate(lines):
        if i in drop:
            continue
        new_lines.append(replace.get(i, line))
        if i in replace:
            result.lines.append(len(new_lines))
    for line in appended:
        new_lines.append(line)
        result.lines.append(len(new_lines))

    backup = path.with_suffix(".txt.bak")
    backup.write_text(text, encoding="utf-8")
    write_keeping_state(path, "\n".join(new_lines) + "\n")
    try:
        parse(path)
    except SafeError:
        write_keeping_state(path, text)   # put it back as it was
        raise
    return result


# ── Matching ───────────────────────────────────────────────────────────────

@dataclass
class Matcher:
    regex: re.Pattern[str]
    entry: NameEntry
    kind: str
    variant: str
    alias: str = ""
    index: int = 1  # 1-based position among this entry's aliases of the same kind
    # An extra test a regex hit must pass, given (text, start, end). None: every hit counts.
    accept: Callable[[str, int, int], bool] | None = None


_SEP = r"[\s_.\-]*"  # "Jane Example", "jane_example", "jane.example", "JaneExample"


def _name_tokens(name: str) -> list[str]:
    """Tokens in first-to-last order, without suffixes ("Example, Jane Q., Jr." -> Jane Q. Example)."""
    name = _SUFFIX_TAIL.sub("", name.strip())
    if name.count(",") == 1:
        last, first = (part.strip() for part in name.split(","))
        if last and first:
            name = f"{first} {last}"
    tokens = [t for t in re.split(r"[\s_,]+", name) if t]
    while len(tokens) > 1 and tokens[-1].lower().strip(".") in _SUFFIXES:
        tokens.pop()
    return tokens


def _split_first_last(tokens: list[str]) -> tuple[str, list[str], list[str]]:
    """(first, middles, last tokens) with particles kept on the surname."""
    first = tokens[0]
    rest = tokens[1:]
    if not rest:
        return first, [], []
    i = len(rest) - 1
    while i > 0 and rest[i - 1].lower().strip(".") in _PARTICLES:
        i -= 1
    return first, rest[:i], rest[i:]


def _seq_regex(tokens: list[str]) -> str:
    parts = []
    for t in tokens:
        for piece in (p for p in t.split("-") if p):  # "Testwell-Smith" also matches "TESTWELL SMITH"
            bare = piece.rstrip(".")
            parts.append(re.escape(bare) + (r"\.?" if len(bare) == 1 or piece.endswith(".") else ""))
    return _SEP.join(parts)


def _bounded(body: str, glued: bool = False) -> str:
    # Letter-only boundaries: "Fakerton2", "Fakerton_resume", "%20Fakerton" and "@janeexample"
    # all match; "Fakertonville" doesn't. A trailing plural "s" is taken too ("the Fakertons").
    if not glued:
        return rf"(?<![^\W\d_]){body}s?(?![^\W\d_])"
    # Multi-word names also match where OCR or a file name ran them into the next word at a
    # lowercase-to-capital break: "ToJaneExample<", "JaneExampleInvoice". (Case-sensitive
    # checks, so "Donald" alone never matches inside "McDonald": one-word names don't use this.)
    return (rf"(?:(?<![^\W\d_])|(?-i:(?<=[a-z])(?=[A-Z]))){body}s?"
            rf"(?:(?![^\W\d_])|(?-i:(?<=[a-z])(?=[A-Z])))")


# ── One-word names inside run-together words ───────────────────────────────
# OCR of a phone screenshot drops spaces: "JaneWorkCell", "PatandJane'scar",
# "askJaneatAcme". ``_bounded`` won't find a one-word name in those, on purpose:
# "Donald" must not match inside "McDonald", nor "Pat" inside "Patrick". ``glued_ok``
# takes only the cases where the capitals, a possessive or the words after the name show
# that separate words were run together.

# Short words that follow a name when the spaces are gone.
_GLUE_WORDS = frozenset("""a an and are as at be but by can did do for from had has he her his i if in is it me my no not
    of on or our said says she so the to up us was we will with you your""".split())
_APOSTROPHES = "'’"


def _glue_segments(run: str, ordinary: set[str], first_is_glue: bool) -> bool:
    """True if ``run`` (lowercase letters) splits wholly into ordinary words. Words under
    three letters must be glue words, so "et" and "ing" don't count."""
    n = len(run)
    if not n:
        return True
    reach = [False] * (n + 1)
    reach[0] = True
    for i in range(n):
        if not reach[i]:
            continue
        for j in range(i + 1, min(n, i + 20) + 1):
            w = run[i:j]
            if w in _GLUE_WORDS or (len(w) >= 3 and w in ordinary and not (i == 0 and first_is_glue)):
                reach[j] = True
    return reach[n]


def glued_ok(text: str, start: int, end: int, ordinary: set[str]) -> bool:
    """Whether a capitalized one-word name at text[start:end] sits inside a run-together
    word in a way that marks it as a separate word. Hits with a normal word boundary on both
    sides are refused here: the ordinary matcher has those."""
    n = len(text)
    s = start
    while s > 0 and text[s - 1].isalpha():
        s -= 1
    e = end
    while e < n and (text[e].isalpha() or (text[e] in _APOSTROPHES and e + 1 < n and text[e + 1].isalpha())):
        e += 1
    left, rest = text[s:start], text[end:e]
    possessive = rest[:2] in ("'s", "’s")
    if possessive:
        rest = rest[2:]
    if not left and (not rest or rest == "s"):
        return False                                   # an ordinary whole-word hit
    token = "".join(c for c in text[s:e] if c.isalpha())
    if token.lower() in ordinary:
        return False                                   # "Markdown", "Jackpot": one real word
    if left and left[:1].isupper() and left[1:].islower() and left.lower() in _NAME_PREFIXES:
        return False                                   # McDonald, DeShawn, FitzGerald
    if left and not left[-1].islower():
        return False                                   # "ABCJane": no lowercase-to-capital break
    if not rest or rest[0].isupper():
        return True                                    # "JaneWorkCell", "ManagerForJane"
    # Lowercase letters follow the name ("Janeand", "Jane'scar"). That is a run-together
    # word only with more evidence: another capital in the word or a break before the name,
    # and then either a possessive or a short glue word straight after ("and", "with").
    if not (left or sum(c.isupper() for c in token) >= 2):
        return False
    run = "".join(c for c in rest[: len(rest) - len(rest.lstrip("abcdefghijklmnopqrstuvwxyz'’"))] if c.isalpha())
    hump = (text[start:end] + run).lower()
    if hump in ordinary:
        return False
    return _glue_segments(run, ordinary, first_is_glue=not possessive)


def _name_variants(name: str, wanted: list[str]) -> list[tuple[str, str, str | None]]:
    """(variant label, regex body, the word if it is a one-word variant) for one name alias."""
    tokens = _name_tokens(name)
    if not tokens:
        return []
    out: list[tuple[str, str, str | None]] = []
    first, middles, last = _split_first_last(tokens)
    # The alias as written is always matched (suffixes and "Last, First" order included).
    written = [t for t in re.split(r"[\s_]+", name.strip()) if t]
    out.append(("as written", _seq_regex(written), written[0] if len(written) == 1 else None))
    if len(tokens) == 1 or not last:
        return out
    if tokens != written:
        out.append(("full", _seq_regex(tokens), None))
    if "full" in wanted and middles:
        out.append(("full", _seq_regex([first, *last]), None))
    if "last-first" in wanted:
        out.append(("last-first", _seq_regex(last) + r"\s*,\s*" + _seq_regex([first, *middles]), None))
        if middles:
            out.append(("last-first", _seq_regex(last) + r"\s*,\s*" + _seq_regex([first]), None))
    if "initial-last" in wanted:
        out.append(("initial-last", re.escape(first[0]) + r"\.?\s*" + _seq_regex(last), None))
    if "first" in wanted and len(first.rstrip(".")) > 1:
        out.append(("first", _seq_regex([first]), first))
    if "last" in wanted:
        single = last[0] if len(last) == 1 and "-" not in last[0] else None
        out.append(("last", _seq_regex(last), single))
        # Each half of a hyphenated surname on its own ("Testwell" from "Testwell-Smith").
        if len(last) == 1 and "-" in last[0]:
            for piece in (p for p in last[0].split("-") if len(p) >= 3):
                out.append(("last", _seq_regex([piece]), piece))
    return out


def _phone_regex(text: str) -> str:
    digits = re.sub(r"\D", "", text)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    body = r"[\s().-]*".join(re.escape(d) for d in digits)
    return rf"(?<!\d)(?:\+?1[\s.-]*)?\(?{body}(?!\d)"


def build_matchers(nf: NamesFile, variants: list[str], on_keep_list, ordinary: set[str]) -> list[Matcher]:
    """Compile regexes for every alias and variant in names.txt.

    ``on_keep_list(word)`` says whether a word is a keep-list term: a one-word
    variant on the keep list is skipped (so a client named "Jane Washington" doesn't take "Washington"
    with her). ``ordinary`` is the English word list: a one-word variant that is
    an ordinary word only matches when capitalized.
    """
    matchers: list[Matcher] = []
    for entry in nf.entries:
        seen: Counter = Counter()
        for alias in entry.aliases:
            seen[alias.kind] += 1
            idx = seen[alias.kind]
            if alias.kind == "email":
                rx = re.compile(rf"(?<![\w.+-]){re.escape(alias.text)}(?![\w-]|\.\w)", re.I)
                matchers.append(Matcher(rx, entry, "email", "as written", alias.text, idx))
            elif alias.kind == "handle":
                bare = alias.text.lstrip("@＠")
                # Not inside a longer alphanumeric run, but "qfakerton_old" and "x.qfakerton"
                # count. Not the local part of an email: the email detector takes that whole.
                rx = re.compile(rf"(?<![A-Za-z0-9])[@＠]?{re.escape(bare)}(?![A-Za-z0-9])(?![@＠])", re.I)
                matchers.append(Matcher(rx, entry, "handle", "as written", alias.text, idx))
            elif alias.kind == "phone":
                matchers.append(Matcher(re.compile(_phone_regex(alias.text)), entry, "phone", "as written", alias.text, idx))
            else:
                for label, body, word in _name_variants(alias.text, variants):
                    if word is not None:
                        bare = word.rstrip(".")
                        if label != "as written" and (on_keep_list(bare) or len(bare) < 2):
                            continue
                        if bare.lower() in ordinary:
                            # Capitalized or ALL CAPS only: "Grant" the person, not "grant" the verb.
                            forms = {bare, bare[:1].upper() + bare[1:], bare[:1].upper() + bare[1:].lower(), bare.upper()}
                            alt = "|".join(re.escape(f) for f in sorted(forms))
                            matchers.append(Matcher(re.compile(_bounded(f"(?:{alt})")), entry, "name", label))
                        else:
                            matchers.append(Matcher(re.compile(_bounded(body), re.I), entry, "name", label))
                        glued = _glued_matcher(bare, entry, label, on_keep_list, ordinary)
                        if glued:
                            matchers.append(glued)
                        continue
                    matchers.append(Matcher(re.compile(_bounded(body, glued=True), re.I), entry, "name", label))
    return matchers


def _glued_matcher(bare: str, entry: NameEntry, label: str, on_keep_list, ordinary: set[str]) -> Matcher | None:
    """A matcher for a one-word name inside a run-together word (see ``glued_ok``), or None
    for a word too short to look for that way. A name that is also an ordinary word ("Mark",
    "Grace") is included: ``glued_ok`` only takes it where the word was plainly run together."""
    if len(bare) < 3 or not bare.isalpha() or on_keep_list(bare):
        return None
    forms = {bare[:1].upper() + bare[1:].lower()}
    if bare[:1].isupper():
        forms.add(bare)                                # "McDonald" as written
    alt = "|".join(re.escape(f) for f in sorted(forms))
    rx = re.compile(rf"(?:(?<![^\W\d_])|(?<=[a-z]))(?:{alt})")
    return Matcher(rx, entry, "name", f"{label}, run together",
                   accept=lambda text, a, b: glued_ok(text, a, b, ordinary))
