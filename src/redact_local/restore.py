"""Put real values back into a draft that was written with placeholders.

``redact-local restore <draft> --matter <folder>`` reads ``<folder>\\_redact\\key.csv``
and writes ``<draft stem> - restored<ext>`` next to the draft. If the draft is
inside an output folder (``<matter>\\redacted``, or an older ``<matter> - redacted``),
which Claude reads, the restored copy goes to ``<matter>\\_redact\\restored\\`` instead,
so real names never land where Claude looks.

With ``court=True`` it writes ``<draft stem> - court copy<ext>`` for filing instead:
names and the rest come back, but the categories in profiles.toml's [court_filing]
table are cut to their last four characters or withheld (by default Washington
GR 31(e)(1): SSNs and financial account numbers last four only, driver's license
numbers left out).

Supports .txt, .md and .docx drafts. Nothing is printed except counts and the
output path.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from redact_local.errors import SafeError
from redact_local.pipeline import LEGACY_SUFFIX, PRIVATE, is_output_dir
from redact_local.placeholders import PLACEHOLDER_RE, Registry

TEXT_EXT = {".txt", ".md", ".markdown"}


@dataclass
class RestoreResult:
    output: Path
    replaced: int
    distinct: int
    unknown: int
    masked: int = 0      # court copy: occurrences cut to their last four characters
    withheld: int = 0    # court copy: occurrences replaced by the withheld text


def mask_last4(value: str, mask: str = "X") -> str:
    """Every letter and digit except the last four becomes ``mask``; separators stay:
    ``219-44-6012`` -> ``XXX-XX-6012``. A value with four or fewer is masked entirely."""
    positions = [k for k, ch in enumerate(value) if ch.isalnum()]
    hide = set(positions[:-4]) if len(positions) > 4 else set(positions)
    return "".join(mask if k in hide else ch for k, ch in enumerate(value))


def find_key(matter: Path) -> Path:
    """Accept the matter folder, its _redact folder, or its output folder (new or old)."""
    matter = matter.expanduser().resolve()
    candidates = [matter / PRIVATE / "key.csv", matter / "key.csv"]
    if is_output_dir(matter) and not matter.name.endswith(LEGACY_SUFFIX):
        candidates.append(matter.parent / PRIVATE / "key.csv")
    if matter.name.endswith(LEGACY_SUFFIX):
        candidates.append(matter.parent / matter.name[: -len(LEGACY_SUFFIX)] / PRIVATE / "key.csv")
    for c in candidates:
        if c.is_file():
            return c
    raise SafeError("No key.csv found for that matter. Run 'redact-local run' on the matter folder first.")


def _new_stats(ignore=()) -> dict:
    return {"replaced": 0, "unknown": 0, "seen": set(), "hits": Counter(), "ignore": set(ignore)}


def _count(ph: str, known: bool, stats: dict) -> None:
    if known:
        stats["replaced"] += 1
        stats["seen"].add(ph)
        stats["hits"][ph] += 1
    elif ph not in stats["ignore"]:
        stats["unknown"] += 1


def _swap(text: str, mapping: dict[str, str], stats: dict) -> str:
    def repl(m: re.Match) -> str:
        ph = m.group(1)
        _count(ph, ph in mapping, stats)
        return mapping.get(ph, m.group(0))

    return PLACEHOLDER_RE.sub(repl, text)


def _output_path(draft: Path, key_path: Path, label: str = "restored") -> Path:
    name = f"{draft.stem} - {label}{draft.suffix}"
    if any(is_output_dir(p) for p in (draft.parent, *draft.parent.parents)):
        out = key_path.parent / "restored"
        out.mkdir(exist_ok=True)
        return out / name
    return draft.with_name(name)


def _set_text(el, text: str) -> None:
    """Set a ``w:t``. Word shows a line break or tab only as an element of its own."""
    from redact_local.docxml import T, w

    parts = re.split(r"([\n\t])", text)
    parent, at = el.getparent(), None
    for k, part in enumerate(parts):
        if k == 0:
            node = el
        else:
            if not part:
                continue
            node = el.makeelement({"\n": w("br"), "\t": w("tab")}.get(part, T), {})
            parent.insert(at + 1, node)
        if node.tag == T:
            node.text = part
            node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        at = parent.index(node)


def _restore_paragraph(p, mapping, stats) -> None:
    """Restore one paragraph. A placeholder split across runs goes, as its value, into the
    run it starts in (keeping that run's formatting); the rest of it is taken out of the
    runs after."""
    from redact_local.docxml import SDT, paragraph_pieces, w

    pieces = paragraph_pieces(p)
    raw = "".join(text for text, _el in pieces)
    owner = [el for text, el in pieces for _ch in text]
    edits = []
    for m in PLACEHOLDER_RE.finditer(raw):
        # A character with no text element of its own (a non-breaking hyphen) can't be edited.
        known = m.group(1) in mapping and None not in owner[m.start():m.end()]
        _count(m.group(1), known, stats)
        if known:
            edits.append((m.start(), m.end(), mapping[m.group(1)]))
    if not edits:
        return
    pos = 0
    for text, el in pieces:
        start, pos = pos, pos + len(text)
        new, k = [], start
        for a, b, value in edits:
            if b <= start or a >= pos:
                continue
            new.append(raw[k:max(a, k)])
            if a >= start:
                new.append(value)
            k = min(b, pos)
        if k == start and not new:
            continue
        new.append(raw[k:pos])
        for control in el.iterancestors(SDT):
            # A control bound to the document's properties is refilled from them when Word
            # opens the file, which would bring the placeholder back.
            for binding in control.findall(f"{w('sdtPr')}/{{*}}dataBinding"):
                binding.getparent().remove(binding)
        _set_text(el, "".join(new))


def _restore_docx(draft: Path, out: Path, mapping, stats) -> None:
    """Every part that holds text: the body, headers and footers of every kind, footnotes,
    endnotes and comments, with their tables, text boxes and content controls."""
    try:
        import docx
    except ImportError:
        raise SafeError("python-docx is not installed, so .docx drafts can't be restored.") from None
    from redact_local.docxml import FALLBACK, P, is_story
    from redact_local.extract import docx_root, store_root

    try:
        d = docx.Document(str(draft))
    except Exception:
        raise SafeError("The .docx draft could not be opened.") from None

    fallback_stats = _new_stats()
    for part in d.part.package.iter_parts():
        if not is_story(part.content_type):
            continue
        root = docx_root(part)
        for p in list(root.iter(P)):
            # Word keeps a second copy of a text box for old versions: restore it, count it once.
            copy = next(p.iterancestors(FALLBACK), None) is not None
            _restore_paragraph(p, mapping, fallback_stats if copy else stats)
        store_root(part)
    d.save(str(out))


def restore(draft: str | Path, matter: str | Path, court: bool = False, config=None) -> RestoreResult:
    """``court``: write a court copy, applying profiles.toml's [court_filing] rules
    (read from ``config``, default the repo's config folder)."""
    draft = Path(draft).expanduser()
    if not draft.is_file():
        raise SafeError("Draft file not found.")
    draft = draft.resolve()
    ext = draft.suffix.lower()
    if ext not in TEXT_EXT | {".docx"}:
        raise SafeError("restore supports .txt, .md and .docx drafts.")
    key_path = find_key(Path(matter))
    registry = Registry(key_path)
    mapping = registry.restore_map()
    masked, withheld, ignore = set(), set(), set()
    if court:
        from redact_local.config import config_dir, load_court_filing

        rules = load_court_filing(config_dir(config))
        for ph in list(mapping):
            category = registry.category.get(ph, "")
            if category in rules.withhold:
                mapping[ph] = rules.withheld_text
                withheld.add(ph)
            elif category in rules.last4:
                mapping[ph] = mask_last4(mapping[ph])
                masked.add(ph)
        # "[REDACTED]" looks like a placeholder; it is the withheld text, not one we missed.
        ignore = {m.group(1) for m in PLACEHOLDER_RE.finditer(rules.withheld_text)}
    out = _output_path(draft, key_path, "court copy" if court else "restored")
    stats = _new_stats(ignore)
    if ext == ".docx":
        _restore_docx(draft, out, mapping, stats)
    else:
        text = draft.read_text(encoding="utf-8-sig")
        out.write_text(_swap(text, mapping, stats), encoding="utf-8")
    return RestoreResult(out, stats["replaced"], len(stats["seen"]), stats["unknown"],
                         masked=sum(stats["hits"][ph] for ph in masked),
                         withheld=sum(stats["hits"][ph] for ph in withheld))
