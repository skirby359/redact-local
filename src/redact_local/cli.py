"""Command line for redact-local.

    redact-local run <path> [--profile client|strict|court-records] [--suggest-names] [--convert]
    redact-local roles <folder> PERSON-4=OWNER PERSON-9=KEEP ...
    redact-local restore <draft> --matter <folder> [--court]
    redact-local check <folder> [--ok F3 F7 ...] [--clear-ok]
    redact-local where <folder> PERSON-4 ...
    redact-local adopt <folder> F3 F7 ...
    redact-local exhibit <original.pdf|image> [--matter <folder>]
    redact-local publish <folder> <dest>
    redact-local profiles

The console only ever shows counts and paths. While the work runs, anything a
library prints (from Python or native code) goes to the private
``_redact\\run.log`` instead, and errors are reported by type, never by message,
unless they are our own SafeErrors (whose wording is fixed).
"""

from __future__ import annotations

from redact_local import netguard

netguard.install()

import argparse  # noqa: E402
import contextlib  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import sys  # noqa: E402
import traceback  # noqa: E402
from pathlib import Path  # noqa: E402

from redact_local import build  # noqa: E402
from redact_local.errors import SafeError  # noqa: E402

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_NETWORK, EXIT_PARTIAL, EXIT_FINDINGS = 0, 1, 2, 3, 4, 5


@contextlib.contextmanager
def _quiet(log_path: Path | None):
    """Route stdout/stderr, Python-level and fd-level, to the private log."""
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(Exception):
            stream.flush()
    target = open(log_path, "a", encoding="utf-8") if log_path else open(os.devnull, "w", encoding="utf-8")
    saved: list[tuple[int, int]] = []
    try:
        for fd in (1, 2):
            try:
                dup = os.dup(fd)
            except OSError:
                continue
            os.dup2(target.fileno(), fd)
            saved.append((fd, dup))
        with contextlib.redirect_stdout(target), contextlib.redirect_stderr(target):
            yield target
    finally:
        with contextlib.suppress(Exception):
            target.flush()
        for fd, dup in saved:
            os.dup2(dup, fd)
            os.close(dup)
        target.close()


def _log_traceback(log_path: Path | None) -> None:
    if not log_path:
        return
    with contextlib.suppress(Exception), open(log_path, "a", encoding="utf-8") as fh:
        fh.write(traceback.format_exc())


def _plural(n: int, word: str, plural: str | None = None) -> str:
    return f"{n} {word if n == 1 else (plural or word + 's')}"


def _print_blocked(blocked: list[dict]) -> None:
    modules = sorted({b["module"] for b in blocked})
    print(f"NETWORK: blocked {_plural(len(blocked), 'connection attempt')} from: {', '.join(modules)}.")
    print("  Nothing was sent. Outputs were written, but treat this run as failed and find out why")
    print("  before trusting the tool. Details (incl. target) are in the private run.log.")


def cmd_run(args) -> int:
    from redact_local import pipeline

    matter, _single = pipeline.matter_paths(args.path)
    private = matter / pipeline.PRIVATE
    private.mkdir(exist_ok=True)
    log_path = private / "run.log"
    from redact_local import autofix, check, names
    from redact_local.config import config_dir, load_profile

    profile = load_profile(args.profile, config_dir(args.config))
    activated = 0
    if args.redact_identifiers:
        activated = names.activate_identifiers(private / "names.txt")
    do_check = profile.check_after_run and not args.no_check and _single is None
    chk = fix = None
    with _quiet(log_path):
        try:
            def once():
                return pipeline.run(args.path, args.profile, args.config, suggest_names=args.suggest_names,
                                    convert=args.convert, copies=not args.no_copies, use_cache=not args.no_cache)

            result = once()
            if do_check and not result.blocked:
                # Look for what the run missed, list it in names.txt, and write the output again
                # (OCR comes from the cache, so the second pass is quick).
                # A fix can bring up more (a word beside a new placeholder, a page the local AI
                # reads for the first time), so repeat while it changes something, up to 3 rounds.
                first = result
                chk = check.run_check(result.matter, args.config)
                for _round in range(3):
                    step = autofix.apply(result.matter, chk)
                    if not step.changed:
                        break
                    fix = step if fix is None else autofix.merge(fix, step)
                    result = once()
                    chk = check.run_check(result.matter, args.config)
                # What the first pass did to names.txt is what the user needs to hear about.
                result.names_created = first.names_created
                result.names_suggested = first.names_suggested
                result.client_seeded = first.client_seeded or result.client_seeded
        except SafeError:
            raise
        except BaseException:
            _log_traceback(log_path)
            raise

    s = result.summary
    f, pg, r, k = s["files"], s["pages"], s["redactions"], s["kept"]
    types = ", ".join(f"{t} {n}" for t, n in f["by_type"].items()) or "none"
    print(f"redact-local {build()} | profile: {result.profile} | model: {result.model}")
    print(f"Files: {f['processed']} processed ({types}); {f['skipped']} skipped (unsupported type); {f['failed']} failed")
    read = []
    if pg["pdf_pages"]:
        read.append(f"PDF pages {pg['pdf_pages']} ({pg['pdf_text_layer']} text layer, {pg['pdf_ocr']} OCR)")
    if pg["embedded_images_ocr"]:
        read.append(f"{_plural(pg['embedded_images_ocr'], 'embedded image')} OCR")
    if pg["images_ocr"]:
        read.append(f"{_plural(pg['images_ocr'], 'image file')} OCR")
    if f["attachments_read"]:
        read.append(_plural(f["attachments_read"], "file attached to a PDF", "files attached to PDFs"))
    if pg.get("cyrillic_lines"):
        read.append(f"{_plural(pg['cyrillic_lines'], 'OCR line')} read as Cyrillic")
    if read:
        print("Read: " + "; ".join(read))
    if pg.get("cyrillic_unread"):
        print(f"WARNING: {_plural(pg['cyrillic_unread'], 'OCR line')} in {_plural(pg['cyrillic_unread_files'], 'file')} "
              "look like Cyrillic read as Latin letters, and the Cyrillic OCR model isn't installed. Names in them "
              "may not be caught. Install it (scripts/fetch_ocr_models.py) and rerun, or check those files by hand "
              "(the review sheet's Files table names them).")
    cats = ", ".join(f"{c} {n}" for c, n in sorted(r["by_category"].items(), key=lambda kv: -kv[1]))
    print(f"Redactions: {r['total']} ({r['distinct_values']} distinct)" + (f": {cats}" if cats else ""))
    if r.get("other_copies"):
        print(f"  {r['other_copies']} of them: another copy of an address, phone or other identifier "
              "redacted elsewhere, written differently (any case or punctuation)")
    print(f"Kept: {k['keep_list_occurrences']} keep-list occurrence(s), {k['kept_by_rule']} by rule, "
          f"{k['protected_citations']} protected citation span(s)")
    if s.get("withheld_pages"):
        print(f"Pages blanked whole: {_plural(s['withheld_pages'], 'page')} in {_plural(s['withheld_page_files'], 'file')} "
              "(scanned ID cards, and pages named on a names.txt PAGES line)")
    lv = s.get("possible_misses_by_level") or {}
    print(f"Possible misses to check: {s['possible_misses']}"
          + (f" ({lv.get('likely', 0)} likely, {lv.get('check', 0)} worth a look, {lv.get('low', 0)} probably "
             "ordinary words; the review sheet lists them in that order)" if s["possible_misses"] else ""))
    names_txt = result.private / "names.txt"
    found = _plural(result.names_suggested, "person", "people")
    uncomment = "  Uncomment the real ones (a role after => is optional), delete the rest, then rerun."
    if result.opt_in:
        values = _plural(result.names_suggested, "value")
        if result.names_created:
            print(f"names.txt: none yet, so one was created at {names_txt}")
            print(f"  It lists {values} the scan found: people commented out, identifiers not (so redacted)." if result.names_suggested
                  else "  The scan found nothing to list. Add the people to remove, then rerun.")
        elif result.names_suggested:
            print(f"names.txt: added {values} the scan found (people commented out, identifiers not) to {names_txt}")
        print(f"Left in (commented out in names.txt): {_plural(result.left_in[0], 'occurrence')} "
              f"of {_plural(result.left_in[1], 'value')}")
        if result.pending:
            print(f"NEW, redacted until you change and save names.txt: {_plural(result.pending, 'listed value')}")
            print("  Uncomment each line to redact (a role after => is optional for a person), leave the rest "
                  "commented out, save, then rerun.")
            print("  Lines left commented out are then LEFT IN the output.")
    elif result.names_created:
        print(f"names.txt: none yet, so one was created at {names_txt}")
        if result.names_suggested:
            print(f"  It lists {found} the scan found, commented out.")
            print(uncomment)
        else:
            print("  Add the people to remove, then rerun.")
    elif result.names_suggested:
        print(f"names.txt: added {found} the scan found, commented out, to {names_txt}")
        print(uncomment)
    elif args.suggest_names and not result.names_suggest_failed:
        print("names.txt: no new people to suggest.")
    if result.client_seeded:
        print("names.txt: an active CLIENT line was added from the first word of the matter folder's name.")
        print("  Add the client's first name to that line, or delete the line if it is not the client's surname.")
    if result.legacy_names:
        print("names.txt: written before opt-in, so every detection is still redacted (commented lines too).")
        print("  To switch this matter to opt-in, rerun with --convert. Everything listed then stays redacted")
        print("  until you change and save names.txt; after that, commented lines are left in the output.")
    if result.names_suggest_failed:
        print("names.txt: suggestions could not be added (details in the private run.log).")
    if f["attachments_not_processed"]:
        print(f"Attachments not opened: {f['attachments_not_processed']} (unsupported type, or attached to an email; "
              "see the Files table in the review sheet)")
    if f["failed"]:
        print(f"{_plural(f['failed'], 'file')} could not be read; see the Files table in the review sheet.")
    if f["attachments_failed"]:
        print(f"{_plural(f['attachments_failed'], 'file attached to a PDF', 'files attached to PDFs')} could not be "
              "read; see the Files table in the review sheet.")
    if f.get("pictures_unread"):
        print(f"{_plural(f['pictures_unread'], 'picture')} inside {_plural(f['pictures_unread_files'], 'Word file')} "
              "could not be read (an old vector format, or damaged). Any text in them is not in the output; "
              "the review sheet's Files table names the files.")
    cp = s.get("copies") or {}
    if cp.get("enabled"):
        kinds = ", ".join(f"{t} {n}" for t, n in cp["by_type"].items())
        print(f"Redacted copies (original format): {cp['written']} written" + (f" ({kinds})" if kinds else "")
              + f"; {cp['withheld']} withheld; {cp['not_made'] + cp['failed']} not made")
        if cp["written"]:
            print(f"  {_plural(cp['values_replaced'], 'value')} replaced in text; "
                  f"{_plural(cp['boxes'], 'black box', 'black boxes')} on {cp['pictures_boxed']} of "
                  f"{_plural(cp['pictures'], 'picture')} (scanned pages included)")
            print(f"Metadata fields cleared: {cp['metadata_fields_cleared']} (in {_plural(cp['written'], 'copy', 'copies')})")
        if cp["pictures"]:
            print(f"  Pictures in the copies: {cp['pictures']}. Anything in them that OCR didn't read as text "
                  "(handwriting, signatures, photos, small pictures) is NOT redacted: look at them before anyone "
                  "reads the copies.")
        if cp["withheld"]:
            print(f"  Withheld (no copy kept; the text output is unaffected; the review sheet's Files table names "
                  f"them): {cp['withheld_low_confidence']} for low OCR confidence, {cp['withheld_unread_ink']} for ink "
                  f"OCR didn't read (handwriting, signatures, photos), {cp['withheld_readable']} where a redacted "
                  "value could still be read")
        if cp["written"] or cp["withheld"]:
            print(f"  Copies folder (private, leaves the matter only through publish): "
                  f"{result.private / 'copies'}")
        if cp["not_made"] or cp["failed"]:
            print(f"  {_plural(cp['not_made'] + cp['failed'], 'copy', 'copies')} not made (embedded objects, an "
                  "unreadable file, or an error); the review sheet's Files table says why.")
    if s.get("stale_outputs_not_removed"):
        print(f"WARNING: {_plural(s['stale_outputs_not_removed'], 'earlier output file')} could not be removed "
              "(locked or read-only). It may carry an older, less-redacted name. Close it and rerun "
              "before anyone reads the output folder.")
    print(f"Network guard: on, {_plural(s['network_attempts_blocked'], 'attempt')} blocked")
    print()
    print(f"Matter folder: {result.matter}")
    print(f"Output folder: {result.out_dir}")
    print(f"Review sheet:  {result.review}")
    print("  The review sheet contains the original values. Open it yourself; Claude must not read it.")
    if result.drafts_dir:
        print(f"Drafts folder: {result.drafts_dir} (not read as input)")
    if result.public_dir:
        print(f"Public folder: {result.public_dir} (not read as input, not redacted: public-record documents only)")
    if activated:
        print(f"names.txt: {_plural(activated, 'identifier line')} uncommented (now redacted), as asked.")
    if chk is None:
        print(f'Before anyone reads the output: redact-local check "{result.matter}"')
    if result.legacy_out:
        print(f"Older output folder (before 0.2.0), no longer updated: {result.legacy_out}")
        print("  Delete it once you no longer need it, so nobody reads stale output.")

    if result.blocked:
        _print_blocked(result.blocked)
        return EXIT_NETWORK
    partial = f["failed"] or f["attachments_failed"] or s.get("stale_outputs_not_removed") or cp.get("failed")
    check_code = EXIT_OK
    if chk is not None:
        print()
        print("Check (run as part of this run):")
        if fix is not None and fix.changed:
            rounds = f" in {fix.rounds} rounds" if fix.rounds > 1 else ""
            print(f"  Fixed{rounds}: {_plural(fix.spellings, 'spelling')} added to existing names.txt lines, "
                  f"{_plural(fix.people, 'possible name part')} and {_plural(fix.identifiers, 'identifier')} added as "
                  "new lines, uncommented (redacted). The output was written again with them.")
            print(f"  names.txt lines: {', '.join(map(str, fix.lines[:40]))}" + (" ..." if len(fix.lines) > 40 else ""))
            if fix.from_ai:
                print(f"  {_plural(fix.from_ai, 'of those lines', 'of those lines')} came from the local AI review "
                      "(a best guess: comment out any that are not personal data).")
            print('  To leave one of them in, put "# " in front of its line, save, and rerun.')
        check_code = _print_check(chk, after_run=True)
    if partial:
        return EXIT_PARTIAL
    return check_code


def cmd_restore(args) -> int:
    from redact_local import restore

    key = restore.find_key(Path(args.matter))
    log_path = key.parent / "run.log"
    with _quiet(log_path):
        try:
            result = restore.restore(args.draft, args.matter, court=args.court, config=args.config)
        except SafeError:
            raise
        except BaseException:
            _log_traceback(log_path)
            raise
    print(f"Restored {_plural(result.replaced, 'placeholder')} ({result.distinct} distinct); "
          f"{result.unknown} not in the key, left as they were.")
    if args.court:
        print(f"Court copy: {result.masked} cut to the last four characters, {result.withheld} withheld "
              "(rules: [court_filing] in profiles.toml).")
        if result.unknown:
            print(f"  WARNING: {_plural(result.unknown, 'placeholder')} not in the key "
                  f"{'is' if result.unknown == 1 else 'are'} still in the text. Fix the draft before filing.")
    print(f"Output: {result.output}")
    print("  It contains the real values. Open it yourself; Claude must not read it.")
    return EXIT_OK


def cmd_roles(args) -> int:
    from redact_local import names, pipeline
    from redact_local.errors import UsageError
    from redact_local.placeholders import Registry

    matter, _scope = pipeline.matter_paths(args.matter)
    private = matter / pipeline.PRIVATE
    names_path = private / "names.txt"
    if not names_path.is_file():
        raise UsageError("This matter has no names.txt yet. Run it first.")
    assignments = []
    for item in args.assignments:
        if "=" not in item:
            raise UsageError("Give each role as PLACEHOLDER=ROLE, e.g. PERSON-4=OWNER or PERSON-9=KEEP.")
        ph, role = item.split("=", 1)
        assignments.append((ph, role))
    from redact_local.detect import ident_for

    reg = Registry(private / "key.csv")
    spellings = {ph: [v for v in [reg.primary.get(ph), *values] if v] for ph, values in reg.rows.items()}
    # Which placeholder each active line produces now (a line's "# [PERSON-n]" note can be stale).
    current = {}
    for e in names.parse(names_path).entries:
        ph = e.placeholder_base or reg.by_ident.get(ident_for("PERSON", e.canonical))
        if ph:
            current[e.line_no] = ph
    result = names.set_roles(names_path, assignments, spellings, current)

    print(f"names.txt: {_plural(result.roles, 'role')} set, {result.kept} marked KEEP (not a person), "
          f"{result.plain} made active without a role"
          + (f"; {_plural(result.merged, 'line')} merged into another (same person)" if result.merged else "")
          + (f"; {_plural(result.added, 'person', 'people')} added from the key" if result.added else ""))
    print(f"  Backup of the previous names.txt: {names_path.with_suffix('.txt.bak')}")
    print(f"  Changed line(s): {', '.join(map(str, result.lines)) or 'none'}")
    if result.merged:
        print("  Lines below a merge have moved up. Use 'redact-local where' for a placeholder's line now.")
    print(f"  File: {names_path}")
    print(f'Rerun to apply: redact-local run "{matter}"')
    return EXIT_OK


def cmd_check(args) -> int:
    from redact_local import check, pipeline

    matter, _scope = pipeline.matter_paths(args.matter)
    log_path = matter / pipeline.PRIVATE / "run.log"
    with _quiet(log_path if log_path.parent.is_dir() else None):
        try:
            result = check.run_check(args.matter, args.config, ok=args.ok, clear_ok=args.clear_ok)
        except SafeError:
            raise
        except BaseException:
            _log_traceback(log_path)
            raise
    print(f"redact-local {build()} | check")
    if args.clear_ok:
        print("Reviewed marks cleared.")
    if args.ok:
        print(f"Marked reviewed: {_plural(result.marked, 'finding')}.")
    return _print_check(result)


def _print_check(result, after_run: bool = False) -> int:
    from redact_local import check

    print(f"Output files checked: {result.files}"
          + (f" ({_plural(result.copies, 'redacted copy', 'redacted copies')} read back, text and metadata)"
             if result.copies else ""))
    if result.copies_unreadable:
        print(f"WARNING: {_plural(result.copies_unreadable, 'redacted copy', 'redacted copies')} could not be read "
              "back, so not checked (details in the private run.log). Don't share them until a rerun and check "
              "read them.")
    if result.metadata_findings:
        print(f"Findings in a copy's metadata: {result.metadata_findings} (listed below with the rest)")
    ai = result.ai
    if ai is not None:
        if ai.reason:
            print(("WARNING: " if ai.mode == "on" else "") + f"Local AI review: not run ({ai.reason})."
                  + (f" {ai.chunks - 1} piece(s) of text read from its cache first." if ai.chunks > 1 else ""))
        else:
            print(f"Local AI review ({ai.model}, on this computer): {_plural(ai.chunks, 'piece')} of text read, "
                  f"{ai.asked} asked now, the rest from its cache; {_plural(ai.items, 'item')} pointed at, "
                  f"{ai.dropped} not found in the text and dropped"
                  + (f"; {ai.failed} answer(s) unreadable" if ai.failed else ""))
    labels = [("known", "Known values still in the output"), ("neighbour", "Capitalized words next to a person's placeholder"),
              ("word", "Words of a person's name on their own"), ("shape", "Identifier shapes"),
              ("ai", "Possible personal data (local AI)"), ("names", "names.txt problems")]
    for kind, label in labels:
        fs = result.of(kind)
        extra = ""
        if kind == "ai" and ai is None:
            continue
        if kind in {"shape", "ai"} and fs:
            cats: dict[str, int] = {}
            for f in fs:
                cats[f.category] = cats.get(f.category, 0) + 1
            extra = " (" + ", ".join(f"{c} {n}" for c, n in sorted(cats.items())) + ")"
        print(f"{label}: {len(fs)}{extra}")
    if result.reviewed or result.open:
        print(f"Possible personal data: {len(result.open)} open, {len(result.reviewed)} marked reviewed "
              "(publish waits on the open ones)")
    print(f"Skipped as ordinary words, keep-list terms or form labels: {_plural(result.skipped_values, 'value')}")
    if result.left_in:
        print(f"Left in on purpose (commented out in names.txt), not reported: {_plural(result.left_in, 'value')}")
    if not result.findings:
        print("Nothing found. That lowers the risk; it doesn't prove the output is clean.")
    else:
        print("Findings (ids and places only; the text is in the private report):")
        for f in result.findings[:60]:
            if f.kind == "names":
                print(f"  {f.id:<4} {f.note}")
                continue
            who = f" [{f.placeholder}]" if f.placeholder else ""
            line = f", names.txt line {f.names_line}" if f.names_line else ""
            cat = f" {f.category}" if f.kind in {"shape", "ai"} else ""
            print(f"  {f.id:<4} {check._KIND_TEXT[f.kind]}{cat}{who}{line}: "
                  f"{_plural(len(f.hits), 'place')} in {_plural(f.files, 'file')}"
                  + (" (marked reviewed)" if f.reviewed else ""))
        if len(result.findings) > 60:
            print(f"  ... and {len(result.findings) - 60} more in the report.")
    print(f"Report: {result.report}")
    print("  It contains the original values. Open it yourself; Claude must not read it.")
    if after_run:
        if result.open:
            print("  Open findings could not be put on a names.txt line by themselves. Read them in the report; "
                  "to redact one, add it to names.txt (uncommented) and rerun.")
    else:
        if any(f.kind in {"known", "word", "neighbour"} and f.placeholder for f in result.findings):
            print(f'Add a finding\'s word to that person\'s names.txt line: redact-local adopt "{result.matter}" <id> ...')
        if result.open:
            print(f'Read in the report and fine as it is: redact-local check "{result.matter}" --ok <id> ...')
    problems = result.open or result.of("names") or result.copies_unreadable
    return EXIT_FINDINGS if problems else EXIT_OK


def _names_context(matter_arg):
    from redact_local import check, pipeline
    from redact_local.errors import UsageError
    from redact_local.placeholders import Registry

    matter, _scope = pipeline.matter_paths(matter_arg)
    private = matter / pipeline.PRIVATE
    names_path = private / "names.txt"
    if not names_path.is_file():
        raise UsageError("This matter has no names.txt yet. Run it first.")
    reg = Registry(private / "key.csv")
    return matter, private, names_path, check.key_spellings(reg), check.current_lines(names_path, reg)


def cmd_where(args) -> int:
    from redact_local import names

    _matter, _private, names_path, spellings, current = _names_context(args.matter)
    for ph, loc in names.where(names_path, args.placeholders, spellings, current).items():
        if loc.lines:
            role = f", {loc.role}" if loc.role else ""
            print(f"{ph}: names.txt line {', '.join(map(str, loc.lines))} ({loc.state}{role})")
        elif loc.state == "key only":
            print(f"{ph}: in the key, but on no names.txt line ('roles' or 'adopt' adds one)")
        else:
            print(f"{ph}: not in names.txt or the key")
    return EXIT_OK


_CONTACT = re.compile(r"-(?:EMAIL|PHONE|HANDLE)(?:-\d+)?$")


def cmd_adopt(args) -> int:
    from redact_local import check, names
    from redact_local.errors import UsageError

    matter, private, names_path, spellings, current = _names_context(args.matter)
    findings = check.load_findings(private)
    additions = []
    for raw in args.ids:
        fid = raw.strip().upper()
        f = findings.get(fid)
        if f is None:
            raise UsageError(f"No finding {fid} in the last check. Run 'redact-local check' again.")
        ph = _CONTACT.sub("", f.get("placeholder") or "")
        person = f.get("category") in {"PERSON", "NAME"} or ph != f.get("placeholder")
        # A known address, phone or other identifier: its form goes on that identifier's line,
        # and the run redacts every copy of each form there.
        identifier = f.get("kind") == "known" and bool(ph) and names.is_identifier(ph)
        if f.get("kind") not in {"known", "word", "neighbour"} or not ph or not (person or identifier):
            raise UsageError(f"{fid} isn't tied to a person or a known identifier, so there is no names.txt line "
                             "to add it to. Check it in the report; if it is personal data, add it to names.txt yourself.")
        additions.append((ph, f.get("value") or ""))
    result = names.add_spellings(names_path, additions, spellings, current)
    print(f"names.txt: {_plural(result.added, 'spelling')} added, {_plural(result.activated, 'line')} made active"
          + (f", {_plural(result.created, 'line')} added for people only in the key" if result.created else ""))
    print(f"  Backup of the previous names.txt: {names_path.with_suffix('.txt.bak')}")
    print(f"  Changed line(s): {', '.join(map(str, result.lines)) or 'none'}")
    print(f"  File: {names_path}")
    print(f'Rerun to apply, then check again: redact-local run "{matter}"')
    return EXIT_OK


def cmd_exhibit(args) -> int:
    from redact_local import exhibit, pipeline

    matter, _scope = pipeline.matter_paths(args.matter or args.original)
    private = matter / pipeline.PRIVATE
    log_path = private / "run.log"
    with _quiet(log_path if private.is_dir() else None):
        try:
            result = exhibit.make_exhibit(args.original, args.matter, args.config)
        except SafeError:
            raise
        except BaseException:
            _log_traceback(log_path)
            raise
    print(f"redact-local {build()} | exhibit (court copy of an original document)")
    if result.masked or result.withheld:
        pages = ", ".join(map(str, result.pages))
        print(f"Court copy: {result.masked} cut to the last four characters, {result.withheld} withheld, "
              f"on page(s) {pages}")
        print(f"  Found by: {result.by_text} in the text layer, {result.by_ocr} by OCR "
              f"({_plural(result.ocr_pages, 'page')} OCR'd). Rules: [court_filing] in profiles.toml.")
    else:
        print("Court copy: nothing found to remove (no SSN, account or driver's licence number). "
              "Contents unchanged.")
    if result.still_readable:
        print(f"WARNING: {_plural(result.still_readable, 'hidden value')} can still be read in the copy. "
              "Don't file it until you have checked it.")
    elif result.masked or result.withheld:
        print("Read back after redaction: nothing that was hidden can still be read.")
    print(f"Output folder (private): {result.output.parent}")
    print("  The copy has the original's name with ' - court copy' added. Open it yourself; Claude must not read it.")
    print("  Look at every page before filing: OCR can miss a value it misreads.")
    return EXIT_FINDINGS if result.still_readable else EXIT_OK


def cmd_publish(args) -> int:
    from redact_local import pipeline, publish

    matter, _scope = pipeline.matter_paths(args.matter)
    log_path = matter / pipeline.PRIVATE / "run.log"
    with _quiet(log_path if log_path.parent.is_dir() else None):
        try:
            result = publish.publish(args.matter, args.dest)
        except SafeError:
            raise
        except BaseException:
            _log_traceback(log_path)
            raise
    print(f"redact-local {build()} | publish")
    print(f"Published {_plural(result.published, 'file')}: {result.as_copy} redacted "
          f"{'copy' if result.as_copy == 1 else 'copies'} in the original format, {result.as_text} as text")
    if result.text_instead_of_copy:
        print(f"  {_plural(result.text_instead_of_copy, 'Word file, PDF or image', 'Word files, PDFs or images')} "
              "went as text because no redacted copy was kept (withheld or not made; see the review sheet).")
    if result.overwritten:
        print(f"  {_plural(result.overwritten, 'file')} replaced that an earlier publish had written.")
    if result.renamed:
        print(f"  {_plural(result.renamed, 'file')} named with ' (2)' etc.: a file of that name that publish didn't "
              "write was already there, and was left alone.")
    if result.values_left_in:
        print(f"  names.txt leaves {_plural(result.values_left_in, 'value')} in on purpose (commented out): "
              f"{_plural(result.partly_redacted, 'published file')} "
              f"{'holds' if result.partly_redacted == 1 else 'hold'} some and "
              f"{'is' if result.partly_redacted == 1 else 'are'} named '(partly redacted)'.")
    if result.findings_reviewed:
        print(f"  {_plural(result.findings_reviewed, 'check finding')} published as "
              f"{'it is' if result.findings_reviewed == 1 else 'they are'}, marked reviewed (check --ok).")
    if result.failed_sources:
        print(f"  {_plural(result.failed_sources, 'source file')} couldn't be read by the last run and "
              f"{'has' if result.failed_sources == 1 else 'have'} nothing to publish.")
    print(f"Destination: {result.dest}")
    print(f"Provenance:  {result.sidecar} (tool version, run, check and publish times, file hashes)")
    return EXIT_OK


def cmd_profiles(args) -> int:
    from redact_local.config import config_dir, list_profiles

    for name, desc in list_profiles(config_dir(args.config)).items():
        print(f"{name}: {desc}")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="redact-local", description="De-identify matter documents on this machine.")
    p.add_argument("--version", action="version", version=f"redact-local {build()}")
    sub = p.add_subparsers(dest="command", required=True)

    r = sub.add_parser("run", help="Redact a matter folder (or one file in it).")
    r.add_argument("path", help="Matter folder, or a single file inside one.")
    r.add_argument("--profile", default="client", help="Profile from config/profiles.toml (default: client).")
    r.add_argument("--config", default=None, help="Config folder (default: the repo's config/).")
    r.add_argument("--suggest-names", action="store_true",
                   help="Add people this run found to names.txt, commented out, if they aren't on it yet "
                        "(done anyway while names.txt is still the blank template). Opt-in profiles list "
                        "every value found on every run, so they don't need it.")
    r.add_argument("--convert", action="store_true",
                   help="Switch a matter whose names.txt was written before opt-in: list every value found, and "
                        "keep all of it redacted until you change and save names.txt.")
    r.add_argument("--no-check", action="store_true",
                   help="Don't run check after the output is written (and don't list its findings in names.txt).")
    r.add_argument("--no-cache", action="store_true",
                   help="Read every file again (OCR included) instead of reusing the cached text.")
    r.add_argument("--redact-identifiers", action="store_true",
                   help="Before the run, uncomment every commented-out identifier line in names.txt (numbers, "
                        "addresses, emails, dates of birth), so they are redacted. People's lines are not touched.")
    r.add_argument("--no-copies", action="store_true",
                   help="Write only the text output, no redacted Word/PDF/image copies (see 'copies' in profiles.toml).")
    r.set_defaults(func=cmd_run)

    s = sub.add_parser("restore", help="Swap placeholders in a draft back to the real values.")
    s.add_argument("draft", help="Draft written with placeholders (.txt, .md or .docx).")
    s.add_argument("--matter", required=True, help="The matter folder the placeholders came from.")
    s.add_argument("--court", action="store_true",
                   help="Write a court copy for filing: SSNs and account numbers cut to the last four, "
                        "driver's license numbers withheld (set in [court_filing] in profiles.toml).")
    s.add_argument("--config", default=None, help="Config folder (default: the repo's config/).")
    s.set_defaults(func=cmd_restore)

    ro = sub.add_parser(
        "roles", help="Set roles in names.txt by placeholder (PERSON-4=OWNER), or mark one not a person (PERSON-9=KEEP).")
    ro.add_argument("matter", help="The matter folder.")
    ro.add_argument("assignments", nargs="+", metavar="PLACEHOLDER=ROLE",
                    help="e.g. PERSON-4=OWNER, PERSON-9=KEEP (not a person: leave it in), PERSON-5= (active, no role).")
    ro.set_defaults(func=cmd_roles)

    ch = sub.add_parser("check", help="Look for personal data the run left in the output (counts and ids only; "
                                      "exit 5 while anything is open).")
    ch.add_argument("matter", help="The matter folder.")
    ch.add_argument("--ok", nargs="+", metavar="ID", default=None,
                    help="Mark findings from the last check reviewed, after you have read them in check.txt and "
                         "they are fine: ids (F3 F7) or a kind (known, neighbour, word, shape).")
    ch.add_argument("--clear-ok", action="store_true", help="Drop every reviewed mark for this matter.")
    ch.add_argument("--config", default=None, help="Config folder (default: the repo's config/).")
    ch.set_defaults(func=cmd_check)

    wh = sub.add_parser("where", help="Which names.txt line a placeholder is on now.")
    wh.add_argument("matter", help="The matter folder.")
    wh.add_argument("placeholders", nargs="+", metavar="PLACEHOLDER", help="e.g. PERSON-26 CLIENT")
    wh.set_defaults(func=cmd_where)

    ad = sub.add_parser("adopt", help="Add the word from a check finding to that person's names.txt line.")
    ad.add_argument("matter", help="The matter folder.")
    ad.add_argument("ids", nargs="+", metavar="ID", help="Finding ids from the last check, e.g. F3 F7.")
    ad.set_defaults(func=cmd_adopt)

    ex = sub.add_parser("exhibit", help="Court copy of an original PDF or image: SSNs and account numbers cut to "
                                        "the last four, driver's licence numbers withheld, nothing else changed.")
    ex.add_argument("original", help="The original document (.pdf, .jpg, .png, .tif, .bmp) inside the matter.")
    ex.add_argument("--matter", default=None, help="The matter folder (default: the one the file is in).")
    ex.add_argument("--config", default=None, help="Config folder (default: the repo's config/).")
    ex.set_defaults(func=cmd_exhibit)

    pu = sub.add_parser("publish", help="Copy the checked, redacted output to a folder outside the matter, named "
                                        "after the originals with ' (redacted)'.")
    pu.add_argument("matter", help="The matter folder.")
    pu.add_argument("dest", help="The folder to copy into (outside the matter; created if missing).")
    pu.set_defaults(func=cmd_publish)

    pr = sub.add_parser("profiles", help="List the available profiles.")
    pr.add_argument("--config", default=None)
    pr.set_defaults(func=cmd_profiles)
    return p


def main(argv: list[str] | None = None) -> int:
    netguard.install()
    # With -I, PYTHONIOENCODING is ignored and a piped console may be cp1252; a
    # path with "Ł" in it must not turn a good run into a UnicodeEncodeError.
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, ValueError):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except SafeError as exc:
        print(f"redact-local: {exc}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print("redact-local: interrupted.", file=sys.stderr)
        return 130
    except Exception as exc:
        # Never print the message: library errors can quote document text.
        print(f"redact-local: failed ({type(exc).__name__}). The traceback is in the private run.log, if one was started.",
              file=sys.stderr)
        blocked = netguard.attempts()
        if blocked:
            _print_blocked([{"module": b["module"], "call": b["call"]} for b in blocked])
            return EXIT_NETWORK
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
