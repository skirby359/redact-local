r"""Cleared files: scan a document once, clear it, and from then on show only what is new.

    redact-local clear <matter> [file-or-subfolder] [--as-is]
    redact-local status <matter>

Three files, none of which holds text from a document. The two private ones are keyed by
the originals' file names, as the manifest always was; the rest is hashes, offsets and counts.
(A short hash of one word can be guessed back by trying words: they stay private.)

``_redact\manifest.json`` (written by every run) has a ``sources`` map, one record per
source file the run wrote an output for:

    sha256          of the original's bytes
    text_sha256     of the text the file yielded (what the redactions index into)
    name_sha256     of its folder and file-name parts, as the run reads them
    covered         merged [start, end) intervals of that text the run redacted
    name_covered    the same for each folder and file-name part, in order
    left_in         merged intervals that show a value on purpose: a value whose names.txt
                    line is commented out (opt-in), a keep-list term, a "=> KEEP" line
    name_left_in    the same for each name part
    above_address   merged intervals of the page numbers, years and ZIPs right above an address
                    (patterns.numbers_above_addresses)
    decision        a hash of the text and of every redaction's place and placeholder
    output, output_sha256, copy_sha256     the files the run wrote for it
    copy, copy_basis    the copy's result (status, a fixed-wording reason, counts) and a hash of
                    what it was made from: the next run keeps a copy it would make again
                    from the same things (pipeline._copy_basis)
    miss_keys       short hashes of the file's possible-miss values (``miss_key``)

``_redact\cleared.json`` (the ledger; only ``clear`` writes it) has, for each file the user
cleared, what the manifest said about it at that moment (sha256, text_sha256, name_sha256,
covered, name_covered), the keys of the check findings it had then (``seen``), when, and the
build. Plus ``misses_seen``: the miss_keys of every file cleared so far.

``redacted\_cleared.json`` (written by run, check and clear; Claude may read it) lists the
output files that are cleared and have nothing open, by their path inside ``redacted\``, and
counts the files that wait. Redacted output names and counts only.

A cleared file stays cleared across reruns. It is judged again on every run, check, clear
and status, by comparing its ledger record with the manifest, and re-opens when:

- its bytes changed ("changed on disk");
- the same bytes now yield different text ("read differently": EXTRACT_SCHEMA or an OCR
  model changed);
- some place that was redacted when it was cleared no longer is ("less redacted").

More redaction never re-opens a file. Nor does a place that shows again only because the
user decided to leave that value in: a place that lies inside the manifest's ``left_in``
intervals is not counted as "less redacted". The run reports how many cleared files now show
such values. The same goes for a place inside ``above_address``: earlier versions took a page
number, a year or a ZIP above an address into it, and the next run shows that number again.
Anything else that comes back into view (a names.txt line deleted, a commented "VALUE:" line, a
PAGES line removed, another profile) re-opens the file: where the test can't tell, it re-opens.

How exact that is. ``left_in`` is found by value, not by person (``pipeline._left_in_intervals``):
every place the text holds a spelling the key has for a placeholder the run left in, every
keep-list term, every detection a keep-list term saved. So:

- A place that shows a left-in value in a form the key doesn't hold for that placeholder
  (a name the run redacted as a split OCR misreading, a spelling of two letters) is not
  recognized, and the file re-opens.
- One case errs the other way. If two people share a spelling ("Robert"), one is left in
  on purpose, and the other's own redaction is lost for another reason (their line was
  deleted), the place the second one's name shows again reads as the value left in, and the
  file stays cleared. ``check`` treats a value left in the same way: by its text.

In a cleared file, ``check`` hides a finding whose key is in that file's ``seen`` set: it
is counted, not listed, and nothing waits on it. A finding with a new key is shown and
graded like any other. ``check --all`` lists everything. ``clear`` brings check.json's
``open`` and ``seen_places`` up to date with what it cleared, so ``publish`` need not wait
for another check.

Clearing is the user's act, in every profile: nothing here clears a file by itself. A file
whose output was edited by hand after the run is not cleared (the next run would write the
output again without the edit).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from redact_local import build
from redact_local.errors import SafeError, UsageError

LEDGER = "cleared.json"        # <matter>\_redact\cleared.json: only `clear` writes it
PUBLIC = "_cleared.json"       # <matter>\redacted\_cleared.json: output paths and counts, for Claude
VERSION = 1
METADATA_SUFFIX = " [metadata]"   # check's name for a copy's metadata: "copies\<file> [metadata]"

CLEARED, NEW = "cleared", "new"
CHANGED, LESS, READ = "changed on disk", "less redacted", "read differently"
REOPENED = (CHANGED, LESS, READ)


# ── Intervals and hashes ───────────────────────────────────────────────────


def merge(intervals) -> list[list[int]]:
    """Sorted, non-overlapping [start, end) intervals covering the same places."""
    out: list[list[int]] = []
    for a, b in sorted((int(a), int(b)) for a, b in intervals):
        if b <= a:
            continue
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def subtract(a, b) -> list[list[int]]:
    """The parts of ``a`` that ``b`` doesn't cover."""
    a, b = merge(a), merge(b)
    out: list[list[int]] = []
    i = 0
    for start, end in a:
        while i < len(b) and b[i][1] <= start:
            i += 1
        cur, j = start, i
        while j < len(b) and b[j][0] < end:
            if b[j][0] > cur:
                out.append([cur, b[j][0]])
            cur = max(cur, b[j][1])
            j += 1
        if cur < end:
            out.append([cur, end])
    return out


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def file_hash(path: Path) -> str:
    """SHA-256 of a file's bytes, or "" if it can't be read."""
    h = hashlib.sha256()
    try:
        with path.open("rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                h.update(block)
    except OSError:
        return ""
    return h.hexdigest()


def miss_key(value: str) -> str:
    """A possible-miss value as a short hash: the same word in any case, with any spacing."""
    return hashlib.sha256(("miss\0" + " ".join(value.split()).casefold()).encode("utf-8")).hexdigest()[:12]


_PAIR = re.compile(r"\[\n\s*(-?\d+),\n\s*(-?\d+)\n\s*\]")


def dumps(data) -> str:
    """JSON, indented, with each [start, end] pair on one line. A string can't hold a raw
    line break in JSON, so the pattern only ever matches a pair of numbers."""
    return _PAIR.sub(r"[\1, \2]", json.dumps(data, indent=1))


def _norm(path: str) -> str:
    return path.replace("\\", "/").casefold()


# ── The ledger and the manifest ────────────────────────────────────────────


@dataclass
class Ledger:
    sources: dict[str, dict] = field(default_factory=dict)   # source path -> its record when cleared
    misses_seen: set[str] = field(default_factory=set)
    unreadable: bool = False     # the file is there but damaged: nothing counts as cleared


def load(private: Path) -> Ledger:
    """The ledger, empty if there is none. A damaged one counts as empty (every file waits)
    and says so; ``clear`` refuses to write over it."""
    path = private / LEDGER
    if not path.is_file():
        return Ledger()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        sources = {str(k): dict(v) for k, v in data["sources"].items()}
        return Ledger(sources, {str(x) for x in data.get("misses_seen", [])})
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return Ledger(unreadable=True)


def _save(private: Path, ledger: Ledger) -> None:
    """Called by ``clear`` only. Written beside the old file and swapped in, so a clear that
    is interrupted leaves the earlier record."""
    data = {
        "version": VERSION,
        "note": "Files cleared by 'redact-local clear', by their original names. Hashes, text offsets and "
                "times: no document text.",
        "sources": dict(sorted(ledger.sources.items(), key=lambda kv: kv[0].casefold())),
        "misses_seen": sorted(ledger.misses_seen),
    }
    fd, tmp = tempfile.mkstemp(prefix="cleared-", suffix=".tmp", dir=private)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(dumps(data))
        os.replace(tmp, private / LEDGER)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _manifest(private: Path) -> dict:
    """The last run's manifest, or {} when there is none this version can use."""
    from redact_local.pipeline import OUT_NAME

    try:
        data = json.loads((private / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("out_dir") != OUT_NAME:
        return {}
    return data


def state_of(entry: dict | None, now: dict | None) -> tuple[str, bool]:
    """(state, shows left-in values) of one source file: its ledger record against what the
    last run recorded for it. The second is True for a cleared file where a place redacted
    when it was cleared shows again inside a value left in on purpose. Every such place lies
    in one, or is a number above an address (``shows_numbers``): any other re-opens the file."""
    if entry is None:
        return NEW, False
    if not now or not now.get("sha256") or not now.get("text_sha256"):
        return READ, False            # the run recorded nothing to compare with: can't vouch for it
    if entry.get("sha256") != now["sha256"]:
        return CHANGED, False
    if entry.get("text_sha256") != now["text_sha256"] or entry.get("name_sha256") != now.get("name_sha256"):
        return READ, False
    try:
        was = [entry["covered"], *entry.get("name_covered", [])]
        is_ = [now["covered"], *now.get("name_covered", [])]
        left = [now.get("left_in", []), *now.get("name_left_in", [])]
        if len(was) != len(is_) or len(left) != len(is_):
            return READ, False
        above = [now.get("above_address", []), *([] for _ in is_[1:])]      # a file name is one line
        shows = False
        for before, after, on_purpose, numbers in zip(was, is_, left, above):
            back = subtract(before, after)           # redacted then, in view now
            rest = subtract(back, on_purpose)
            if subtract(rest, numbers):
                return LESS, False
            shows = shows or rest != back
    except (KeyError, TypeError, ValueError):
        return READ, False
    return CLEARED, shows


def shows_numbers(entry: dict, now: dict) -> bool:
    """Whether a file ``state_of`` finds cleared shows a page number, a year or a ZIP above an
    address that was redacted with the address when the file was cleared."""
    return bool(subtract(subtract(entry["covered"], now["covered"]), now.get("left_in", [])))


@dataclass
class View:
    """Every source file the last run wrote an output for, and where it stands."""
    outputs: dict[str, str] = field(default_factory=dict)     # source -> output path inside redacted\
    states: dict[str, str] = field(default_factory=dict)      # source -> cleared | new | one of REOPENED
    shows_left: set[str] = field(default_factory=set)         # cleared, and now showing values left in on purpose
    shows_numbers: set[str] = field(default_factory=set)      # cleared, and now showing a number above an address
    seen: dict[str, frozenset[str]] = field(default_factory=dict)   # cleared source -> finding keys seen
    by_file: dict[str, str] = field(default_factory=dict)     # output or copy path, as check names it -> source
    records: dict[str, dict] = field(default_factory=dict)    # source -> the manifest's record
    ledger: Ledger = field(default_factory=Ledger)

    def source_of(self, file: str) -> str | None:
        """The source a check hit's file belongs to: an output, a copy, or a copy's metadata."""
        return self.by_file.get(_norm(file.removesuffix(METADATA_SUFFIX)))

    def seen_in(self, file: str, key: str) -> bool:
        """True if ``file`` belongs to a cleared source that had a finding with this key when
        it was cleared."""
        source = self.source_of(file)
        return source is not None and key in self.seen.get(source, ())

    def counts(self) -> dict:
        states = list(self.states.values())
        return {
            "total": len(states), "cleared": states.count(CLEARED), "new": states.count(NEW),
            "reopened": sum(states.count(s) for s in REOPENED),
            "changed_on_disk": states.count(CHANGED), "less_redacted": states.count(LESS),
            "read_differently": states.count(READ),
            "showing_left_in": len(self.shows_left), "showing_numbers": len(self.shows_numbers),
            "ledger_unreadable": self.ledger.unreadable,
        }


def overview(private: Path, ledger: Ledger | None = None) -> View:
    from redact_local.pipeline import COPIES

    manifest = _manifest(private)
    ledger = load(private) if ledger is None else ledger
    view = View(ledger=ledger)
    outputs = manifest.get("outputs")
    if not isinstance(outputs, dict):
        return view
    view.outputs = {str(k): str(v) for k, v in outputs.items()}
    records = manifest.get("sources")
    view.records = records if isinstance(records, dict) else {}
    for source, rel in view.outputs.items():
        view.by_file[_norm(rel)] = source
        state, shows = state_of(ledger.sources.get(source), view.records.get(source))
        view.states[source] = state
        if state == CLEARED:
            view.seen[source] = frozenset(map(str, ledger.sources[source].get("seen", [])))
            if shows:
                view.shows_left.add(source)
            if shows_numbers(ledger.sources[source], view.records[source]):
                view.shows_numbers.add(source)
    copies = manifest.get("copies")
    for source, rel in (copies.items() if isinstance(copies, dict) else ()):
        if source in view.outputs:
            view.by_file[_norm(f"{COPIES}/{rel}")] = source
    return view


def files_line(counts: dict) -> str:
    """"Files: 58 cleared (not listed), 2 new, 1 reopened (1 changed on disk, 0 less
    redacted, 0 read differently)"."""
    line = (f"Files: {counts['cleared']} cleared" + (" (not listed)" if counts["cleared"] else "")
            + f", {counts['new']} new, {counts['reopened']} reopened")
    if counts["reopened"]:
        line += (f" ({counts['changed_on_disk']} changed on disk, {counts['less_redacted']} less redacted, "
                 f"{counts['read_differently']} read differently)")
    return line


def notes(counts: dict) -> list[str]:
    """What goes under the Files line, when there is something to say."""
    out = []
    n = counts.get("showing_left_in", 0)
    if n:
        out.append(f"Left in on purpose since they were cleared: {n} cleared {'file' if n == 1 else 'files'} now "
                   f"{'shows' if n == 1 else 'show'} a value you commented out in names.txt, marked KEEP or put on a "
                   f"keep list. {'It stays' if n == 1 else 'They stay'} cleared.")
    n = counts.get("showing_numbers", 0)
    if n:
        out.append(f"Addresses keep to their own lines now: {n} cleared {'file' if n == 1 else 'files'} "
                   f"{'shows' if n == 1 else 'show'} a page number, a year or a ZIP above an address that was redacted "
                   f"with it before. {'It stays' if n == 1 else 'They stay'} cleared. This line goes once you clear "
                   "again.")
    if counts.get("ledger_unreadable"):
        out.append("WARNING: the record of cleared files (_redact\\cleared.json) could not be read, so no file "
                   "counts as cleared. Restore it from a backup, or delete it and clear the files again.")
    return out


# ── Findings from check.json ───────────────────────────────────────────────


def _waits(f: dict) -> bool:
    """A finding something waits on, unless every place it was found has been seen: possible
    personal data, not marked reviewed, graded "eye" (in a full review every finding is)."""
    from redact_local.check import GATED

    return f.get("kind") in GATED and not f.get("reviewed") and f.get("grade", "eye") == "eye"


def _unseen_files(f: dict, view: View) -> list[str]:
    key = str(f.get("seen_key") or "")
    return [file for file in (f.get("files") or {}) if not view.seen_in(file, key)]


def open_findings(findings: list[dict], view: View) -> tuple[int, set[str], set[str]]:
    """(open findings, the files they are in, the sources those files belong to), judged
    against the ledger as it is now: a place in a cleared file whose ``seen`` set has the
    finding's key doesn't count."""
    n, files, sources = 0, set(), set()
    for f in findings:
        if not _waits(f):
            continue
        unseen = _unseen_files(f, view)
        if not unseen:
            continue
        n += 1
        files.update(unseen)
        sources.update(s for s in map(view.source_of, unseen) if s is not None)
    return n, files, sources


def _strays(out_dir: Path, view: View) -> int:
    """Text files in the output folder that the last run's manifest doesn't name: an earlier
    output a run couldn't remove, or a file put there by hand. Nobody has cleared those."""
    known = {_norm(rel) for rel in view.outputs.values()}
    try:
        return sum(1 for p in out_dir.rglob("*.txt")
                   if p.is_file() and _norm(str(p.relative_to(out_dir))) not in known)
    except OSError:
        return 0


def listing(out_dir: Path, view: View, findings: list[dict] | None) -> tuple[list[str], int]:
    """(output paths open to read, files waiting). A path is listed when its source is
    cleared and no open finding has an unseen place in it, its copy or its copy's metadata.
    ``findings`` None (no check has looked at the output as it is now): nothing is listed.
    Waiting: every output not listed, and every stray text file in the folder."""
    listed: list[str] = []
    if findings is not None:
        _n, _files, held = open_findings(findings, view)
        listed = sorted((view.outputs[s].replace("\\", "/") for s, state in view.states.items()
                         if state == CLEARED and s not in held), key=str.casefold)
    return listed, len(view.outputs) - len(listed) + _strays(out_dir, view)


def write_public(private: Path, out_dir: Path, findings: list[dict] | None, view: View | None = None) -> dict:
    r"""Write ``redacted\_cleared.json``. ``findings``: the records of a check made of the
    output as it is now, or None after a run (its check, if it has one, writes the file
    again). Output paths and counts only: never an original's name, never a value."""
    view = overview(private) if view is None else view
    listed, waiting = listing(out_dir, view, findings)
    c = view.counts()
    data = {
        "tool": "redact-local", "build": build(),
        "written_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "note": "Output files the user has cleared ('redact-local clear') that have nothing open, as paths "
                "inside this folder. While 'waiting' is above zero, open only these paths and don't list or "
                "search this folder. 'checked' false: no check has looked at the output since the last run, "
                "so nothing is listed until one has.",
        "checked": findings is not None,
        "cleared": listed,
        "waiting": waiting,
        "files": {"total": c["total"], "cleared": c["cleared"], "new": c["new"], "reopened": c["reopened"],
                  "cleared_showing_values_left_in_on_purpose": c["showing_left_in"],
                  "cleared_showing_numbers_above_addresses": c["showing_numbers"]},
    }
    (out_dir / PUBLIC).write_text(json.dumps(data, indent=1), encoding="utf-8")
    return data


def _fresh_check(private: Path, out_dir: Path) -> list[dict] | None:
    """The last check's findings if it was made of the output as it is now, by a version
    that records where each finding is; else None."""
    from redact_local import check
    from redact_local.pipeline import COPIES

    try:
        data = json.loads((private / check.CHECK_JSON).read_text(encoding="utf-8"))
        findings = list(data["findings"])
        fresh = bool(data.get("fingerprint")) and data["fingerprint"] == check.fingerprint(out_dir, private / COPIES)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not fresh or any("files" not in f or "seen_key" not in f for f in findings):
        return None
    return findings


# ── status ─────────────────────────────────────────────────────────────────


@dataclass
class Status:
    matter: Path
    counts: dict
    checked: bool              # a check has looked at the output as it is now
    open_findings: int = 0
    open_files: int = 0
    listed: int = 0            # output files open to read (what redacted\_cleared.json would list)
    waiting: int = 0


def status(path) -> Status:
    """Where the matter's files stand, from the manifest, the ledger and check.json. Loads
    no model and reads no document: it hashes the output files to see whether the last check
    still describes them."""
    from redact_local.pipeline import OUT_NAME, PRIVATE, matter_paths

    matter, _scope = matter_paths(path)
    private, out_dir = matter / PRIVATE, matter / OUT_NAME
    if not out_dir.is_dir() or not _manifest(private):
        raise SafeError("This matter has no redacted output yet. Run it first.")
    view = overview(private)
    findings = _fresh_check(private, out_dir)
    listed, waiting = listing(out_dir, view, findings)
    st = Status(matter, view.counts(), findings is not None, listed=len(listed), waiting=waiting)
    if findings is not None:
        st.open_findings, files, _sources = open_findings(findings, view)
        st.open_files = len(files)
    return st


# ── clear ──────────────────────────────────────────────────────────────────


@dataclass
class ClearResult:
    matter: Path
    cleared_now: int = 0        # files this call cleared
    cleared_total: int = 0      # files cleared in all, after it
    waiting: int = 0            # output files still not open to read
    waiting_findings: int = 0   # open findings in them
    held_back: int = 0          # in scope, with an open finding, left waiting (no --as-is)
    edited: int = 0             # in scope, not cleared: the output isn't the file the run wrote
    as_is: bool = False
    counts: dict = field(default_factory=dict)


def clear(path, target=None, as_is: bool = False) -> ClearResult:
    """Clear every waiting file that has no open "eye" finding; with ``as_is``, also the
    files that have some (the user has read them in check.txt and they are fine).
    ``target``: a file or subfolder of the matter's originals, to clear only that.

    Refused unless the last check was made of the output as it is now, as ``check --ok`` is:
    what is cleared is what that check looked at. A file whose output was edited by hand
    since the run is not cleared: a rerun would write it again without the edit."""
    from redact_local import check
    from redact_local.pipeline import COPIES, OUT_NAME, PRIVATE, _in_scope, matter_paths

    matter, scope = matter_paths(path)
    if target:
        t = Path(target).expanduser()
        if not t.is_absolute() and not t.exists():
            t = matter / t
        other, scope = matter_paths(t)
        if other != matter:
            raise UsageError("That file or subfolder isn't inside this matter.")
    scope_rel = scope.relative_to(matter) if scope is not None else None
    private, out_dir = matter / PRIVATE, matter / OUT_NAME
    manifest = _manifest(private)
    if not out_dir.is_dir() or not manifest:
        raise SafeError("This matter has no redacted output yet. Run it, check it, then clear.")
    if not isinstance(manifest.get("sources"), dict):
        raise SafeError("This matter's output was made by an older version of redact-local. Rerun it, check it, "
                        "then clear.")
    path_json = private / check.CHECK_JSON
    if not path_json.is_file():
        raise SafeError("No check results for this matter yet. Run 'redact-local check', read check.txt, then clear.")
    try:
        checked = json.loads(path_json.read_text(encoding="utf-8"))
        findings = list(checked["findings"])
    except (OSError, ValueError, KeyError, TypeError):
        raise SafeError("The check results file could not be read. Run 'redact-local check' again, then clear.") from None
    if not checked.get("fingerprint") or checked["fingerprint"] != check.fingerprint(out_dir, private / COPIES):
        raise SafeError("The output has changed since the check you read (a rerun?), so what it found may not be "
                        "what is there now. Run 'redact-local check', read check.txt, then clear.")
    if checked.get("copies_unreadable"):
        raise SafeError("The last check couldn't read a redacted copy back, so that file wasn't checked. Rerun, "
                        "check, then clear.")
    if any("files" not in f or "seen_key" not in f for f in findings):
        raise SafeError("The last check was made by an older version. Run 'redact-local check' again, then clear.")
    ledger = load(private)
    if ledger.unreadable:
        raise SafeError("The record of cleared files (_redact\\cleared.json) could not be read. Restore it from a "
                        "backup, or delete it (every file then waits again), then clear.")

    view = overview(private, ledger)
    in_scope = [s for s in view.outputs if _in_scope(s, scope_rel)]
    if scope_rel is not None and not in_scope:
        raise SafeError("The last run wrote no output for that file or subfolder. Run it, check it, then clear.")
    # What the check found in each source's output, copy and copy metadata.
    keys: dict[str, set[str]] = {}       # source -> the key of every finding in it
    fresh: dict[str, bool] = {}          # source -> it has a finding not seen before
    held: dict[str, bool] = {}           # source -> one of those is open
    for f in findings:
        key = str(f.get("seen_key") or "")
        for file in (f.get("files") or {}):
            source = view.source_of(file)
            if source is None:
                continue
            keys.setdefault(source, set()).add(key)
            if not view.seen_in(file, key):
                fresh[source] = True
                held[source] = held.get(source, False) or _waits(f)

    result = ClearResult(matter, as_is=as_is)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for source in in_scope:
        record = view.records.get(source)
        cleared = view.states[source] == CLEARED
        if cleared and not fresh.get(source) and source not in view.shows_numbers:
            continue                     # cleared, nothing new in it: its record stays as it is
        if not record or not record.get("sha256") or not record.get("text_sha256"):
            continue                     # the run recorded nothing to clear it on
        if held.get(source) and not as_is:
            result.held_back += 1
            continue
        if file_hash(out_dir / view.outputs[source]) != record.get("output_sha256"):
            # The output is not the file the run wrote: it was edited by hand. The next run
            # writes it again without the edit, and that is not what the user looked at.
            result.edited += 1
            continue
        earlier = set(view.seen[source]) if cleared else set()
        ledger.sources[source] = {
            "sha256": record["sha256"], "text_sha256": record["text_sha256"],
            "name_sha256": record.get("name_sha256", ""),
            "covered": merge(record.get("covered", [])),
            "name_covered": [merge(part) for part in record.get("name_covered", [])],
            "seen": sorted(earlier | keys.get(source, set())),
            "cleared_at": now, "build": build(),
        }
        ledger.misses_seen.update(map(str, record.get("miss_keys", [])))
        result.cleared_now += 1
    # The record of a file that is no longer in the matter is left where it is: it costs
    # nothing, and a file the last run could not read is not in the manifest either.
    _save(private, ledger)

    view = overview(private, ledger)
    # check.json says, per finding, whether it is open and how many of its places have been
    # seen: both follow from the ledger, so they are brought up to date here. publish reads
    # them, and would otherwise wait on findings that were just cleared as they are.
    for f in findings:
        key, files = str(f.get("seen_key") or ""), f.get("files") or {}
        f["seen_places"] = sum(int(n) for file, n in files.items() if view.seen_in(file, key))
        f["open"] = _waits(f) and bool(_unseen_files(f, view))
    path_json.write_text(json.dumps(checked, indent=1), encoding="utf-8")
    write_public(private, out_dir, findings, view)
    result.counts = view.counts()
    result.cleared_total = result.counts["cleared"]
    _listed, result.waiting = listing(out_dir, view, findings)
    result.waiting_findings, _files, _sources = open_findings(findings, view)
    return result
