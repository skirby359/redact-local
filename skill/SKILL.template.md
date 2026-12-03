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
   `review.html`, `manifest.json`, `run.log`, `check.txt`, `check.json`, the court
   copies in `_redact\court\` and the redacted copies in `_redact\copies\`. Don't `ls` the input folder either:
   file names can contain names. Don't run a recursive search from any folder that
   contains it. **There are two exceptions: the output folder, `<folder>\redacted\`**
   (rule 4), **and the drafts folder, `<folder>\_drafts\`** (rule 5).
   Go to each by its full path; never list the input folder to find
   it, and keep any search inside it.
2. **Run the CLI and report only what it prints**: counts and paths.
3. **Tell the user to open `review.html` themselves** and check it. Never open it.
4. **Read `<folder>\redacted\` only after the user confirms they've reviewed it, and
   after `check` has run on the latest output.** It holds text only. Reading
   `_summary.json` there is fine at any time (counts only). Use the "Output
   folder:" path the CLI printed. Matters run before 0.2.0 have an older copy beside the
   folder, `<folder> - redacted\`. When the CLI reports one, tell the user they can delete
   it, and don't read it: it's no longer updated.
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

## Commands

The CLI runs from its own venv, with `-I` so nothing in the current folder is imported:

```
"{{PYTHON}}" -I -m redact_local run "<folder or file>"
"{{PYTHON}}" -I -m redact_local run "<folder>" --profile strict
"{{PYTHON}}" -I -m redact_local run "<folder>" --profile court-records
"{{PYTHON}}" -I -m redact_local run "<folder>" --convert
"{{PYTHON}}" -I -m redact_local run "<folder>" --no-copies
"{{PYTHON}}" -I -m redact_local run "<folder>" --profile strict --suggest-names
"{{PYTHON}}" -I -m redact_local roles "<folder>" PERSON-4=OWNER PERSON-2=SHOP PERSON-9=KEEP
"{{PYTHON}}" -I -m redact_local restore "<draft.md|.txt|.docx>" --matter "<folder>"
"{{PYTHON}}" -I -m redact_local restore "<draft.md|.txt|.docx>" --matter "<folder>" --court
"{{PYTHON}}" -I -m redact_local check "<folder>"
"{{PYTHON}}" -I -m redact_local where "<folder>" PERSON-26 CLIENT
"{{PYTHON}}" -I -m redact_local adopt "<folder>" F4 F6
"{{PYTHON}}" -I -m redact_local exhibit "<original .pdf|.jpg|.png|.tif>" [--matter "<folder>"]
"{{PYTHON}}" -I -m redact_local publish "<folder>" "<destination>"
"{{PYTHON}}" -I -m redact_local profiles
```

`check` looks for what the run left in the output: known spellings from the key and
names.txt, a capitalized word beside a person's placeholder, a word of a person's name on
its own, identifier shapes, and names.txt problems. It prints finding ids (`F4`),
placeholders, names.txt line numbers and counts; the text is in `_redact\check.txt`, for
the user. Exit 5 means something is open (not fixed, not marked reviewed). `adopt <folder> F4` adds that finding's word to
the person's names.txt line (activating a commented one, which redacts that person). For a
"known value" finding on an address, phone or other identifier (`[ADDRESS-2]`), it adds the
form to that identifier's line instead: a run redacts every copy of each form on an active
identifier line, and every other copy of an identifier it redacts anywhere, in any case and
with any punctuation between the words. A finding from an identifier shape has no line;
the user adds it to names.txt. Values
the user left in on purpose are not findings; `check` prints how many. `where` prints the line a
placeholder is on now. Line numbers move when `roles` merges lines: look them up with
`where` before telling the user a line number.

Each run also writes a **redacted copy in the original format** of every Word file, PDF and
image, into the private `<folder>\_redact\copies\` (rule 1: never open it): placeholders
in the text, black boxes over what OCR read in pictures and scanned pages, metadata
cleared. `publish` is the only way they leave the matter. Relay the "Redacted copies",
"Withheld" and "Metadata fields cleared" lines. Tell the user how many pictures the copies
hold and that anything in them OCR didn't read is not redacted. A withheld copy wasn't
kept, because a redacted value could still be read in it, OCR read a scanned page or image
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
they are. **Run it only with the ids or kinds the user names, after they say they have read
those findings in `check.txt`.** Never choose them yourself, and never mark findings to get
past `publish`. A marked finding reopens if it turns up somewhere new.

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
which), so `run` the matter folder itself the first time. If the matter already has a
`redacted` subfolder of the user's own, the run stops with exit 1 and asks them to rename
it.

The CLI's first line, the top of `review.html`, `_summary.json` ("build") and the first
line of each output file show the tool version, as `0.2.0 (b62ff95)`: the version, then
the git commit. `+changes` after the commit means the run used uncommitted code. Use it
when the user asks which version produced a run.

Profiles:
- `client` (default) is **opt-in**. `names.txt` lists every value the scan found (people
  and identifiers), commented out. A value is redacted only when the user uncomments its
  line; **a line left commented out is left in the output** once the user has changed and
  saved the file. Until then, and for values a later run adds, everything listed stays
  redacted. So the output can contain real names and numbers the user chose to leave in:
  that is expected, not a leak to report.
- `strict` redacts every detection whatever `names.txt` says. Voter data always uses it.
- `court-records` keeps judges, counsel and citations; still removes contact details and
  IDs.

Choosing a profile other than the default is the user's call. Ask; don't pick it yourself.

## Workflow

1. **Run** the CLI on the matter folder. Relay the counts and the paths it prints,
   including the two opt-in lines: "Left in (commented out in names.txt)" and "NEW,
   redacted until you change and save names.txt". The user doesn't need to write
   `names.txt` first: the run creates `<folder>\_redact\names.txt` and lists what it
   found, **commented out**. Every later run adds what it finds new, under a NEW heading.
   If the run says "an active CLIENT line was added", it took the first word of the
   folder name as the client's surname: tell the user to add the first name to that line,
   or delete the line if it is wrong.
   If the run says names.txt was "written before opt-in", the matter still redacts
   everything; `--convert` switches it, and that is the user's call.
2. **The user edits `names.txt`**: deletes the `# ` in front of each value to redact, adds
   a role after `=>` for a person if they want one (`Jane Example => CLIENT`, so the
   output says `[CLIENT]` instead of `[PERSON-3]`), leaves the rest commented out, and
   **saves**. Tell them plainly that what stays commented out will be in the output you
   read. They should not delete lines (a deleted value is listed again as new). One
   person per line: `Jane Example | @jexample | jane@example.com => CLIENT`.
   While the run still reports NEW values, don't read the output on the strength of an
   earlier review: ask the user to look at the NEW lines and save.
3. **The user opens `review.html`** and fixes the lists. Possible misses are listed most
   likely first; point them at the "Likely" group (the run prints how many):
   - something real left in → add it to `_redact\names.txt`
   - something harmless redacted → add it to `{{CONFIG_DIR}}/keep.txt`
     (all matters) or `_redact/keep.txt` (this matter)
   - a "possible miss" that's just a word → `{{CONFIG_DIR}}/common-words.txt`
4. **Rerun** until the user is satisfied. Placeholders stay stable across reruns.
5. **Run `check`** on the matter and relay its summary and finding ids. It also reads the
   redacted copies back and searches their metadata; a finding in `copies\<file> [metadata]`
   is a value left in a copy's properties. If it finds
   something, the user reads `_redact\check.txt`. For a finding they confirm is (part of)
   a person, or a known address, phone or other identifier, offer `adopt <id>`; for one
   that isn't, `roles <PLACEHOLDER>=KEEP` or a keep list. Rerun and check again until it
   finds nothing the user wants fixed. What the user has read and wants left as it is,
   they mark: `check <folder> --ok <ids they name>`.
6. **The user tells you it's reviewed.** Then read `<folder>\redacted\`.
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
     the user adds it to `names.txt`.
7. **Draft** with placeholders. Save the draft in `<folder>\_drafts\` (create it if it
   isn't there). Only that exact folder, at the top of the matter, is skipped: a draft
   saved anywhere else inside the matter would be read as a document on the next run.
   When the folder exists, `run` prints "Drafts folder: ... (not read as input)".
8. **Restore**: run `restore`, relay the counts and output path, and tell the user the
   restored file is theirs to open. For filing: `restore --court` for drafts, `exhibit`
   for original documents.
9. **Publish** when the user wants the reviewed output outside the matter: `publish
   <folder> <destination>`, after the last `check`. Relay the counts and paths it prints.
