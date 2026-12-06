r"""One run over a matter folder (or a file or subfolder inside one).

Layout, for a matter folder ``X``:

    X\                    the originals (never modified)
    X\_redact\            private: names.txt, keep.txt, key.csv, review.html,
                          manifest.json, run.log. Claude never reads this.
    X\redacted\           one .txt per source file, names redacted too, plus
                          _summary.json (counts only). Claude reads this after
                          the user has checked review.html. Never read as input.
                          Text only: no pictures.
    X\_redact\copies\    redacted copies of Word files, PDFs and images in their own
                          format (pictures show what OCR didn't read). Private: they
                          leave the matter only through ``publish``.
    X\_drafts\            optional: work product written with placeholders, and the
                          restored copies made from it. Never read as input, so a
                          draft is not mistaken for one of the matter's documents.
    X\_public\            optional: documents that are already on the public record
                          (filed pleadings, recorded instruments, published notices).
                          The user puts them there. Never read as input and never
                          redacted: Claude may read them as they are.

Before 0.2.0 the output went to a sibling folder, ``X - redacted``. A run leaves
that folder alone and reports it, so the user can delete it.

A file or subfolder is treated as part of its matter (the nearest folder above
it with a _redact folder): same names.txt, same key, output into the same
``redacted`` folder.
"""

from __future__ import annotations

from redact_local import netguard

netguard.install()

import json  # noqa: E402
import logging  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import uuid  # noqa: E402
from collections import Counter  # noqa: E402
from dataclasses import dataclass, field  # noqa: E402
from datetime import datetime, timezone  # noqa: E402
from pathlib import Path  # noqa: E402

from redact_local import __version__, build, copies, names, patterns, review  # noqa: E402
from redact_local.config import config_dir, load_common_words, load_keep_terms, load_profile, normalize_term  # noqa: E402
from redact_local.errors import SafeError  # noqa: E402
from redact_local.placeholders import Registry  # noqa: E402
from redact_local.textnorm import normalize_text  # noqa: E402

PRIVATE = "_redact"
OUT_NAME = "redacted"          # <matter>\redacted\, next to <matter>\_redact\
LEGACY_SUFFIX = " - redacted"  # before 0.2.0: <matter> - redacted\, beside the matter
DRAFTS = "_drafts"             # <matter>\_drafts\: drafts and their restored copies, never input
PUBLIC = "_public"             # <matter>\_public\: public-record documents, never input, never redacted
COPIES = "copies"              # <matter>\_redact\copies\: redacted copies in the original format
SKIP_FILES = {"desktop.ini", "thumbs.db", ".ds_store"}

log = logging.getLogger("redact_local.run")


@dataclass
class FileResult:
    source: str                     # path relative to the matter folder (private)
    path: Path
    extracted: object = None
    analysis: object = None
    name_parts: list[str] = field(default_factory=list)
    name_analyses: list = field(default_factory=list)
    output: str | None = None       # output path relative to the output folder
    error: str | None = None        # private: shown in review.html only
    copy: object = None             # copies.CopyResult, when a redacted copy was attempted
    left_in: int = 0                # opt-in: occurrences left in on purpose (text and file name)
    withheld_pages: int = 0         # pages blanked whole (identity documents, names.txt PAGES lines)


@dataclass
class RunResult:
    matter: Path
    out_dir: Path
    private: Path
    review: Path
    summary_path: Path
    log_path: Path
    profile: str
    model: str
    summary: dict
    names_created: bool
    blocked: list[dict]
    names_suggested: int = 0          # people (opt-in: values) added to names.txt, commented out
    names_suggest_failed: bool = False
    opt_in: bool = False              # this run decided by names.txt (see _apply_opt_in)
    legacy_names: bool = False        # opt-in profile, but names.txt predates opt-in: all redacted
    left_in: tuple[int, int] = (0, 0)  # opt-in: (occurrences, distinct values) left in the output
    pending: int = 0                  # opt-in: listed values still redacted until the user saves names.txt
    client_seeded: bool = False       # an active CLIENT line was added from the matter folder's name
    legacy_out: Path | None = None    # an older "<matter> - redacted" folder, left alone
    drafts_dir: Path | None = None    # <matter>\_drafts, when present: not read as input
    public_dir: Path | None = None    # <matter>\_public, when present: not read as input, not redacted
    copies: bool = True               # redacted copies in the original format were made


def is_output_dir(p: Path) -> bool:
    """A redact-local output folder: ``<matter>\\redacted`` (beside a ``_redact`` folder),
    or an older ``<matter> - redacted`` folder."""
    return p.name.endswith(LEGACY_SUFFIX) or (p.name.casefold() == OUT_NAME and (p.parent / PRIVATE).is_dir())


def legacy_out_dir(matter: Path) -> Path:
    return matter.parent / f"{matter.name}{LEGACY_SUFFIX}"


def _check_out_dir(out_dir: Path, private: Path) -> None:
    """Refuse to write into a "redacted" folder redact-local didn't make.

    It could be the user's own folder (court-redacted filings, say). Writing into it
    would mix their files into the folder Claude reads, and skip them as input.
    """
    if not out_dir.exists():
        return
    if out_dir.is_dir():
        if not any(out_dir.iterdir()):
            return
        for marker, key, want in ((out_dir / "_summary.json", "tool", "redact-local"),
                                  (private / "manifest.json", "out_dir", OUT_NAME)):
            try:
                if json.loads(marker.read_text(encoding="utf-8")).get(key) == want:
                    return
            except (OSError, ValueError, AttributeError):
                pass
    raise SafeError(
        f"The matter folder already has something named '{OUT_NAME}' that redact-local didn't create. "
        "redact-local writes its output there. Rename it, then rerun."
    )


def matter_paths(path: str | os.PathLike) -> tuple[Path, Path | None]:
    """(matter folder, scope) for an input path.

    The matter is the nearest folder, at or above the input, that already has a
    ``_redact`` folder; failing that, the input folder (or a file's folder). The
    scope is the file or subfolder to process, or None for the whole matter. So
    ``run X/emails`` after ``run X`` reuses X's names.txt and key and writes into
    ``X\\redacted``, rather than starting a new, empty matter inside the originals.
    """
    p = Path(path).expanduser()
    if not p.exists():
        raise SafeError("Input path not found.")
    p = p.resolve()
    start = p if p.is_dir() else p.parent
    for part in (start, *start.parents):
        if part.name == PRIVATE or is_output_dir(part):
            raise SafeError(
                "That path is inside redact-local's private or output folder. "
                "Point at the original matter folder instead."
            )
    matter = next((d for d in (start, *start.parents) if (d / PRIVATE).is_dir()), start)
    drafts = matter / DRAFTS
    if start == drafts or drafts in start.parents:
        raise SafeError(
            "That path is inside the matter's drafts folder, which is never read as input. "
            "Point at the original matter folder instead."
        )
    public = matter / PUBLIC
    if start == public or public in start.parents:
        raise SafeError(
            "That path is inside the matter's public folder, which is never read as input or redacted. "
            "To redact a document, move it out of that folder first."
        )
    return matter, (None if p == matter else p)


def _in_scope(source: str, scope_rel: Path | None) -> bool:
    if scope_rel is None:
        return True
    src = Path(source)
    return src == scope_rel or scope_rel in src.parents


def _walk(root: Path, out_dir: Path, drafts_dir: Path | None = None,
          public_dir: Path | None = None) -> tuple[list[Path], list[Path]]:
    """Files to read under ``root``. The output folder, and the matter's own ``_drafts`` and
    ``_public`` folders (those exact folders at the top of the matter, not a folder of the
    same name deeper in), are left out."""
    from redact_local.extract import SUPPORTED

    files, skipped = [], []
    for here, dirs, fnames in os.walk(root):
        dirs[:] = sorted(
            d for d in dirs
            if d != PRIVATE and not d.endswith(LEGACY_SUFFIX) and not d.startswith(".")
            and Path(here, d) not in (out_dir, drafts_dir, public_dir)
        )
        for fn in sorted(fnames):
            if fn.startswith(("~$", ".")) or fn.lower() in SKIP_FILES:
                continue
            p = Path(here) / fn
            (files if p.suffix.lower() in SUPPORTED else skipped).append(p)
    return files, skipped


def _display(part: str) -> str:
    return normalize_text(re.sub(r"_+", " ", part)).strip()


# Word breaks inside file names: "FakertonLetter", "Fakerton2", "2Fakerton".
_NAME_BREAK = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])")


def _analyze_name(engine, part: str):
    """Analyze a file or folder name, also trying it with camelCase and digit runs split.

    Spans found only in the split form are mapped back onto the original, so a
    name that is itself camelCase ("McDonald") still matches as written.
    """
    a = engine.analyze(part, is_name=True)
    cuts = [m.start() for m in _NAME_BREAK.finditer(part)]
    if not cuts:
        return a
    pieces, back, prev = [], [], 0
    for cut in cuts + [len(part)]:
        pieces.append(part[prev:cut])
        back.extend(range(prev, cut))
        if cut < len(part):
            pieces.append(" ")
            back.append(cut)
        prev = cut
    split = engine.analyze("".join(pieces), is_name=True)
    for sp in split.spans:
        start, end = back[sp.start], back[sp.end - 1] + 1
        if any(start < t.end and t.start < end for t in a.spans):
            continue
        sp.start, sp.end, sp.value = start, end, part[start:end]
        a.spans.append(sp)
    a.spans.sort(key=lambda sp: sp.start)
    return a


def _analyze_text(engine, text: str):
    """Analyze extracted text, and each attachment name an email lists the way a file name is.

    To the model "RobertFakename2024.docx" is one token, so a person known only to
    it (not to names.txt) would pass. Spans from the name are kept where nothing
    in the text analysis already covers them.
    """
    from redact_local.extract import ATTACHMENT_NAME_LINE

    a = engine.analyze(text)
    for m in ATTACHMENT_NAME_LINE.finditer(text):
        offset = m.start(1)
        for sp in _analyze_name(engine, m.group(1)).spans:
            start, end = sp.start + offset, sp.end + offset
            if any(start < t.end and t.start < end for t in a.spans):
                continue
            sp.start, sp.end = start, end
            a.spans.append(sp)
    a.spans.sort(key=lambda sp: sp.start)
    return a


_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _safe_name(name: str) -> str:
    name = _BAD_CHARS.sub("_", name).strip(" .")
    return (name or "file")[:150]


_ANON = None


def render(text: str, spans) -> str:
    """Replace spans with their placeholders using presidio-anonymizer."""
    if not spans:
        return text
    global _ANON
    from presidio_anonymizer import AnonymizerEngine
    from presidio_anonymizer.entities import OperatorConfig, RecognizerResult

    if _ANON is None:
        _ANON = AnonymizerEngine()
    results, ops = [], {}
    for i, s in enumerate(spans):
        key = f"SPAN{i}"
        results.append(RecognizerResult(entity_type=key, start=s.start, end=s.end, score=1.0))
        ops[key] = OperatorConfig("replace", {"new_value": f"[{s.placeholder}]"})
    return _ANON.anonymize(text=text, analyzer_results=results, operators=ops).text


def _link_people(registry: Registry, spans) -> None:
    """Give "Quentin" the same placeholder as "Quentin Fakerton" when that's the only match."""
    by_token: dict[str, set[str]] = {}
    idents = {s.ident for s in spans if s.category == "PERSON"}
    idents |= {i for i in registry.by_ident if i.startswith("PERSON|")}
    for ident in idents:
        toks = ident.split("|", 1)[1].split()
        if len(toks) >= 2:
            for t in {toks[0], toks[-1]}:
                by_token.setdefault(t, set()).add(ident)
    for ident in idents:
        toks = ident.split("|", 1)[1].split()
        if len(toks) == 1 and not registry.known(ident):
            matches = by_token.get(toks[0], set())
            if len(matches) == 1:
                registry.link(ident, next(iter(matches)))


def _suggest_people(results: list[FileResult], ordinary: set[str] = frozenset()) -> list[names.Suggestion]:
    """One suggestion per person the model found (not names.txt), after placeholders are set.

    Mentions that share a placeholder are one person ("Quentin" linked to "Quentin
    Fakerton"); the suggestion uses the fullest, most frequent spelling. Form labels and
    code identifiers aren't suggested (see names.clean_suggestion); they stay redacted.
    """
    groups: dict[str, tuple[Counter, set, list]] = {}
    for fr in results:
        for a in [*fr.name_analyses, *([fr.analysis] if fr.analysis else [])]:
            for s in a.spans:
                if s.category != "PERSON" or s.detector.startswith("names.txt") or not s.placeholder:
                    continue
                value = names.clean_suggestion(a.text[s.start:s.end], ordinary)
                forms, files, count = groups.setdefault(s.placeholder, (Counter(), set(), [0]))
                count[0] += 1
                files.add(fr.source)
                if value:
                    forms[value] += 1
    out = []
    for placeholder, (forms, files, count) in groups.items():
        if not forms:
            continue
        best = max(forms, key=lambda v: (len(v.split()) >= 2, forms[v], len(v)))
        out.append(names.Suggestion(best, placeholder, count[0], len(files)))
    out.sort(key=lambda s: (-s.mentions, s.name.casefold()))
    return out


LEFT_IN = "names.txt: left in"   # Kept.reason of a value an opt-in run leaves in the output


def _analyses(fr: FileResult) -> list:
    return [*fr.name_analyses, *([fr.analysis] if fr.analysis else [])]


def _found_values(results: list[FileResult], ordinary: set[str] = frozenset()) -> list[names.Suggestion]:
    """Opt-in profiles: one entry per placeholder for everything the detectors found
    (people and identifiers; not names.txt matches), after placeholders are set.

    Nothing is filtered out: a value that isn't listed could never be left in, and one
    that is left in must have been shown. A person is written as ``clean_suggestion``
    cleans it where that leaves something.
    """
    groups: dict[str, tuple[Counter, set, list, str]] = {}
    for fr in results:
        for a in _analyses(fr):
            for s in a.spans:
                if s.detector.startswith(("names.txt", WITHHELD)) or not s.placeholder:
                    continue
                raw = a.text[s.start:s.end]
                value = names.clean_suggestion(raw, ordinary) if s.category == "PERSON" else ""
                value = value or " ".join(re.sub(r"=>|[|#]", " ", raw).split())
                forms, files, count, _cat = groups.setdefault(s.placeholder, (Counter(), set(), [0], s.category))
                count[0] += 1
                files.add(fr.source)
                if value:
                    forms[value] += 1
    out = []
    for placeholder, (forms, files, count, category) in groups.items():
        best = max(forms, key=lambda v: (len(v.split()) >= 2, forms[v], len(v))) if forms else "(see review.html)"
        out.append(names.Suggestion(best, placeholder, count[0], len(files), category))
    out.sort(key=lambda s: (-s.mentions, s.name.casefold()))
    return out


def _apply_opt_in(results: list[FileResult], left_in: set[str]) -> tuple[int, int]:
    """Opt-in profiles: take the spans whose placeholder is in ``left_in`` out of the
    redactions and record them as kept. Returns (occurrences, distinct values).

    A names.txt match is never left in: its line is active.
    """
    from redact_local.detect import Kept

    count, distinct = 0, set()
    for fr in results:
        for a in _analyses(fr):
            stay = []
            for s in a.spans:
                if s.placeholder in left_in and not s.detector.startswith("names.txt"):
                    a.kept.append(Kept(s.start, s.end, a.text[s.start:s.end], s.category, LEFT_IN, s.detector))
                    count += 1
                    fr.left_in += 1
                    distinct.add(s.placeholder)
                else:
                    stay.append(s)
            a.spans = stay
    return count, len(distinct)


# Identifier categories whose every copy is redacted once one copy is. Not the model's PLACE,
# ORG, DATE and GROUP guesses: short, common words that would go everywhere.
_SPREAD = frozenset({"EMAIL", "PHONE", "HANDLE", "SSN", "DRIVER-LICENSE", "CARD", "IBAN", "IP",
                     "ADDRESS", "DOB", "TICKET", "VIN", "PLATE"})
KNOWN_COPY = "known value (another copy)"   # Span.detector of a copy _redact_known_identifiers adds


def _identifier_regex(value: str, category: str) -> re.Pattern | None:
    v = value.strip()
    if category == "EMAIL":
        return re.compile(rf"(?<![\w.+-]){re.escape(v)}(?![\w-]|\.\w)", re.I) if "@" in v else None
    if category == "HANDLE":
        # Only with its @: a bare handle can be an ordinary word.
        bare = v.lstrip("@＠")
        return re.compile(rf"(?<![\w@＠])[@＠]{re.escape(bare)}(?![\w@＠])", re.I) if len(bare) >= 3 else None
    return patterns.known_value_regex(v, category, min_chars=5)


def _redact_known_identifiers(results: list[FileResult], registry: Registry, names_file: names.NamesFile,
                              left_in: set[str]) -> int:
    """Redact every copy of an identifier this run redacts somewhere, as the same placeholder.

    The detectors decide copy by copy, so a copy written differently ("1234 fakewood ave ne"
    beside "1234 Fakewood Ave NE") could stay in the output, and an identifier line in
    names.txt builds no matcher of its own. Each spelling in the key, and each form on an
    active identifier line, is looked for whole, in any case and with any punctuation between
    its words. A copy that overlaps a redaction, a keep-list term, a protected citation or a
    value left in is not touched. Returns the number of copies added."""
    from redact_local.detect import Span

    phs = {s.placeholder for fr in results for a in _analyses(fr) for s in a.spans
           if s.placeholder and names.is_identifier(s.placeholder)}
    phs |= {ph for ph in names_file.identifier_forms if ph in registry.rows}
    matchers = []
    for ph in sorted(phs - left_in):
        cat = registry.category.get(ph, "")
        if cat not in _SPREAD:
            continue
        forms = {*registry.rows.get(ph, {}), *names_file.identifier_forms.get(ph, [])}
        for form in sorted(forms, key=len, reverse=True):
            rx = _identifier_regex(form, cat)
            if rx is not None:
                matchers.append((rx, ph, cat))
    added = 0
    for fr in results:
        if fr.analysis is None:          # failed: no output to redact
            continue
        for a in _analyses(fr):
            # Blocks any overlap: a redaction, a protected citation, a value left in, an
            # official's details. A keep-list term blocks only a copy it covers whole, as it
            # does for the detectors ("NE" on the keep list doesn't save "1234 Fakewood Ave NE").
            # The model's guesses this profile doesn't redact block nothing.
            taken = [(s.start, s.end) for s in a.spans] + [(p[0], p[1]) for p in a.protected]
            taken += [(k.start, k.end) for k in a.kept if not k.reason.startswith(("policy", "keep list"))]
            covers = [(h[0], h[1]) for h in a.keep_hits]
            covers += [(k.start, k.end) for k in a.kept if k.reason.startswith("keep list")]
            new = []
            for rx, ph, cat in matchers:
                for m in rx.finditer(a.text):
                    s0, s1 = m.span()
                    if any(s0 < t1 and t0 < s1 for t0, t1 in taken) or any(c0 <= s0 and s1 <= c1 for c0, c1 in covers):
                        continue
                    taken.append((s0, s1))
                    new.append(Span(s0, s1, cat, KNOWN_COPY, f"KNOWN|{ph}", value=m.group(0), placeholder=ph))
            if new:
                def hit(x0, x1):
                    return any(x0 < s.end and s.start < x1 for s in new)
                a.spans = sorted([*a.spans, *new], key=lambda s: s.start)
                a.misses = [x for x in a.misses if not hit(x[0], x[1])]
                a.kept = [k for k in a.kept if not (k.reason.startswith("policy") and hit(k.start, k.end))]
                added += len(new)
    return added



# "[ADDRESS-3]CHENEYWA99004": OCR ran the city, state and ZIP onto the street, and the street
# alone was redacted (a names.txt form, or a detector that stops at the street). Only a city,
# state and ZIP run together with no spaces, right after the address or after one space or
# comma, is taken: that shape is not an ordinary word.
_RUNON_CITY_STATE_ZIP = re.compile(rf"[ ,]?[A-Z]{{3,25}}?{patterns._STATE2}\d{{5}}(?:-\d{{4}})?(?![\dA-Za-z])")


def _extend_address_runons(results: list[FileResult]) -> int:
    """Stretch each redacted address over a city, state and ZIP run onto its end. Returns how
    many were stretched."""
    import dataclasses

    stretched = 0
    for fr in results:
        if fr.analysis is None:
            continue
        for a in _analyses(fr):
            if not any(s.category == "ADDRESS" for s in a.spans):
                continue
            blocked = [(s.start, s.end) for s in a.spans] + [(q[0], q[1]) for q in a.protected]
            blocked += [(k.start, k.end) for k in a.kept]
            spans = []
            for s in a.spans:
                m = _RUNON_CITY_STATE_ZIP.match(a.text, s.end) if s.category == "ADDRESS" and s.placeholder else None
                if m and not any(m.start() < b1 and b0 < m.end() for b0, b1 in blocked if (b0, b1) != (s.start, s.end)):
                    s = dataclasses.replace(s, end=m.end(), value=a.text[s.start:m.end()])
                    blocked.append((m.start(), m.end()))
                    stretched += 1
                spans.append(s)
            if stretched:
                a.misses = [x for x in a.misses if not any(x[0] < s.end and s.start < x[1] for s in spans
                                                           if s.category == "ADDRESS")]
            a.spans = spans
    return stretched


# ── Pages blanked whole ────────────────────────────────────────────────────
#
# A scanned driver licence or ID card is a page of identifiers: name, address, date of birth,
# licence number, height, eye colour, often OCR-garbled past every detector. It adds nothing a
# reader of the output needs, so the whole page becomes one placeholder. names.txt can blank
# any other page ("PAGES 6-7: Loan docs").

WITHHELD = "page:"                       # Span.detector prefix of a blanked page
ID_PAGE_PH = "WITHHELD-PAGE-ID"          # an identity document found by its look
LISTED_PAGE_PH = "WITHHELD-PAGE"         # a page named on a names.txt PAGES line
_PAGE_MARK = re.compile(r"^--- page (\d+) ---[ \t]*$", re.M)
_ID_TITLE = re.compile(r"(?i)driver'?s?[\s_]*licen[cs]e|identification[\s_]*card|\bID[\s_]*card\b|\bpassport\b")
_ID_FIELDS = [re.compile(p, re.I) for p in (
    r"d[o0]b", r"\bexp(?:ires|iration)?\b", r"\biss(?:ued)?\b", r"\bsex\b", r"\bhgt\b|\bheight\b",
    r"\bwgt\b|\bweight\b", r"\beyes\b", r"\bclass\b", r"\brestrictions?\b", r"\bendorsements?\b", r"date of birth",
)]
_ID_PAGE_MAX = 1500                      # letters and digits: an ID card is short; a form that mentions one isn't


def looks_like_id_card(text: str) -> bool:
    """A short page with an identity-document title and several of its field labels."""
    if len(re.findall(r"[^\W_]", text)) > _ID_PAGE_MAX or not _ID_TITLE.search(text):
        return False
    return sum(1 for rx in _ID_FIELDS if rx.search(text)) >= 3


def _page_bodies(text: str, kind: str) -> list[tuple[int, int, int]]:
    """(page number, start, end) of each page's text, without its "--- page N ---" line."""
    marks = list(_PAGE_MARK.finditer(text))
    if not marks:
        return [(1, 0, len(text))] if kind == "image" and text.strip() else []
    out = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        start = m.end() + (1 if text[m.end():m.end() + 1] == "\n" else 0)
        out.append((int(m.group(1)), start, end))
    return out


def _withhold_pages(fr: FileResult, names_file: names.NamesFile, profile) -> None:
    """Replace whole pages with one placeholder: identity documents (profile
    ``withhold_id_pages``) and the pages a names.txt PAGES line names."""
    from redact_local.detect import Span

    a, ex = fr.analysis, fr.extracted
    listed: set[int] | None = set()
    src = fr.source.replace("\\", "/").casefold()
    for frag, pages in names_file.withhold_pages:
        if frag in src:
            if pages is None:
                listed = None
                break
            listed |= pages
    blanks = []
    for no, s0, s1 in _page_bodies(a.text, ex.kind):
        body = a.text[s0:s1]
        if not body.strip():
            continue
        while s1 > s0 and a.text[s1 - 1] in "\n\r \t":
            s1 -= 1
        if listed is None or no in listed:
            blanks.append((s0, s1, LISTED_PAGE_PH, "page: names.txt PAGES line"))
        elif getattr(profile, "withhold_id_pages", True) and looks_like_id_card(body):
            blanks.append((s0, s1, ID_PAGE_PH, "page: identity document"))
    if not blanks:
        return

    def inside(x0: int, x1: int) -> bool:
        return any(b0 <= x0 and x1 <= b1 for b0, b1, _p, _d in blanks)

    a.spans = [s for s in a.spans if not inside(s.start, s.end)]
    a.kept = [k for k in a.kept if not inside(k.start, k.end)]
    a.keep_hits = [h for h in a.keep_hits if not inside(h[0], h[1])]
    a.protected = [p for p in a.protected if not inside(p[0], p[1])]
    a.misses = [m for m in a.misses if not inside(m[0], m[1])]
    for b0, b1, ph, det in blanks:
        a.spans.append(Span(b0, b1, "WITHHELD-PAGE", det, f"PAGE|{ph}", value="", placeholder=ph))
    a.spans.sort(key=lambda s: s.start)
    fr.withheld_pages = len(blanks)


CACHE = "cache"   # <matter>\_redact\cache\: extracted text and OCR layout per original, by content hash


def _extractor_fingerprint() -> str:
    """Changes whenever the code that turns a file into text changes, or the OCR models do:
    a cached extraction from older code is not reused."""
    import hashlib

    from redact_local import docxml, extract as ex, textnorm

    h = hashlib.sha256(__version__.encode())
    for mod in (ex, textnorm, docxml):
        try:
            h.update(Path(mod.__file__).read_bytes())
        except OSError:
            h.update(b"?")
    cyr = ex.cyrillic_model_path()
    h.update(str(cyr.name if cyr else "").encode())
    return h.hexdigest()[:16]


def _extract_cached(p: Path, cache_dir: Path, fingerprint: str, used: set[str]):
    """``extract(p)``, reusing the last result for an unchanged file.

    OCR of scanned pages is most of a run's time, and a rerun after a names.txt edit reads
    the same originals. The cache holds what extract returns (text, OCR layout), in the
    matter's private folder, keyed by the file's bytes and the extractor's fingerprint."""
    import hashlib
    import pickle

    from redact_local.extract import extract

    try:
        key = hashlib.sha256(fingerprint.encode() + p.read_bytes()).hexdigest()
    except OSError:
        return extract(p)
    used.add(key)
    path = cache_dir / f"{key}.pkl"
    if path.is_file():
        try:
            with path.open("rb") as fh:
                ex = pickle.load(fh)
            ex.notes = list(ex.notes)
            return ex
        except Exception:   # damaged or from another Python: read the file again
            log.warning("cached extraction unreadable; reading the file again")
    ex = extract(p)
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with tmp.open("wb") as fh:
            pickle.dump(ex, fh, protocol=pickle.HIGHEST_PROTOCOL)
        tmp.replace(path)
    except Exception:
        log.warning("could not cache an extraction (the run goes on)")
    return ex


def _prune_cache(cache_dir: Path, used: set[str]) -> None:
    """After a whole-matter run: drop cached extractions of files no longer in the matter."""
    if not cache_dir.is_dir():
        return
    for f in cache_dir.glob("*.pkl"):
        if f.stem not in used:
            try:
                f.unlink()
            except OSError:
                pass


def _open_log(private: Path) -> tuple[Path, logging.Handler]:
    path = private / "run.log"
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger("redact_local")
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    root.propagate = False
    return path, handler


def run(
    path: str | os.PathLike, profile_name: str = "client", config: str | os.PathLike | None = None,
    suggest_names: bool = False, convert: bool = False, copies: bool = True, use_cache: bool = True,
) -> RunResult:
    """Redact a matter. People the scan finds are added to names.txt, commented out,
    while names.txt is still the blank template, or always with ``suggest_names``.

    An opt-in profile lists every value found, on every run, and leaves in the ones whose
    line the user has seen and left commented out. ``convert`` switches a matter whose
    names.txt was written before opt-in."""
    matter, scope = matter_paths(path)
    private = matter / PRIVATE
    private.mkdir(exist_ok=True)
    out_dir = matter / OUT_NAME
    _check_out_dir(out_dir, private)
    log_path, handler = _open_log(private)
    try:
        result = _run(matter, scope, private, out_dir, log_path, profile_name, config, suggest_names, convert,
                      copies, use_cache)
        legacy = legacy_out_dir(matter)
        result.legacy_out = legacy if legacy.is_dir() else None
        drafts = matter / DRAFTS
        result.drafts_dir = drafts if drafts.is_dir() else None
        public = matter / PUBLIC
        result.public_dir = public if public.is_dir() else None
        return result
    finally:
        logging.getLogger("redact_local").removeHandler(handler)
        handler.close()


def _run(matter, scope, private, out_dir, log_path, profile_name, config, suggest_names=False, convert=False,
         make_copies=True, use_cache=True) -> RunResult:
    from redact_local.detect import Engine
    from redact_local.extract import extract

    cfg = config_dir(config)
    profile = load_profile(profile_name, cfg)
    log.info("run started: profile=%s model=%s", profile.name, profile.spacy_model)

    names_path = private / "names.txt"
    names_created = not names_path.exists()
    if names_created:
        names.write_template(names_path)
    # Only touch names.txt unasked while nobody has edited it.
    suggest = suggest_names or names.is_untouched_template(names_path)
    # A new matter in a folder named by date and matter ("26.03.14ExampleLease"): the first
    # word is taken as the client's surname, so the one person sure to be in every file is
    # redacted from the first run, however the documents spell or case the name.
    client_seeded = False
    if names_created and profile.seed_client_from_folder:
        from redact_local import detect

        surname = names.folder_surname(matter.name)
        english = detect.english_words(detect._analyzer(profile.spacy_model), profile.spacy_model)
        if surname and surname.lower() not in english and surname.lower() not in load_common_words(cfg):
            names.seed_client(names_path, surname)
            client_seeded = True
    registry = Registry(private / "key.csv")
    names_file = names.parse(names_path, existing=registry.primary)

    # Opt-in: which commented-out lines the user has seen. A matter that was run before
    # opt-in (a key, a names.txt, no state file) stays all-redacted until --convert: its
    # commented lines were left that way when that meant "stays redacted".
    opt_in, legacy_names, pending = profile.opt_in, False, set()
    names_hash = names.file_hash(names_path)
    if opt_in:
        state = names.load_state(names_path)
        if state is None and (private / "key.csv").is_file() and not names.is_untouched_template(names_path):
            if convert:
                state = names.NamesState(unreadable=True)
            else:
                opt_in, legacy_names = False, True
        stored_hash = state.sha256 if state is not None else ""
        if opt_in:
            if state is None:
                pending = set()                               # a new matter: nothing listed yet
            elif state.unreadable:
                pending = set(names_file.listed_commented)    # can't tell what was seen: none of it
            elif names.user_saved(names_path, state):
                pending = set()
            else:
                pending = set(state.pending)
    keep_terms = load_keep_terms(profile, cfg, private)
    # names.txt lines marked "=> KEEP" (not a person) join this matter's keep list.
    seen = {normalize_term(t) for t in keep_terms}
    for term in names_file.keep:
        if normalize_term(term) not in seen:
            seen.add(normalize_term(term))
            keep_terms.append(term)
    engine = Engine(profile, keep_terms, load_common_words(cfg), names_file)

    scope_rel = scope.relative_to(matter) if scope is not None else None
    if scope is not None and scope.is_file():
        from redact_local.extract import SUPPORTED

        if scope.suffix.lower() not in SUPPORTED:
            raise SafeError("Unsupported file type.")
        files, skipped = [scope], []
    else:
        files, skipped = _walk(scope or matter, out_dir, matter / DRAFTS, matter / PUBLIC)

    # Pass 1: extract and detect. Extraction (OCR) is cached by file content.
    results: list[FileResult] = []
    cache_dir, fingerprint, cache_used = private / CACHE, _extractor_fingerprint(), set()
    for p in files:
        rel = p.relative_to(matter)
        fr = FileResult(source=str(rel), path=p)
        fr.name_parts = [_display(part) for part in rel.parent.parts] + [_display(rel.stem)]
        fr.name_analyses = [_analyze_name(engine, part) for part in fr.name_parts]
        try:
            fr.extracted = _extract_cached(p, cache_dir, fingerprint, cache_used) if use_cache else extract(p)
            fr.analysis = _analyze_text(engine, fr.extracted.text)
            _withhold_pages(fr, names_file, profile)
        except SafeError as exc:
            fr.error = str(exc)
            log.warning("file failed: %s: %s", rel, exc)
        except Exception as exc:  # keep going; details only in the private log
            fr.error = f"{type(exc).__name__} (details in run.log)"
            log.exception("file failed: %s", rel)
        results.append(fr)

    if use_cache and scope is None:
        _prune_cache(cache_dir, cache_used)

    # Pass 2: placeholders, consistent across files and with earlier runs.
    all_spans = [s for fr in results for a in ([*fr.name_analyses, fr.analysis] if fr.analysis else fr.name_analyses) for s in a.spans]
    _link_people(registry, all_spans)
    for fr in results:
        for a in [*fr.name_analyses, *([fr.analysis] if fr.analysis else [])]:
            for s in a.spans:
                if s.detector.startswith(WITHHELD):
                    continue      # a blanked page: its placeholder is fixed and nothing goes in the key
                s.placeholder = registry.assign(s.ident, s.category, a.text[s.start:s.end], fixed=s.fixed, primary=s.primary)

    # People the model found, written into names.txt commented out for the user to confirm.
    # names.txt was parsed above, so this doesn't change what this run redacts.
    suggested, suggest_failed = 0, False
    left_in = (0, 0)
    leave: set[str] = set()
    if opt_in:
        # Everything found is listed, so every value is the user's to decide. What this run
        # adds is pending: redacted until the user saves names.txt.
        found = _found_values(results, engine.english | engine.common)
        leave = names_file.listed_commented - pending - names_file.selected
        left_in = _apply_opt_in(results, leave)
        pending &= names_file.listed_commented
        try:
            if names.file_hash(names_path) != names_hash:
                # The user saved names.txt while this run worked. Add nothing (they haven't
                # seen it) and keep the recorded hash, so the next run sees their save.
                names.save_state(names_path, pending, leave, sha256=stored_hash)
            else:
                added = names.append_found(names_path, found, profile.name, identifiers_active=profile.identifiers_redacted)
                suggested = len(added)
                pending |= set(added)
                names.save_state(names_path, pending, leave)
        except (OSError, UnicodeDecodeError):
            suggest_failed = True
            log.exception("could not list found values in names.txt")
    elif suggest:
        try:
            suggested = names.append_suggestions(names_path, _suggest_people(results, engine.english | engine.common), profile.name)
        except (OSError, UnicodeDecodeError):
            suggest_failed = True
            log.exception("could not add suggestions to names.txt")

    # Every other copy of an identifier redacted somewhere, in any file and any case. After
    # the values left in are taken out, so none of those is spread.
    known_copies = _redact_known_identifiers(results, registry, names_file, leave)
    log.info("addresses stretched over a run-on city, state and ZIP: %d", _extend_address_runons(results))

    # Pass 3: write outputs. key.csv and the manifest are saved even if this
    # pass fails partway, so restore works and the next run can clean up.
    out_dir.mkdir(exist_ok=True)
    manifest_path = private / "manifest.json"
    manifest: dict[str, str] = {}
    copies_dir = private / COPIES
    copies_made: dict[str, str] = {}     # source -> redacted copy, relative to copies_dir
    copies_base = copies_dir            # where the last run's copies are (see below)
    publish_names: dict[str, list[str]] = {}   # source -> name parts for publish (see publish.py)
    if manifest_path.is_file():
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            # A manifest without "out_dir" lists outputs in the old "- redacted" folder,
            # which this run doesn't touch.
            if data.get("out_dir") == OUT_NAME:
                manifest = data.get("outputs", {})
                copies_made = data.get("copies", {})
                # Copies made before they moved to _redact\copies sit in the output folder.
                copies_base = copies_dir if data.get("copies_dir") == COPIES else out_dir
                publish_names = data.get("publish_names", {})
        except (ValueError, AttributeError):
            manifest = {}
    stale_left = 0
    try:
        # Remove this scope's previous outputs: a rerun may name them differently
        # (a name newly added to names.txt), and the old name must not linger.
        for table, base_dir in ((manifest, out_dir), (copies_made, copies_base)):
            out_root = base_dir.resolve()
            for source, rel in list(table.items()):
                if not _in_scope(source, scope_rel):
                    continue
                target = (base_dir / rel).resolve()
                try:
                    if target.is_file() and out_root in target.parents:
                        target.unlink()
                    del table[source]
                    publish_names.pop(source, None)
                except OSError:
                    stale_left += 1
                    log.exception("could not remove an earlier output: %s", rel)
        _prune_empty_dirs(out_dir)
        if copies_dir.is_dir():
            _prune_empty_dirs(copies_dir)

        used = {v.casefold() for v in manifest.values()}
        for fr in results:
            if fr.analysis is None:
                continue
            parts = [_safe_name(render(a.text, a.spans)) for a in fr.name_analyses]
            ext = fr.path.suffix.lower().lstrip(".")
            base = Path(*parts[:-1]) if len(parts) > 1 else Path()
            candidate = base / f"{parts[-1]}.{ext}.txt"
            n = 2
            while str(candidate).casefold() in used:
                candidate = base / f"{parts[-1]} ({n}).{ext}.txt"
                n += 1
            try:
                body = render(fr.analysis.text, fr.analysis.spans)
                target = out_dir / candidate
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(_header(profile.name, fr) + body.rstrip() + "\n", encoding="utf-8")
            except OSError:
                fr.error = "The output file could not be written (details in run.log)."
                log.exception("could not write output for %s", fr.source)
                continue
            used.add(str(candidate).casefold())
            fr.output = str(candidate)
            manifest[fr.source] = fr.output
            publish_names[fr.source] = _publish_parts(fr, parts)
            kind = copies.FORMATS.get(fr.path.suffix.lower())
            if make_copies and kind in profile.copies and fr.error is None:
                copy_rel = Path(str(candidate)[: -len(".txt")])
                (copies_dir / copy_rel).parent.mkdir(parents=True, exist_ok=True)
                fr.copy = copies.make_copy(fr.path, copies_dir / copy_rel, fr.extracted, fr.analysis,
                                           engine.english | engine.common, copies.Trust.from_profile(profile))
                if fr.copy.status == "written":
                    copies_made[fr.source] = str(copy_rel)
    finally:
        registry.save()
        manifest_path.write_text(json.dumps({
            "out_dir": OUT_NAME, "outputs": manifest, "copies_dir": COPIES, "copies": copies_made,
            "publish_names": publish_names,
            # Occurrences left in on purpose (opt-in), per source: publish names those files
            # "(partly redacted)". Counts only.
            "left_in": {fr.source: fr.left_in for fr in results if fr.left_in and fr.source in manifest},
            # names.txt as this run left it: publish refuses if it has changed since.
            "names_sha256": names.file_hash(names_path), "build": build(),
        }, indent=1), encoding="utf-8")

    blocked = netguard.attempts()
    for a in blocked:
        log.error("network attempt blocked: module=%s via=%s call=%s target=%s", a["module"], a["via"], a["call"], a["target"])
    summary = _summary(profile, results, skipped, registry, blocked)
    summary["redactions"]["other_copies"] = known_copies
    summary["stale_outputs_not_removed"] = stale_left
    summary["copies"] = _copies_summary(results, make_copies)
    summary["names_txt"] = {
        "entries": len(names_file.entries), "suggestions_added": suggested,
        # Opt-in runs: values left in because their line is commented out, and listed values
        # still redacted until the user saves names.txt. Counts only.
        "opt_in": opt_in, "predates_opt_in": legacy_names,
        "left_in": {"occurrences": left_in[0], "values": left_in[1]}, "pending": len(pending),
    }
    summary_path = out_dir / "_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    review_path = private / "review.html"
    review.write(
        review_path, matter=matter, out_dir=out_dir, profile=profile, files=results,
        skipped=[str(p.relative_to(matter)) for p in skipped],
        names_info={"entries": len(names_file.entries), "created": names_created, "bad_lines": names_file.bad_lines,
                    "suggested": suggested, "opt_in": opt_in, "predates_opt_in": legacy_names,
                    "pending": len(pending)},
        keep_count=len(keep_terms),
        totals={
            "files": summary["files"]["processed"], "skipped": summary["files"]["skipped"],
            "failed": summary["files"]["failed"], "attachments_failed": summary["files"]["attachments_failed"],
            "redactions": summary["redactions"]["total"],
            "distinct": summary["redactions"]["distinct_values"], "misses": summary["possible_misses"],
            "blocked": len(blocked),
        },
    )
    log.info("run finished: %s", json.dumps(summary["files"]))
    return RunResult(
        matter=matter, out_dir=out_dir, private=private, review=review_path, summary_path=summary_path,
        log_path=log_path, profile=profile.name, model=profile.spacy_model, summary=summary,
        names_created=names_created,
        blocked=[{"module": a["module"], "call": a["call"]} for a in blocked],
        names_suggested=suggested, names_suggest_failed=suggest_failed,
        opt_in=opt_in, legacy_names=legacy_names, left_in=left_in, pending=len(pending),
        client_seeded=client_seeded, copies=make_copies,
    )


def _publish_parts(fr: FileResult, rendered: list[str]) -> list[str]:
    """Folder and file-name parts for ``publish``: each part as the original has it, unless
    the part itself held a redacted value, in which case its redacted form."""
    rel = Path(fr.source)
    original = [*rel.parent.parts, rel.stem]
    return [r if a.spans else o for o, r, a in zip(original, rendered, fr.name_analyses)]


def _copies_summary(results: list[FileResult], made: bool) -> dict:
    """Counts only."""
    done = [fr.copy for fr in results if fr.copy is not None]
    written = [c for c in done if c.status == "written"]
    by_type = Counter(copies.FORMATS[fr.path.suffix.lower()] for fr in results
                      if fr.copy is not None and fr.copy.status == "written")
    reasons = Counter(c.withheld_kind for c in done if c.status == "withheld")
    return {
        "enabled": made,
        "written": len(written),
        # Why copies were withheld: OCR confidence too low on a scanned page or image, ink OCR
        # didn't read (handwriting, a signature, a photo), or a value still readable after boxing.
        "withheld_low_confidence": reasons.get("low-confidence", 0),
        "withheld_unread_ink": reasons.get("unread-ink", 0),
        "withheld_readable": reasons.get("readable", 0),
        "by_type": dict(sorted(by_type.items())),
        "withheld": sum(1 for c in done if c.status == "withheld"),
        "not_made": sum(1 for c in done if c.status == "not made"),
        "failed": sum(1 for c in done if c.status == "failed"),
        "values_replaced": sum(c.replaced for c in written),
        "boxes": sum(c.boxes for c in written),
        "pictures": sum(c.pictures for c in written),
        "pictures_boxed": sum(c.pictures_boxed for c in written),
        "metadata_fields_cleared": sum(c.metadata for c in written),
    }


def _header(profile: str, fr: FileResult) -> str:
    ex = fr.extracted
    how = ex.kind
    if ex.kind == "pdf":
        how += f", {ex.pages} page(s)" + (f", {ex.ocr_pages} OCR'd" if ex.ocr_pages else "")
    elif ex.kind == "image":
        how += ", OCR"
    elif ex.kind == "docx" and ex.ocr_regions:
        how += f", {ex.ocr_regions} picture(s) OCR'd"
    return f"[redact-local {build()} | profile: {profile} | source: {how} | {len(fr.analysis.spans)} redaction(s)]\n\n"


def _prune_empty_dirs(root: Path) -> None:
    """Remove empty folders under ``root``. One that another program is holding (a sync
    client right after its files were deleted, an open Explorer window) is left for the
    next run: an empty folder is harmless, and failing here would stop the run after the
    earlier outputs were removed and before the new ones are written."""
    for dirpath, _dirs, _files in os.walk(root, topdown=False):
        p = Path(dirpath)
        try:
            if p != root and not any(p.iterdir()):
                p.rmdir()
        except OSError:
            log.warning("could not remove an empty output folder; left for the next run")


def _summary(profile, results: list[FileResult], skipped, registry: Registry, blocked) -> dict:
    """Counts only. This file sits in the output folder, which Claude reads."""
    ok = [fr for fr in results if fr.analysis is not None and fr.error is None]
    by_type = Counter(fr.extracted.kind for fr in ok)
    by_cat: Counter = Counter()
    distinct = set()
    keep_hits = kept = protected = misses = 0
    miss_levels: Counter = Counter({level: 0 for level in ("likely", "check", "low")})
    for fr in ok:
        for a in [*fr.name_analyses, fr.analysis]:
            for s in a.spans:
                by_cat["NAMES.TXT" if s.category == "NAME" else s.category] += 1
                distinct.add(s.placeholder)
            keep_hits += len(a.keep_hits)
            kept += sum(1 for k in a.kept if not k.reason.startswith("policy") and k.reason != LEFT_IN)
            protected += len(a.protected)
            misses += len(a.misses)
            miss_levels.update(m[4] for m in a.misses)
    return {
        "tool": "redact-local",
        "version": __version__,
        "build": build(),
        "profile": profile.name,
        "spacy_model": profile.spacy_model,
        "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        # A new id every run, so check's fingerprint of the output folder (which publish
        # compares) changes with every rerun, even one that writes the same files.
        "run_id": uuid.uuid4().hex,
        "files": {
            "processed": len(ok),
            "by_type": dict(sorted(by_type.items())),
            "skipped": len(skipped),
            "failed": len(results) - len(ok),
            # Files attached to a PDF (read, or failed) and attachments not opened by design
            # (an unsupported type, or attached to an email).
            "attachments_read": sum(fr.extracted.attachments for fr in ok),
            "attachments_failed": sum(fr.extracted.attachments_failed for fr in ok),
            "attachments_not_processed": sum(fr.extracted.attachments_skipped for fr in ok),
            # Pictures inside Word files that couldn't be opened: their text is not in the output.
            "pictures_unread": sum(fr.extracted.images_unread for fr in ok),
            "pictures_unread_files": sum(1 for fr in ok if fr.extracted.images_unread),
        },
        "pages": {
            "pdf_pages": sum(fr.extracted.pages for fr in ok if fr.extracted.kind == "pdf"),
            "pdf_text_layer": sum(fr.extracted.text_pages for fr in ok),
            "pdf_ocr": sum(fr.extracted.ocr_pages for fr in ok if fr.extracted.kind == "pdf"),
            "embedded_images_ocr": sum(fr.extracted.ocr_regions for fr in ok),
            "images_ocr": sum(fr.extracted.images_ocr for fr in ok),
            # OCR lines re-read with the Cyrillic model; lines that look like misread Cyrillic
            # with no model installed, and the files they are in (names there may be missed).
            "cyrillic_lines": sum(fr.extracted.cyrillic_lines for fr in ok),
            "cyrillic_unread": sum(fr.extracted.cyrillic_unread for fr in ok),
            "cyrillic_unread_files": sum(1 for fr in ok if fr.extracted.cyrillic_unread),
        },
        "redactions": {
            "total": sum(by_cat.values()),
            "distinct_values": len(distinct),
            "by_category": dict(sorted(by_cat.items())),
        },
        "kept": {"keep_list_occurrences": keep_hits, "kept_by_rule": kept, "protected_citations": protected},
        "possible_misses": misses,
        # Pages blanked whole: identity documents, and pages named on a names.txt PAGES line.
        "withheld_pages": sum(fr.withheld_pages for fr in ok),
        "withheld_page_files": sum(1 for fr in ok if fr.withheld_pages),
        # likely: next to a redacted name, or on a header, name-field or signature line;
        # check: proper nouns, places/businesses the model named, long numbers; low: the rest.
        "possible_misses_by_level": dict(miss_levels),
        "network_attempts_blocked": len(blocked),
    }
