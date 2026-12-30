---
name: redact-local
description: De-identify a folder or file of documents ON THIS MACHINE before Claude reads any of it. Use when the user asks to redact, de-identify or anonymize documents, or when you are about to read documents about third parties (clients, opposing parties, platform staff, voters). Runs a local CLI (Presidio + spaCy + local OCR) and reports counts only; Claude reads the redacted output only after the user has reviewed it.
---

<!-- Generated from SKILL.template.md by scripts/install_skill.py. Edit the template, then rerun the script. -->

# redact-local

Reading a file in Claude Code sends its contents to a hosted model. There is no safe
peek. This skill keeps third-party documents on the user's machine until they've been
de-identified and the user has checked the result.

**This is a working practice, not an enforced control.** Nothing technically stops
Claude from opening the originals. These rules are what keep that from happening.
Follow them exactly.

## Rules for Claude

1. **Never open, read, list, search, grep or print anything inside the input folder or
   its `_redact` subfolder.** That includes `names.txt`, `keep.txt`, `key.csv`,
   `review.html`, `manifest.json`, `cleared.json`, `run.log`, `check.txt`, `check.json`, the OCR cache in
   `_redact\cache\`, the court copies in `_redact\court\` and the redacted copies in
   `_redact\copies\`. Don't `ls` the input folder either:
   file names can contain names. Don't run a recursive search from any folder that
   contains it. **There are three exceptions: the output folder, `<folder>\redacted\`**
   (rule 4), **the drafts folder, `<folder>\_drafts\`** (rule 5), **and the public folder,
   `<folder>\_public\`** (rule 10).
   Go to each by its full path; never list the input folder to find
   it, and keep any search inside it.
2. **Run the CLI and report only what it prints**: counts and paths.
3. **Tell the user to open `review.html` themselves** and check it. Never open it.
4. **Read `<folder>\redacted\` only after the user confirms they've reviewed it, and
   after a check has run on the latest output** (a `run` checks its own output, and a run on
   a single file or subfolder does too: its check covers the whole matter; a run with
   `--no-check` doesn't, so run `check` then). It holds text only. Reading
   `_summary.json` and `_cleared.json` there is fine at any time (counts, and output file
   names). Use the "Output
   folder:" path the CLI printed. Matters run before 0.2.0 have an older copy beside the
   folder, `<folder> - redacted\`. When the CLI reports one, tell the user they can delete
   it, and don't read it: it's no longer updated.

   **Cleared files.** The user clears the files they have reviewed (`clear`, below), and a
   cleared file stays cleared across reruns. `<folder>\redacted\_cleared.json` lists, under
   `"cleared"`, the outputs that are cleared and have nothing open, as paths inside
   `redacted\`, and gives a `"waiting"` count: files that are new, have changed, are less
   redacted than when they were cleared, or have a finding the user hasn't dealt with.
   - **You may open the listed outputs while other files wait**, each by its full path
     (`<folder>\redacted\<listed path>`). The user's `clear` is their word that those are
     reviewed; you don't need to ask again for them.
   - **While `"waiting"` is above zero, open only the listed paths, and do not list or
     search `redacted\`** (no `ls`, no glob, no grep there): a listing shows the waiting
     files' names, and a search returns their text.
   - Read `_cleared.json` again after every `run`, `check` and `clear`: the list changes.
     `"checked": false` means no check has looked at the output since the last run, and
     nothing is listed until one has.
   - When `"waiting"` is zero every output is cleared, and the whole folder is open to you.
   - **Never run `clear` to get a file onto the list.** It is the user's act (see below):
     when they tell you the output is reviewed, that is the word `clear` is run on.
5. **Write drafts with the placeholders** (`[CLIENT]`, `[PERSON-2]`, `[EMAIL-1]`...),
   **and save them in `<folder>\_drafts\`.** That folder is for work product: memos,
   letters, pleadings, research. A run never reads it as input. You may list it and read
   what you wrote there. Use `restore` to make the real-name version, which lands beside
   the draft, and **never open a restored file** (`* - restored.*`, `* - court copy.*`,
   or anything in `_redact\restored\`). If `_drafts` holds a file you didn't write and
   that isn't one of those copies, don't open it: ask the user what it is.
6. **If the user starts typing real names into chat** to add to the list, suggest they
   edit `<folder>\_redact\names.txt` directly instead, so the names stay off the model.
   To fix a miss yourself, use `adopt` with a `check` finding id, or `roles`: both copy
   the value from the key or the output on the machine, so nobody types it.
7. If a task can't be done without seeing the originals, stop and say so.
8. Voter data is always run with `--profile strict`, even though it's public record.
9. **Never write to `names.txt` yourself** (no script, no append). The default profile
   leaves in every value whose line is commented out once the *user* has saved the file,
   and a write of yours would look like the user's save. Change it only through `roles`
   and `adopt`, which keep that distinction. `roles PERSON-9=` uncomments a line (redact
   it, no role); `roles PHONE-3=` does the same for an identifier.
10. **`<folder>\_public\` holds documents that are already on the public record**: filed
    pleadings and declarations, recorded instruments, published notices. The user puts
    them there. A run never reads that folder and nothing in it is redacted, so you may
    list it and read what is in it as it is. **Never move, copy or save a file into
    `_public` yourself**, and never suggest it for a document that is sealed, filed under
    a confidentiality rule, or not yet filed: only the user decides what is public. Reading
    a filed document shows you the real names of the people in it. Keep using the
    placeholders in drafts, and don't carry a name you learned there into anything you
    write about the non-public files. When the folder exists, `run` prints
    "Public folder: ... (not read as input, not redacted ...)".

## Commands

The CLI runs from its own venv, with `-I` so nothing in the current folder is imported:

```
"{{PYTHON}}" -I -m redact_local run "<folder or file>"
"{{PYTHON}}" -I -m redact_local run "<folder>" --profile strict
"{{PYTHON}}" -I -m redact_local run "<folder>" --profile court-records
"{{PYTHON}}" -I -m redact_local run "<folder>" --convert
"{{PYTHON}}" -I -m redact_local run "<folder>" --no-copies
"{{PYTHON}}" -I -m redact_local run "<folder>" --no-check
"{{PYTHON}}" -I -m redact_local run "<folder>" --no-cache
"{{PYTHON}}" -I -m redact_local run "<folder>" --redact-identifiers
"{{PYTHON}}" -I -m redact_local run "<folder>" --profile strict --suggest-names
"{{PYTHON}}" -I -m redact_local roles "<folder>" PERSON-4=OWNER PERSON-2=SHOP PERSON-9=KEEP
"{{PYTHON}}" -I -m redact_local restore "<draft.md|.txt|.docx>" --matter "<folder>"
"{{PYTHON}}" -I -m redact_local restore "<draft.md|.txt|.docx>" --matter "<folder>" --court
"{{PYTHON}}" -I -m redact_local check "<folder>"
"{{PYTHON}}" -I -m redact_local check "<folder>" --all
"{{PYTHON}}" -I -m redact_local clear "<folder>"
"{{PYTHON}}" -I -m redact_local clear "<folder>" "<original file or subfolder>" --as-is
"{{PYTHON}}" -I -m redact_local status "<folder>"
"{{PYTHON}}" -I -m redact_local where "<folder>" PERSON-26 CLIENT
"{{PYTHON}}" -I -m redact_local adopt "<folder>" F4 F6
"{{PYTHON}}" -I -m redact_local exhibit "<original .pdf|.jpg|.png|.tif>" [--matter "<folder>"]
"{{PYTHON}}" -I -m redact_local publish "<folder>" "<destination>"
"{{PYTHON}}" -I -m redact_local profiles
```

**A full `run` checks its own output** and writes what it finds into `names.txt`: a known
value written another way goes onto that value's own line (keeping its state), and a word
beside or of a person's name, or an identifier shape, gets a new line, **uncommented**
(redacted), under a `# FOUND BY CHECK` heading. Then it writes the output again (OCR comes
from `_redact\cache\`, so that is quick) and prints a "Check (run as part of this run):"
section: relay it, including the names.txt line numbers. The user puts `# ` in front of any
of those lines to leave the value in. Only findings it couldn't place stay open.

`check` looks for what the run left in the output: known spellings from the key and
names.txt, a capitalized word beside a person's placeholder, a word of a person's name on
its own, identifier shapes, what a **local AI model** points at (off by default; only when
the user turns it on), and names.txt problems. The local AI review runs only on this computer: Ollama on `127.0.0.1`, nothing sent
elsewhere. It reads each output page and names personal data the detectors missed (garbled
OCR addresses and phones, account numbers); each item must be found in the text. A run
puts its findings into names.txt like the others (names as person lines, the rest as
`VALUE:` lines, noted "found by local AI"). Relay the "Local AI review" line: if it says
"not run", say why, and that this matter had no second reader before you read it. A clean
AI review lowers the risk; it is not clearance. Still count shapes yourself before reading
scanned loan, ID or credit pages. It prints finding ids (`F4`),
placeholders, names.txt line numbers and counts; the text is in `_redact\check.txt`, for
the user. Exit 5 means something is open (not fixed, not marked reviewed). `adopt <folder> F4` adds that finding's word to
the person's names.txt line (activating a commented one, which redacts that person). For a
"known value" finding on an address, phone or other identifier (`[ADDRESS-2]`), it adds the
form to that identifier's line instead: a run redacts every copy of each form on an active
identifier line, and every other copy of an identifier it redacts anywhere, in any case and
with any punctuation between the words. Values
the user left in on purpose are not findings; `check` prints how many. `where` prints the line a
placeholder is on now. Line numbers move when `roles` merges lines: look them up with
`where` before telling the user a line number.

Each run also writes a **redacted copy in the original format** of every Word file, PDF and
image, into the private `<folder>\_redact\copies\` (rule 1: never open it): placeholders
in the text, black boxes over what OCR read in pictures and scanned pages, metadata
cleared. `publish` is the only way they leave the matter. Relay the "Redacted copies",
"Withheld" and "Metadata fields cleared" lines. Tell the user how many pictures the copies
hold and that anything in them OCR didn't read is not redacted. A withheld copy wasn't
kept, because a redacted value could still be read in it or was found nowhere in the
original, OCR read a scanned page or image
with low confidence, or it had ink OCR didn't read (handwriting, a signature, a stamp); its
`.txt` is fine. Work from the `.txt` in `redacted\`.

`publish <folder> <destination>` copies the checked output out of the matter (redacted
copies where there are some, text otherwise), named `<original name> (redacted).<ext>`,
with a `redact-local.json` provenance file. A file that still holds values names.txt leaves
in on purpose is named `<original name> (partly redacted).<ext>`; relay the line saying how
many. **Don't open a published Word file, PDF or image** until the user says they have
looked at its pictures (OCR doesn't read handwriting or signatures); the published `.txt`
files are fine. Use it when the user wants the reviewed output
somewhere else, such as a project folder you can read or a folder they will send. It
refuses if `check` hasn't run since the last run, if names.txt changed since the run or has
unsaved NEW values, if the last check has findings that are neither fixed nor marked
reviewed, or if the destination is inside the matter: relay the reason and the fix. The
destination path is the user's to choose.

`check <folder> --ok F3 F7` (or a kind: `--ok neighbour`) marks findings reviewed: fine as
they are. It is for findings with no names.txt line; for the rest, the user comments the
line out instead. **Run it only with the ids or kinds the user names, after they say they have read
those findings in `check.txt`.** Never choose them yourself, and never mark findings to get
past `publish`. A marked finding reopens if it turns up somewhere new.

`clear <folder>` marks files cleared: the user has reviewed them, and from then on `check`
shows only what is new in them. It clears every waiting file that has no open finding;
`clear <folder> --as-is` also clears the files that have open findings, whose findings are
then not shown again for those files. A file or subfolder of the originals after the folder
limits it to that (use a path the user gave you; never list the input folder to find one).
**Run `clear` only on the user's word, like `check --ok`: after they say
the files are reviewed, and `--as-is` only after they say they have read the open findings
in `check.txt` and those are fine.** Never run it to shorten a list of findings, to get a
file into `_cleared.json`, or to get past `publish`. It refuses unless `check` has run on
the output as it is now; relay the reason. Relay its line (`Cleared: 12 files (58 cleared
in all). Still waiting: 2 files with 3 findings that need your eye.`).

A cleared file re-opens by itself when the original changes ("changed on disk"), when the
same file is read differently ("read differently"), or when something that was redacted in
it when it was cleared no longer is ("less redacted"). More redaction never re-opens it,
and neither does a value the user chose to leave in (a line they commented out in
names.txt, `=> KEEP`, a keep-list term): the run prints how many cleared files now show
such values, and you relay that line. Relay the line "Addresses keep to their own lines now"
too: those files show a page number, a year or a ZIP that an earlier version redacted with
the address under it, and the addresses have new placeholders. `check` and `run` print
`Files: 58 cleared (not listed), 2 new, 1 reopened (1 changed on disk, 0 less redacted, 0
read differently)`; relay it. Findings in a cleared file that were there when it was
cleared are counted, not listed; `check <folder> --all` lists them too.

`status <folder>` prints the Files line and "Needs your eye: N findings in M files" from
what the last run and check recorded. It reads no document and loads no model, so use it
to see where a matter stands instead of rerunning.

`exhibit` makes a court copy of an original document (PDF or image) with only GR 31(e)
identifiers removed (SSNs and account numbers to the last four, driver's licence numbers
withheld), into `_redact\court\`. Never open it. Relay its counts and pages; if it warns
that something hidden can still be read, tell the user not to file it yet. To name the
original without listing the input folder, use the path the user gave you.

`restore --court` makes a copy for filing (`<draft> - court copy.<ext>`): names come
back, but SSNs and card/account numbers are cut to their last four and driver's license
numbers are withheld (Washington GR 31(e)(1); set in `[court_filing]` in profiles.toml).
Relay its counts, and if it prints a WARNING about placeholders still in the text, tell
the user before they file. It's for drafts only; exhibits are filed from the originals.

Exit codes: 0 ok · 1 error · 2 bad arguments · 3 a network attempt was blocked (treat
the run as failed and tell the user) · 4 some files, or files attached to a PDF, couldn't
be read or written (the rest were written; the review sheet's Files table says which), an
earlier output couldn't be removed, or a redacted copy failed with an error · 5 `check` found
something to review (or couldn't read a redacted copy back), or
`exhibit` can still read something it hid. **If the CLI prints a WARNING about an earlier output, tell the user and don't
read the output folder until a rerun no longer shows it.** That file may carry an older,
less-redacted name.

**If the CLI prints a WARNING about Cyrillic read as Latin letters**, the Cyrillic OCR
model isn't installed and names in those images may be left in. Tell the user. Offer to
install the model (`scripts/fetch_ocr_models.py`, a one-time download that needs their OK)
and rerun. Don't read those files until a rerun no longer shows the warning, or the user
has checked them by hand.

Running on a subfolder or a single file uses the matter it belongs to (the CLI prints
which), so `run` the matter folder itself the first time. Such a run is checked like any
other, and the check looks at every output file in the matter. If it says names.txt gained
lines but only that file or subfolder was written again, run the whole matter before
anyone reads the other files: it is quick, because a rerun only redoes what changed.

A rerun prints `Files: 96 (3 new, 1 changed, 92 unchanged: 90 kept as they were, 2
rewritten)`: what it read and wrote again against the run before. Relay it. Kept files
are redacted exactly as a fresh run would redact them; `--no-cache` does everything again
and is only for when the user asks for it or a cache is suspected. In a focused review
(the `client` profile) the run prints `Possible misses: 4,120 values on the sheet; 17 new
and worth reading` instead of the count by level: the sheet lists open only the values not
seen in a cleared file that are likely or long numbers. Relay that line too; the values
themselves are in `review.html`, which you never open. If the matter already has a
`redacted` subfolder of the user's own, the run stops with exit 1 and asks them to rename
it.

The CLI's first line, the top of `review.html`, `_summary.json` ("build") and the first
line of each output file show the tool version, as `0.2.0 (b62ff95)`: the version, then
the git commit. `+changes` after the commit means the run used uncommitted code. Use it
when the user asks which version produced a run.

Profiles:
- `client` (default) is **opt-in for people**. `names.txt` lists every value the scan
  found: **people commented out, identifiers (numbers, addresses, emails, dates of birth)
  uncommented**. **A line commented out is left in the output** once the user has changed
  and saved the file. Until then, and for values a later run adds, everything listed stays
  redacted. So the output can contain real names and numbers the user chose to leave in:
  that is expected, not a leak to report. Matters from before 0.4.0 have their identifier
  lines commented out; `run --redact-identifiers` uncomments them all once. **Ask the user
  before using it**: it undoes any identifier they left in on purpose.
- In every profile, a page that reads as an ID card is blanked whole
  (`[WITHHELD-PAGE-ID]`), and so is any page a names.txt `PAGES` line names
  (`PAGES 6-7: Loan docs`, `PAGES ALL: licence scan`; the text after the colon matches the
  file's path). Relay the "Pages blanked whole" line. A user who wants pages withheld adds
  the PAGES line themselves (rule 9). When a page holds facts the case needs, suggest
  redacting its fields with `VALUE` lines instead of blanking it.
- A line the user types is read as a person and also matched word by word. For a value that
  isn't a person and that no detector found (an employer, an account or policy number, a
  credit score, an income), the user adds a `VALUE` line, which redacts the text exactly as
  typed and never splits it: `VALUE: Fakerton Widget Works => EMPLOYER`, or
  `VALUE: Credit score 712 => CREDIT-SCORE` so the number is redacted only beside its label.
  Without a role the placeholder is `[VALUE-n]`. Never suggest a plain line for such a value.
- `strict` redacts every detection whatever `names.txt` says. Voter data always uses it.
- `court-records` keeps judges, counsel and citations; still removes contact details and
  IDs.

Choosing a profile other than the default is the user's call. Ask; don't pick it yourself.

## Workflow

1. **Run** the CLI on the matter folder. Relay the counts and the paths it prints,
   including the two opt-in lines ("Left in (commented out in names.txt)" and "NEW,
   redacted until you change and save names.txt") and the "Check (run as part of this
   run):" section, with its "Files: ... cleared, ... new, ... reopened" line. The user doesn't need to write `names.txt` first: the run creates
   `<folder>\_redact\names.txt` and lists what it found. Every later run adds what it finds
   new, under a NEW heading.
   If the run says "an active CLIENT line was added", it took the first word of the
   folder name as the client's surname: tell the user to add the first name to that line,
   or delete the line if it is wrong.
   If the run says names.txt was "written before opt-in", the matter still redacts
   everything; `--convert` switches it, and that is the user's call.
2. **The user edits `names.txt`, the one list**: deletes the `# ` in front of each person
   to redact, adds a role after `=>` if they want one (`Jane Example => CLIENT`, so the
   output says `[CLIENT]` instead of `[PERSON-3]`), puts `# ` in front of any value to
   leave in (an identifier, or a line the run's check added), adds anything missed, and
   **saves**. Tell them plainly that what is commented out when they save will be in the
   output you read. They should not delete lines (a deleted value is listed again as new).
   One person per line: `Jane Example | @jexample | jane@example.com => CLIENT`.
   While the run still reports NEW values, don't read the output on the strength of an
   earlier review: ask the user to look at the NEW lines and save.
   `review.html` and `check.txt` are for looking things up (where a value appears, why
   something was kept); every change is made in `names.txt`. Harmless words that keep
   getting redacted can still go in `{{CONFIG_DIR}}/keep.txt` (all matters) or
   `_redact/keep.txt` (this matter), and possible-miss noise in
   `{{CONFIG_DIR}}/common-words.txt`.
3. **Rerun.** Placeholders stay stable across reruns. Repeat 2 and 3 until the run's check
   reports nothing open that the user wants fixed. For a finding still open that they
   confirm is (part of) a person or a known identifier, offer `adopt <id>`; one they have
   read and want left as it is, they mark: `check <folder> --ok <ids they name>`.
4. **The user tells you it's reviewed.** On that word, run `clear <folder>` and say that
   you did: it records the files they reviewed, so the next run doesn't ask about them
   again. If they reviewed only some of it, clear only that file or subfolder. Add `--as-is`
   only if they say the findings still open are fine as they are. Relay its line. Then read
   `<folder>\redacted\_cleared.json` and open the outputs it lists (rule 4). If files are
   still waiting, say how many and work from the listed ones; don't list the folder.
   Later, when a document is added: run again. The files already cleared stay cleared and
   are listed again once the run's check is done; only the new or reopened ones wait for
   the user. `status <folder>` shows where things stand without a run.
   - **Roles from context, without seeing names:** if people are still `[PERSON-n]`,
     propose roles from what the redacted text shows (`PERSON-4 → OWNER: signs the
     repair order as customer`). The user checks each against `review.html`. On their OK,
     run `roles` with the mapping, then rerun, then reread. One person under several
     placeholders (several `names.txt` lines): join them with `+`
     (`PERSON-1+PERSON-3+PERSON-5=MECHANIC`) and `roles` merges their lines into one.
     `roles` finds each line by the placeholder it produces now (then its note, then the
     key), changes all or nothing, keeps a `names.txt.bak`, and prints counts and line
     numbers only.
   - Something redacted that plainly isn't a person (a part name, `[PERSON-7] 6 hrs`):
     propose `PERSON-7=KEEP` the same way. It will appear in the output after the rerun,
     so the user decides.
   - If you find a name or identifier while reading that looks like it should have been
     redacted, it has already reached the model: say so at once (file, line, which
     fields). It may be one the user left in on purpose, so ask before changing anything.
     To redact it, use `check` + `adopt` or `roles <PLACEHOLDER>=` rather than handing
     the user instructions, and rerun. A value the scan never detected has no placeholder:
     the user adds it to `names.txt`: another spelling of a listed identifier after `|` on
     that identifier's line, a person on a line of their own, anything else as a `VALUE` line.
5. **Draft** with placeholders. Save the draft in `<folder>\_drafts\` (create it if it
   isn't there). Only that exact folder, at the top of the matter, is skipped: a draft
   saved anywhere else inside the matter would be read as a document on the next run.
   When the folder exists, `run` prints "Drafts folder: ... (not read as input)".
6. **Restore**: run `restore`, relay the counts and output path, and tell the user the
   restored file is theirs to open. For filing: `restore --court` for drafts, `exhibit`
   for original documents.
7. **Publish** when the user wants the reviewed output outside the matter: `publish
   <folder> <destination>`, after the last `check`. Relay the counts and paths it prints.
