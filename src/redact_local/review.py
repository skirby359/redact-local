"""The review sheet: ``_redact/review.html``.

This file holds original values. It is for the user's eyes only and is written
to the private folder. It loads nothing from the network (no scripts, fonts or
images; a Content-Security-Policy forbids any request).
"""

from __future__ import annotations

import html
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from redact_local import build

LEFT_IN = "names.txt: left in"   # pipeline.LEFT_IN (pipeline imports this module)

CSS = """
body{font:14px/1.45 system-ui,Segoe UI,sans-serif;margin:24px auto;max-width:1200px;padding:0 16px;color:#1d1d1f}
h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:28px 0 8px;border-bottom:1px solid #ddd;padding-bottom:4px}
.meta{color:#555;margin-bottom:12px}.warn{background:#fff4e5;border:1px solid #f0c36d;padding:10px 12px;border-radius:6px}
.how{background:#eef5ff;border:1px solid #b6d4fe;padding:10px 14px;border-radius:6px}
table{border-collapse:collapse;width:100%;margin:6px 0 10px}th,td{border:1px solid #ddd;padding:4px 8px;text-align:left;vertical-align:top}
th{background:#f5f5f7;font-weight:600}td.n{text-align:right;white-space:nowrap}code{background:#f2f2f2;padding:0 3px;border-radius:3px}
.ph{font-family:Consolas,monospace;white-space:nowrap}.small{color:#666;font-size:12px}summary{cursor:pointer;font-weight:600}
"""


def _e(s) -> str:
    return html.escape(str(s), quote=True)


def _where(files: set[str], limit: int = 4) -> str:
    items = sorted(files)
    shown = ", ".join(_e(f) for f in items[:limit])
    return shown + (f" <span class=small>+{len(items) - limit} more</span>" if len(items) > limit else "")


def _table(headers: list[str], rows: list[list[str]], numeric: set[int] = frozenset()) -> str:
    if not rows:
        return "<p class=small>None.</p>"
    out = ["<table><tr>" + "".join(f"<th>{_e(h)}</th>" for h in headers) + "</tr>"]
    for r in rows:
        out.append("<tr>" + "".join(f"<td class=n>{c}</td>" if i in numeric else f"<td>{c}</td>" for i, c in enumerate(r)) + "</tr>")
    out.append("</table>")
    return "\n".join(out)


_LEVEL_RANK = {"likely": 0, "check": 1, "low": 2}
LONG_NUMBER = "long number left in"      # the reason detect.Engine._misses gives a long number
# Focused review: where a possible-miss value goes on the sheet (miss_groups).
NEW, LOOK, ORDINARY, SEEN = "new_worth_reading", "worth_a_look", "probably_ordinary", "seen_before"


def miss_values(files: list) -> dict[str, dict]:
    """Every possible miss the run found, one entry per value (any case, any spacing): how
    often, where, its most worrying level with the reason that goes with it, whether it is a
    long number, and ``key``: ``ledger.miss_key`` of the value, the same function the
    manifest's ``miss_keys`` come from, which ``clear`` adds to the ledger's ``misses_seen``."""
    from redact_local import ledger

    misses = defaultdict(lambda: {"count": 0, "files": set(), "why": "", "value": "", "level": "low",
                                  "number": False, "key": ""})
    for f in files:
        if f.analysis is None:
            continue
        for a, where in [(f.analysis, f.source)] + [(na, f"{f.source} (file name)") for na in f.name_analyses]:
            for _a, _b, value, why, level in a.misses:
                r = misses[" ".join(value.split()).casefold()]
                r["count"] += 1
                r["files"].add(where)
                # A value takes its most worrying level and the reason that goes with it.
                if r["why"] == "" or _LEVEL_RANK[level] < _LEVEL_RANK[r["level"]]:
                    r["why"], r["level"] = why, level
                r["value"] = " ".join(value.split())
                r["number"] = r["number"] or why == LONG_NUMBER
                r["key"] = r["key"] or ledger.miss_key(value)
    return misses


def miss_groups(misses: dict[str, dict], seen: set[str]) -> dict[str, list[dict]]:
    """Focused review: the values split four ways, each list with the most frequent first.

    - new and worth reading: not seen before, and Likely or a long number. Listed open,
      the Likely ones first.
    - worth a look, probably ordinary: not seen before, the other two levels.
    - seen before: its key is in the ledger's ``misses_seen``, so the value was a possible
      miss in a file when the user cleared it. Whatever its level."""
    groups: dict[str, list[dict]] = {NEW: [], LOOK: [], ORDINARY: [], SEEN: []}
    for m in sorted(misses.values(), key=lambda m: (-m["count"], m["value"].casefold())):
        if m["key"] in seen:
            groups[SEEN].append(m)
        elif m["level"] == "likely" or m["number"]:
            groups[NEW].append(m)
        else:
            groups[LOOK if m["level"] == "check" else ORDINARY].append(m)
    groups[NEW].sort(key=lambda m: m["level"] != "likely")
    return groups


def miss_counts(files: list, seen: set[str], focused: bool) -> dict:
    """What the sheet lists under "Possible misses", as counts of values, for the run's
    summary and console. ``write`` builds the sheet from the same two functions."""
    misses = miss_values(files)
    out = {"review": "focused" if focused else "full", "on_sheet": len(misses)}
    if focused:
        out.update({name: len(rows) for name, rows in miss_groups(misses, seen).items()})
    return out


def write(path: Path, *, matter: Path, out_dir: Path, profile, files: list, skipped: list[str],
          names_info: dict, keep_count: int, totals: dict, focused: bool = False,
          misses_seen: set[str] = frozenset()) -> None:
    """``focused`` (the profile's ``review``, unless the run asked for a full one): under
    "Possible misses" only the values not seen before that are Likely or a long number are
    listed open; the rest are folded away with counts (``miss_groups``). ``misses_seen``: the
    ledger's keys of the possible misses in the files the user has cleared. A full review
    lists every value under its level, as it always did."""
    redacted = defaultdict(lambda: {"count": 0, "files": set(), "detectors": set(), "category": "", "value": ""})
    kept = defaultdict(lambda: {"count": 0, "files": set(), "category": "", "reason": "", "value": ""})
    policy = defaultdict(lambda: {"count": 0, "files": set(), "category": "", "value": ""})
    keep_hits = defaultdict(lambda: {"count": 0, "files": set()})
    misses = miss_values(files)

    for f in files:
        if f.analysis is None:
            continue
        label = f.source
        for a, where in [(f.analysis, label)] + [(na, f"{label} (file name)") for na in f.name_analyses]:
            for s in a.spans:
                key = (s.placeholder, a.text[s.start:s.end].casefold())
                r = redacted[key]
                r["count"] += 1
                r["files"].add(where)
                r["detectors"].add(s.detector)
                r["category"] = "names.txt" if s.category == "NAME" else s.category
                r["value"] = a.text[s.start:s.end]
            for k in a.kept:
                bucket = policy if k.reason.startswith("policy") else kept
                key = (k.value.casefold(), k.category, k.reason)
                r = bucket[key]
                r["count"] += 1
                r["files"].add(where)
                r["category"] = k.category
                r["value"] = k.value
                if bucket is kept:
                    r["reason"] = k.reason
            for _a, _b, term in a.keep_hits:
                keep_hits[term]["count"] += 1
                keep_hits[term]["files"].add(where)

    def miss_row(m: dict) -> list[str]:
        return [_e(m["value"]), str(m["count"]), _where(m["files"]), _e(m["why"])]

    def miss_rows_at(level: str) -> list[list[str]]:
        return [
            miss_row(m)
            for m in sorted(misses.values(), key=lambda m: (-m["count"], m["value"].casefold()))
            if m["level"] == level
        ]

    likely_rows, check_rows, low_rows = miss_rows_at("likely"), miss_rows_at("check"), miss_rows_at("low")
    miss_rows = likely_rows + check_rows + low_rows
    miss_headers = ["Text left in", "Times", "Where", "Why listed"]
    if focused:
        groups = {name: [miss_row(m) for m in rows] for name, rows in miss_groups(misses, misses_seen).items()}
        misses_section = f"""<h2>Possible misses ({len(miss_rows)})</h2>
<p class=small>Capitalized words and long numbers left in the output that aren't on a keep list or in
the English word list. Most are harmless. This is a focused review (the profile's <code>review</code>
setting): only the values you haven't seen before that are likely to be personal data, or are long
numbers, are listed open. The rest are folded away below with their counts; click a line to open it.
<code>run --full-review</code> lists every value under its level.</p>
<h3>New and worth reading ({len(groups[NEW])})</h3>
<p class=small>Not in any file you have cleared, and either right next to a redacted name (often the half
nobody listed), on an email header, a name field or a signature line, or a long number. Read every one.</p>
{_table(miss_headers, groups[NEW], {1})}
<details><summary>Worth a look ({len(groups[LOOK])})</summary>
<p class=small>Not seen before: proper nouns no list explains, and words the model called a place or a business.</p>
{_table(miss_headers, groups[LOOK], {1})}</details>
<details><summary>Probably ordinary words ({len(groups[ORDINARY])})</summary>
<p class=small>Not seen before: capitalized words the model didn't take for names (headings, misspellings,
OCR noise), and capitalized ordinary words it did.</p>
{_table(miss_headers, groups[ORDINARY], {1})}</details>
<details><summary>Seen before ({len(groups[SEEN])})</summary>
<p class=small>Values that were possible misses in a file when you cleared it
(<code>redact-local clear</code>), wherever they turn up now and whatever their level.</p>
{_table(miss_headers, groups[SEEN], {1})}</details>"""
    else:
        misses_section = f"""<h2>Possible misses ({len(miss_rows)})</h2>
<p class=small>Capitalized words and long numbers left in the output that aren't on a keep list or in
the English word list. Most are harmless. Look for people, usernames and account numbers.
They are listed from most to least likely to be personal data.</p>
<h3>Likely ({len(likely_rows)})</h3>
<p class=small>Right next to a redacted name (often the half nobody listed), or on an email header,
a name field or a signature line. Read every one.</p>
{_table(miss_headers, likely_rows, {1})}
<h3>Worth a look ({len(check_rows)})</h3>
<p class=small>Proper nouns no list explains, words the model called a place or a business, and long numbers.</p>
{_table(miss_headers, check_rows, {1})}
<details><summary>Probably ordinary words ({len(low_rows)})</summary>
<p class=small>Capitalized words the model didn't take for names: headings, misspellings, OCR noise.</p>
{_table(miss_headers, low_rows, {1})}</details>"""
    red_rows = [
        [f"<span class=ph>[{_e(ph)}]</span>", _e(r["value"]), _e(r["category"]), str(r["count"]),
         _e(", ".join(sorted(r["detectors"]))), _where(r["files"])]
        for (ph, _v), r in sorted(redacted.items(), key=lambda kv: (kv[0][0], kv[0][1]))
    ]
    kept_rows = [
        [_e(r["value"]), _e(r["category"]), _e(r["reason"]), str(r["count"]), _where(r["files"])]
        for r in sorted(kept.values(), key=lambda r: (r["reason"], r["value"].casefold()))
    ]
    hit_rows = [[_e(t), str(h["count"]), _where(h["files"])] for t, h in sorted(keep_hits.items(), key=lambda kv: kv[0].casefold())]
    policy_rows = [
        [_e(r["value"]), _e(r["category"]), str(r["count"]), _where(r["files"])]
        for r in sorted(policy.values(), key=lambda r: (r["category"], r["value"].casefold()))
    ]
    file_rows = []
    for f in files:
        ex = f.extracted
        if f.error:
            detail = f"<b>Failed:</b> {_e(f.error)}"
        else:
            bits = [ex.kind]
            if ex.kind == "pdf":
                bits.append(f"{ex.pages} page(s): {ex.text_pages} text layer, {ex.ocr_pages} OCR")
                if ex.ocr_regions:
                    bits.append(f"{ex.ocr_regions} embedded image(s) OCR'd")
                if ex.attachments:
                    bits.append(f"{ex.attachments} attached file(s) read")
                if ex.attachments_failed:
                    bits.append(f"{ex.attachments_failed} attached file(s) could not be read")
            elif ex.kind == "docx":
                if ex.ocr_regions:
                    bits.append(f"{ex.ocr_regions} picture(s) OCR'd")
                if ex.images_unread:
                    bits.append(f"{ex.images_unread} picture(s) could not be read")
            unread = getattr(ex, "pictures_not_read", 0)
            if unread:
                where = "in the body" if ex.kind == "email" else "in attached emails' bodies"
                bits.append(f"{unread} picture(s) {where} not read")
            cp = getattr(f, "copy", None)
            if cp is not None:
                if cp.status == "written":
                    bits.append(f"redacted copy written ({cp.replaced} value(s) replaced, {cp.boxes} box(es) on "
                                f"{cp.pictures_boxed} of {cp.pictures} picture(s), {cp.metadata} metadata field(s) cleared)")
                else:
                    bits.append(f"redacted copy {cp.status}: {cp.reason}")
            detail = _e("; ".join(bits))
            if ex.notes:
                detail += "<br><span class=small>" + "<br>".join(_e(n) for n in ex.notes) + "</span>"
        file_rows.append([_e(f.source), _e(f.output or "(none)"), detail,
                          str(len(f.analysis.spans)) if f.analysis else "-"])

    suggested = names_info.get("suggested", 0)
    found = f"{suggested} {'person' if suggested == 1 else 'people'} the scan found"
    opt_in = bool(names_info.get("opt_in"))
    pending = names_info.get("pending", 0)
    left_rows = [r for r in kept_rows if r[2] == _e(LEFT_IN)]
    kept_rows = [r for r in kept_rows if r[2] != _e(LEFT_IN)]
    if opt_in:
        created = (f" ({suggested} value(s) the scan found were just listed, commented out)" if suggested else "")
        created += (f"; {pending} listed value(s) are redacted until you change and save names.txt" if pending else "")
    elif names_info.get("created"):
        created = (f" (just created, listing {found}, commented out; uncomment the real ones and rerun)"
                   if suggested else " (template just created; fill it in and rerun)")
    elif suggested:
        created = f" ({found} added, commented out; uncomment the real ones and rerun)"
    else:
        created = ""
    names_line = (
        f"names.txt: {names_info['entries']} entr{'y' if names_info['entries'] == 1 else 'ies'}"
        + created
        + (f", {names_info['bad_lines']} line(s) not understood" if names_info.get("bad_lines") else "")
    )
    if names_info.get("predates_opt_in"):
        names_line += " (written before opt-in: every detection is still redacted; rerun with --convert to switch)"
    n = totals.get("attachments_failed")
    attached_failed = f"{n} attached file(s) could not be read · " if n else ""
    if opt_in:
        step_one = (
            "<li><b>Choose what to redact</b>: <code>_redact\\names.txt</code> lists every value the scan found, "
            "commented out (<code># Jane Example =&gt;</code>). Delete the <code>#</code> in front of each one to "
            "redact; for a person you can type a role after <code>=&gt;</code> "
            "(<code>Jane Example =&gt; CLIENT</code>). <b>Every line you leave commented out is left in the "
            "output</b> once you have changed and saved the file. Until then, and for values a later run adds, "
            "everything listed stays redacted. Don't delete lines: a deleted value is listed again as new.</li>"
        )
        left_section = (
            f"<h2>Left in: commented out in names.txt ({len(left_rows)})</h2>\n"
            "<p class=small>The scan found these and you left their lines commented out, so they are in the "
            "output. Check that none of them should be redacted.</p>\n"
            + _table(["Value", "Category", "Times", "Where"], [[r[0], r[1], r[3], r[4]] for r in left_rows], {2})
        )
    else:
        step_one = (
            "<li><b>Confirm the suggested people</b>: <code>_redact\\names.txt</code> lists the people the scan "
            "found, commented out (<code># Jane Example =&gt;</code>). Delete the <code>#</code> in front of each "
            "real person, type a role after <code>=&gt;</code> if you want one "
            "(<code>Jane Example =&gt; CLIENT</code>), and leave or delete the rest. Not a person (a part name, a "
            "line of work notes)? Make it <code>Dexron VI =&gt; KEEP</code> and the next run leaves it in.</li>"
        )
        left_section = ""
    page = f"""<!doctype html>
<html lang=en><head><meta charset=utf-8>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<meta name=robots content=noindex>
<title>redact-local review</title><style>{CSS}</style></head><body>
<h1>Redaction review</h1>
<div class=meta>Tool: <b>redact-local {_e(build())}</b><br>
Matter folder: <code>{_e(matter)}</code><br>
Output: <code>{_e(out_dir)}</code><br>
Profile: <b>{_e(profile.name)}</b> ({_e(profile.description)}) · Model: {_e(profile.spacy_model)} ·
Run: {_e(datetime.now().strftime('%Y-%m-%d %H:%M'))}<br>
{_e(names_line)} · keep-list terms loaded: {keep_count}</div>
<p class=warn><b>This page contains the original names and values.</b> It stays on this machine.
Don't share it, and don't let Claude open it.</p>

<div class=how><b>How to fix things, then rerun:</b>
<ol>
{step_one}
<li><b>Something real was left in</b> (see "Possible misses" and the output files): add the person, handle
or email to <code>_redact\\names.txt</code>, e.g. <code>Jane Example | @jexample =&gt; CLIENT</code>.</li>
<li><b>Something harmless was redacted</b> (a product, a court, a staff role): add it to
<code>config\\keep.txt</code> (all matters) or <code>_redact\\keep.txt</code> (this matter only).</li>
<li><b>A possible miss is just an ordinary word</b>: add it to <code>config\\common-words.txt</code> so it
stops being listed. That file doesn't change what gets redacted.</li>
<li>Rerun the same command. Placeholders stay the same across reruns.</li>
</ol>
The lists carry over, so the next document of the same kind should need few or no fixes.</div>

<h2>Totals</h2>
<p>{totals['files']} file(s) processed, {totals['skipped']} skipped, {totals['failed']} failed ·
{attached_failed}
{totals['redactions']} redaction(s), {totals['distinct']} distinct value(s) ·
{totals['misses']} possible miss(es) · {totals['blocked']} network attempt(s) blocked</p>

{misses_section}

<h2>Redacted ({len(red_rows)})</h2>
{_table(["Placeholder", "Original", "Category", "Times", "Detected by", "Where"], red_rows, {3})}

{left_section}

<h2>Kept because of a keep list, citation, or title ({len(kept_rows)})</h2>
<p class=small>A detector flagged these, but a rule kept them. Check none of them is a private person.</p>
{_table(["Value", "Would have been", "Kept because", "Times", "Where"], kept_rows, {3})}

<details><summary>Keep-list terms found in the documents ({len(hit_rows)})</summary>
<p class=small>These are never redacted wherever they appear.</p>
{_table(["Term", "Times", "Where"], hit_rows, {1})}</details>

<details><summary>Kept by policy: organizations, places, dates ({len(policy_rows)})</summary>
<p class=small>The profile keeps these. Scan for people the model mistook for an organization or place.</p>
{_table(["Value", "Type", "Times", "Where"], policy_rows, {2})}</details>

<h2>Files</h2>
{_table(["Source", "Output (redacted name)", "How it was read", "Redactions"], file_rows, {3})}
{"<h2>Skipped (unsupported type)</h2>" + _table(["File"], [[_e(s)] for s in skipped]) if skipped else ""}
</body></html>
"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(page, encoding="utf-8")
