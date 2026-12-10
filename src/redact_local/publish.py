"""Copy a matter's checked, redacted output to a folder outside the matter.

    redact-local publish <matter> <dest>

For each source file it copies the redacted copy in the original format where the run
made one (from the private ``_redact\\copies``: publish is the only way they leave the
matter), and the text output otherwise, named after the original with " (redacted)"
added: ``notice.pdf`` -> ``notice (redacted).pdf``, ``mail.eml`` -> ``mail (redacted).txt``.
A file that still holds values the user left in on purpose (commented out in names.txt,
opt-in) is named " (partly redacted)" instead, and the console and redact-local.json say
how many. Where a file or folder name itself held a redacted value, its redacted form is
used instead (``[CLIENT] notice (redacted).pdf``). Subfolders are kept.

It refuses when what would be copied isn't what the user reviewed and checked:
- ``check`` hasn't run on the current output (check.json records a fingerprint of the
  output folder; any rerun since changes it);
- names.txt has changed since the last run, or lists NEW values the user hasn't saved;
- the last check found possible personal data that is neither fixed nor marked reviewed
  (``check --ok``), or couldn't read a redacted copy back. In focused review (the profile's
  ``review`` setting) findings graded "probably nothing" don't count; they are counted in
  redact-local.json. Nor does a finding whose every place is in a file the user cleared
  (``clear``) and was there when they cleared it: check records each finding as open or not;
- the last run couldn't remove an earlier output, or a network attempt was blocked;
- the destination is inside the matter (the next run would read the copies as input).

It writes ``redact-local.json`` in the destination: the tool build, profile, and the run,
check and publish times, and each published file's name and SHA-256. No original names.
A file already in the destination is overwritten only if an earlier publish wrote it
(that file lists it); anything else is left alone and the new file gets " (2)".
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from redact_local import build, names
from redact_local.errors import SafeError
from redact_local.pipeline import COPIES, OUT_NAME, PRIVATE, matter_paths

SIDECAR = "redact-local.json"
TEXT_SOURCES = {".txt", ".md", ".markdown"}


@dataclass
class PublishResult:
    dest: Path
    sidecar: Path
    published: int = 0
    as_copy: int = 0              # redacted copies in the original format
    as_text: int = 0              # text output (emails, text files, and files without a copy)
    text_instead_of_copy: int = 0  # a Word file, PDF or image whose copy was withheld or not made
    overwritten: int = 0          # replaced a file an earlier publish wrote
    renamed: int = 0              # " (2)": a file of the same name that publish didn't write was there
    partly_redacted: int = 0      # published files that hold values left in on purpose
    values_left_in: int = 0       # distinct values names.txt leaves in (opt-in), matter-wide
    findings_reviewed: int = 0    # check findings published as they are, marked reviewed by the user
    findings_low: int = 0         # focused review: findings graded "probably nothing", not waited on
    findings_seen: int = 0        # findings in cleared files, seen when the user cleared them, not waited on
    failed_sources: int = 0       # source files the run couldn't read: nothing to publish for them


def _load(path: Path, what: str) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError
        return data
    except (OSError, ValueError):
        raise SafeError(f"The matter's {what} could not be read. Rerun the matter, check it, then publish.") from None


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def publish(matter_arg, dest_arg) -> PublishResult:
    from redact_local import check
    from redact_local.copies import FORMATS

    matter, _scope = matter_paths(matter_arg)
    private, out_dir = matter / PRIVATE, matter / OUT_NAME
    if not out_dir.is_dir() or not (private / "manifest.json").is_file():
        raise SafeError("This matter has no redacted output yet. Run it, check it, then publish.")
    manifest = _load(private / "manifest.json", "manifest")
    summary = _load(out_dir / "_summary.json", "summary")
    if manifest.get("out_dir") != OUT_NAME or "names_sha256" not in manifest:
        raise SafeError("This matter's output was made by an older version of redact-local. Rerun it, check it, "
                        "then publish.")
    if summary.get("stale_outputs_not_removed"):
        raise SafeError("The last run couldn't remove an earlier output, which may carry an older, less-redacted "
                        "name. Close it, rerun, check, then publish.")
    if summary.get("network_attempts_blocked"):
        raise SafeError("The last run blocked a network attempt, so it is treated as failed. Find out why, rerun, "
                        "check, then publish.")

    names_path = private / "names.txt"
    if names.file_hash(names_path) != manifest["names_sha256"]:
        raise SafeError("names.txt has changed since the last run, so the output doesn't reflect it yet. Rerun, "
                        "check, then publish.")
    state = names.load_state(names_path)
    if state is not None and (state.pending or state.unreadable):
        n = len(state.pending)
        raise SafeError(f"names.txt lists {n} NEW value(s) you haven't decided on yet (they are redacted until you "
                        "do). Look at the NEW lines, save names.txt, rerun, check, then publish.")

    if not (private / check.CHECK_JSON).is_file():
        raise SafeError("check hasn't run on this output. Run 'redact-local check', review what it finds, then "
                        "publish.")
    checked = _load(private / check.CHECK_JSON, "check results")
    copies_dir = private / (manifest.get("copies_dir") or COPIES)
    if not checked.get("fingerprint") or checked["fingerprint"] != check.fingerprint(out_dir, copies_dir):
        raise SafeError("The output has changed since check last ran (a rerun?). Run 'redact-local check' again, "
                        "then publish.")
    if checked.get("copies_unreadable"):
        raise SafeError("The last check couldn't read a redacted copy back, so it wasn't checked. Rerun, check, "
                        "then publish.")
    gated = [f for f in checked.get("findings", []) if f.get("kind") in check.GATED]
    # Focused review (the profile's 'review'): only findings graded "eye" hold publish up.
    # A check made in full review, or by a version before grades, has none graded "low".
    low = [f for f in gated if not f.get("reviewed") and checked.get("review") == "focused" and f.get("grade") == "low"]
    # Publish waits on the findings check recorded as open. A finding whose every place is in
    # a file the user cleared, and was there when they cleared it, is not open (ledger.py).
    # A check.json from before that field: every finding not reviewed and not graded low.
    open_findings = [f for f in gated if (f["open"] if "open" in f else not f.get("reviewed") and f not in low)]
    seen = [f for f in gated if "open" in f and not f["open"] and not f.get("reviewed") and f not in low]
    if open_findings:
        ids = " ".join(f.get("id", "?") for f in open_findings[:12]) + (" ..." if len(open_findings) > 12 else "")
        raise SafeError(f"The last check has {len(open_findings)} finding(s) that are neither fixed nor marked "
                        f"reviewed: {ids}. Fix them and rerun, or, once you have read them in check.txt and they "
                        "are fine, mark them: redact-local check <matter> --ok <id> ...")

    dest = Path(dest_arg).expanduser().resolve()
    if dest == matter or matter in dest.parents:
        raise SafeError("The destination is inside the matter folder: the next run would read the published files "
                        "as input documents. Pick a folder outside the matter.")
    if any(part.casefold() == PRIVATE for part in dest.parts):
        raise SafeError("The destination is inside a _redact folder. Pick another folder.")
    if dest.exists() and not dest.is_dir():
        raise SafeError("The destination exists and isn't a folder.")
    dest.mkdir(parents=True, exist_ok=True)

    sidecar = dest / SIDECAR
    record: dict = {}
    if sidecar.is_file():
        try:
            record = json.loads(sidecar.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            record = {}
    earlier = record.get("files") if isinstance(record.get("files"), dict) else {}
    ours = {k.casefold() for k in earlier}

    result = PublishResult(dest, sidecar, findings_reviewed=len(gated) - len(low) - len(seen), findings_low=len(low),
                           findings_seen=len(seen), failed_sources=int(summary.get("files", {}).get("failed", 0)),
                           values_left_in=len(state.left_in) if state is not None else 0)
    left_in: dict = manifest.get("left_in", {})
    outputs: dict = manifest.get("outputs", {})
    copies: dict = manifest.get("copies", {})
    pnames: dict = manifest.get("publish_names", {})
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    files: dict = dict(earlier)
    for source in sorted(outputs, key=str.casefold):
        src_ext = Path(source).suffix
        copy_rel = copies.get(source)
        if copy_rel and (copies_dir / copy_rel).is_file():
            file, ext = copies_dir / copy_rel, src_ext
            result.as_copy += 1
        else:
            file = out_dir / outputs[source]
            if not file.is_file():
                continue
            ext = src_ext if src_ext.lower() in TEXT_SOURCES else ".txt"
            result.as_text += 1
            if src_ext.lower() in FORMATS and copy_rel is None and summary.get("copies", {}).get("enabled"):
                result.text_instead_of_copy += 1
        parts = pnames.get(source) or [*Path(outputs[source]).parent.parts, Path(outputs[source]).name.split(".")[0]]
        partly = int(left_in.get(source, 0))
        label = "partly redacted" if partly else "redacted"
        rel = PurePosixPath(*parts[:-1], f"{parts[-1]} ({label}){ext}")
        n = 2
        while (dest / rel).exists() and str(rel).casefold() not in ours:
            rel = PurePosixPath(*parts[:-1], f"{parts[-1]} ({label}) ({n}){ext}")
            n += 1
        if n > 2:
            result.renamed += 1
        target = dest / rel
        if target.exists():
            result.overwritten += 1
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, target)
        ours.add(str(rel).casefold())
        files[str(rel)] = {"sha256": _sha256(target), "published_at": now, "run_at": summary.get("run_at"),
                           "build": summary.get("build"), "partly_redacted": bool(partly),
                           "occurrences_left_in": partly}
        result.published += 1
        result.partly_redacted += bool(partly)

    record = {
        "tool": "redact-local",
        "note": "Redacted copies published by redact-local. Redaction is never perfect: the copies were reviewed "
                "and checked by the person who published them, not proven clean.",
        "last_publish": {
            "published_at": now, "publish_build": build(), "profile": summary.get("profile"),
            "run_build": summary.get("build"), "run_at": summary.get("run_at"),
            "check_build": checked.get("build"), "checked_at": checked.get("at"),
            "files": result.published, "check_findings_marked_reviewed": result.findings_reviewed,
            # Focused review: findings check graded "probably nothing", published without a mark.
            "check_review": checked.get("review") or "full",
            "check_findings_probably_nothing": result.findings_low,
            # Findings in files the user cleared ('clear'), there when they cleared them.
            "check_findings_seen_when_cleared": result.findings_seen,
            # Opt-in: values names.txt leaves in on purpose (its lines are commented out), and
            # how many published files hold some. Those files are named "(partly redacted)".
            "values_left_in": result.values_left_in, "partly_redacted_files": result.partly_redacted,
        },
        "files": dict(sorted(files.items(), key=lambda kv: kv[0].casefold())),
    }
    sidecar.write_text(json.dumps(record, indent=1), encoding="utf-8")
    return result
