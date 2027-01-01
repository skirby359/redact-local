# redact-local

[![tests](https://github.com/skirby359/redact-local/actions/workflows/tests.yml/badge.svg)](https://github.com/skirby359/redact-local/actions/workflows/tests.yml)

De-identify a folder of documents **on this machine**, before Claude reads any of it.

Reading a file in a Claude Code session sends its contents to a hosted model. There is
no upload step and no safe peek. So when a matter folder holds records about other
people (screenshots, a PDF, emails), the documents have to be de-identified *locally*
first. This project is a Python CLI that does that, plus a Claude Code skill that tells
Claude how to use it without ever opening the originals.

Everything runs locally: [Presidio](https://github.com/data-privacy-stack/presidio)
(analyzer + anonymizer) with spaCy's `en_core_web_lg` model, PyMuPDF for PDFs, and
RapidOCR (bundled ONNX models) for images and scanned pages. The default keep lists and
citation patterns are tuned for Washington State legal work; the rest is general.

> **Redaction is never perfect. You are responsible for checking the output.** The tool
> finds most names and identifiers, lists what it isn't sure about, and makes fixing
> misses quick, but it will miss things: unusual names, garbled OCR, lowercase
> usernames. Review `review.html` and the output before you rely on it or share it. This
> is software, not legal advice, and it comes with no warranty (see [LICENSE](LICENSE)).

> **The skill is a working practice, not an enforced control.** Nothing technically stops
> a Claude session from opening the original documents. The skill's rules are what keep
> that from happening. An enforcement hook was considered and deliberately left out: it
> would get in the way when working with public records.

## Installing

Developed on Windows 11 with Python 3.13; the test suite also passes on Linux with
Python 3.11 (CI runs both). macOS should work but hasn't been tested.

Install from a clone, in editable mode. The keep lists and profiles in `config/` are meant
to be edited, and the tool reads them from the clone.

```
git clone https://github.com/skirby359/redact-local
cd redact-local
python -m venv <venv>          # put it outside any synced folder (Dropbox, OneDrive): the model is ~400 MB
<venv>/Scripts/python -m pip install -e ".[docx]"         # <venv>/bin/python on macOS/Linux
<venv>/Scripts/python -m pip install https://github.com/explosion/spacy-models/releases/download/en_core_web_lg-3.8.0/en_core_web_lg-3.8.0-py3-none-any.whl
<venv>/Scripts/python scripts/install_skill.py            # optional: the Claude Code skill
<venv>/Scripts/python scripts/fetch_ocr_models.py         # optional: OCR for Russian/Ukrainian/Belarusian text
```

The bundled OCR model reads Latin and Chinese script only. Cyrillic in a screenshot comes
out as lookalike Latin ("npoeKToB" for "проектов"), and names in it aren't caught.
`fetch_ocr_models.py` downloads the PP-OCRv5 East Slavic recognition model (7.9 MB, from
the RapidOCR project's ModelScope repository), checks it against a pinned SHA256, and
saves it in `<venv>/share/redact-local/models` (`REDACT_LOCAL_MODELS` overrides the
folder). Runs never download it: the network guard stays on. Without it, a run counts the
lines that look like misread Cyrillic and warns you to check those files by hand.

### OCR models

`ocr_models` in `config/profiles.toml` picks the models that read scanned pages, pictures
in Word files and screenshots:

| `ocr_models` | Runs on | Model files | |
|---|---|---|---|
| `"pp-ocrv3"` (default) | rapidocr-onnxruntime | inside the package | what every run before this setting used |
| `"pp-ocrv6-small"` | RapidOCR 3 | 31 MB, fetched once | recommended |

To switch:

```
<venv>/Scripts/python -m pip install -e ".[ocr-v6]"
<venv>/Scripts/python scripts/fetch_ocr_models.py --models cyrillic pp-ocrv6-small
```

then set `ocr_models = "pp-ocrv6-small"` under `[defaults]`. The files come from the
RapidOCR project's model repository on ModelScope (tag v3.10.0), are checked against
SHA256 values pinned in `src/redact_local/ocrmodels.py` when downloaded, and again when a
run loads them. A run never downloads them. If a file is missing or differs, the run stops
before reading anything and says what to fetch: it never falls back to pp-ocrv3, which
would read the files differently. The models are Apache-2.0 (PaddleOCR,
converted by RapidOCR). The `ocr-v6` extra adds `rapidocr` 3.x and `opencv-python-headless`
beside the `opencv-python` that rapidocr-onnxruntime brings. Both provide `cv2`; keep them
at the same version.

Changing `ocr_models` reads every file again on the next run, OCR included (the text cache
is keyed by the models), and files you have cleared re-open where the new models read them
differently.

**PP-OCRv6 has no Cyrillic letters.** It doesn't misread a Cyrillic word as lookalike
Latin, as PP-OCRv3 does: it drops it, leaving the spaces and punctuation around it. A line
that comes out like that is re-read with the East Slavic model (fetch `cyrillic` with the
set), and counted as unread Cyrillic with the usual warning if that model isn't installed.

What the sets read differently was measured on synthetic pages: three car-deal forms
(6–7 pt labels over typed values, then fine print), two pages of 6–7 pt two-column fine
print, a letter and an itemization table. Each was rendered at 300 DPI and degraded nine
ways: clean, scanned at 200, 150 and 100 DPI, blurred, skewed 2°, faint, fax quality
(200×100 DPI, black and white) and phone-photo quality (150 DPI, blur, noise, JPEG). That
makes 63 pages and 60,003 words. Every word was compared with the known text.

| | pp-ocrv3 | pp-ocrv6-small |
|---|---|---|
| Words missed or misread | 35% | 4.4% |
| Words run together ("thebuyeragrees") | 2,220 | 98 |
| OCR words that aren't in the text | 6,436 | 2,195 |
| ... of them capitalized, the shape spaCy takes for a name | 759 | 189 |
| Pages with a line under 0.80 confidence (its copy withheld) | 55 of 63 | 11 of 63 |
| Seconds per page, CPU (7 of the pages) | 12.2 | 8.2 |

Fax-quality pages stay hard (pp-ocrv6-small misses 31% of their words). Without them
pp-ocrv6-small misses 1% of words, against 30% for pp-ocrv3. The times are the faster of
two reads of each page on a 12-thread CPU that other programs were also using; they
compare the sets, not machines. PP-OCRv6 medium and tiny were measured too and aren't
offered: medium missed up to 37% of the words on blurred, faint and phone-photo forms,
where small missed at most 7%, and took four times as long; tiny misread twice as many
words as small. The measurement scripts are in `scripts/ocr_bench/`.

`install_skill.py` writes `skill/SKILL.md` from the template with your venv's Python path
and links it into `~/.claude/skills/redact-local` (a junction on Windows, a symlink
elsewhere; `--copy` to copy instead). Start a new Claude Code session and `/redact-local`
is available.

Don't install Presidio's cloud extras (azure-ai-language, ahds, langextract,
transformers, gliner); this tool doesn't use them and they talk to remote services.

Below, `redact-local` means `<venv>/Scripts/python -I -m redact_local` (or the
`redact-local` command if the venv is active). `-I` keeps Python from importing anything
from the current folder.

## The workflow

```
run → edit names.txt → save → run → ... (until the run's check finds nothing open)
    → Claude reads the "redacted" folder → Claude drafts with placeholders → restore
                                         → publish the redacted copies elsewhere
```

There is one list to edit, `names.txt`, and one command to repeat, `run`.
`review.html` and `check.txt` are there to look things up in, not to edit.

1. **Run** (or ask Claude to, via the skill):
   ```
   redact-local run "C:\path\to\matter"
   ```
   It prints counts and paths, nothing else. Besides the text output it writes a redacted
   copy of each Word file, PDF and image in its own format to the private
   `<matter>\_redact\copies\` (see [Redacted copies](#redacted-copies-in-the-original-format)).
   Every value it found goes into `<matter>\_redact\names.txt`: **people commented out,
   identifiers (numbers, addresses, emails, dates of birth) not**. Until you save the
   file, all of it is redacted (see [Opt-in: you choose what is redacted](#opt-in-you-choose-what-is-redacted)).
   Then the run **checks its own output** (see [Check before reading](#check-before-reading)):
   anything it left in that looks like a name or an identifier (an OCR spelling of a
   listed address, a surname beside `[PERSON-3]`, a date of birth OCR ran into its label)
   is written into `names.txt` too, **uncommented**, and the output is written again.
   OCR and what the model found are cached in `_redact\cache\`, and an output or copy that
   would come out the same is kept, so the second pass, and every rerun, is quick (see
   [Reruns](#reruns-only-what-changed-is-done-again)).
   ID-card pages (a driver's licence, a passport) are blanked whole.
2. **Edit `names.txt` and save.** Uncomment each person to redact (a role is optional:
   `=> CLIENT`). Put `# ` in front of any value to leave it in. Add what the run missed,
   one per line. To blank pages whole, add a `PAGES` line (`PAGES 6-7: Loan docs`). **What
   is commented out when you save is left in the output.**
3. **Rerun.** Placeholders don't change between runs, so nothing you've already read goes
   stale. Repeat 2 and 3 until the run's check reports nothing open. Possible misses
   that need your eye are in `<matter>\_redact\check.txt` and `review.html`; to act on one,
   edit `names.txt`. The keep lists still work for harmless words that keep getting
   redacted: `config\keep.txt` (all matters), `config\keep.local.txt` (all matters, never
   committed) or `<matter>\_redact\keep.txt` (this matter).
4. **Tell Claude you've reviewed it**, or run `redact-local clear "C:\path\to\matter"`
   yourself. Clearing records the files you reviewed, so a later run (a new document, a new
   name) asks you only about what is new (see
   [Cleared files](#cleared-files-scan-a-document-once)). Claude then reads the cleared
   files in `<matter>\redacted\`.
5. **Claude drafts using the placeholders** (`[CLIENT]`, `[PERSON-2]`...), then you (or
   Claude) run `restore` to get the real-name version, which Claude doesn't open:
   ```
   redact-local restore "draft.md" --matter "C:\path\to\matter"
   ```
   To file an original document as an exhibit, `exhibit` makes a court copy of it with
   only GR 31(e) identifiers removed (see [Exhibits](#exhibits)).
6. **Publish** the reviewed, checked output to a folder outside the matter (see
   [Publish](#publish)):
   ```
   redact-local publish "C:\path\to\matter" "C:\path\to\project\work"
   ```

## Folders

For a matter folder `X`:

| Path | What | Who reads it |
|---|---|---|
| `X\` | your originals (never modified) | you |
| `X\_redact\names.txt` | people to remove (the first run suggests, you confirm or write it) | you |
| `X\_redact\keep.txt` | optional per-matter keep list | you |
| `X\_redact\key.csv` | placeholder → original value (persistent) | you, and `restore` |
| `X\_redact\review.html` | the review sheet (contains originals) | you |
| `X\_redact\manifest.json`, `run.log` | bookkeeping; the log can hold file names and tracebacks | you |
| `X\_redact\check.txt`, `check.json` | what `check` found, with the text (`adopt` reads the json) | you, and `adopt` |
| `X\_redact\check-ok.json` | findings you marked reviewed (`check --ok`), as hashes | the tool |
| `X\_redact\cleared.json` | the files you cleared (`clear`), by their original names: hashes, text offsets and times, no text | the tool |
| `X\_redact\cache\` | the text each source file gave (OCR included), so a rerun doesn't read it again, and in `cache\copies\` the text each redacted copy gave when it was read back. Holds original text; a file that changed is read again, and so is every file when the way files are read changes (`EXTRACT_SCHEMA` in `extract.py`, or another OCR model). A new version of the tool alone doesn't. In `cache\model\`: what the model found in each text, as positions and labels (no words), so a rerun doesn't run the model over it again | the tool |
| `X\_redact\court\` | court copies of original documents made by `exhibit` (names stay) | you |
| `X\_redact\restored\` | restored copies of drafts that sat in the output folder | you |
| `X\_redact\copies\` | a redacted copy of each Word file, PDF and image in its own format. They leave the matter only through `publish` | you |
| `X\redacted\` | one `.txt` per source file, plus `_summary.json` (counts only) and `_cleared.json` (the outputs you have cleared that have nothing open, by their redacted names, and how many files wait). Text only | Claude, after you've reviewed: the files `_cleared.json` lists |
| `X\_drafts\` | optional: drafts written with placeholders, and the restored copies made from them. A run never reads this folder as input | Claude (the drafts); you (the `- restored` and `- court copy` files) |
| `X\_public\` | optional: documents already on the public record (filed pleadings, recorded instruments, published notices). You put them there. A run never reads this folder as input and nothing in it is redacted | you and Claude, as they are |

Output file names are redacted too (`Jane_Example notice.pdf` → `[CLIENT] notice.pdf.txt`,
and `_redact\copies\[CLIENT] notice.pdf`), including subfolder names. No picture reaches the
output folder: it holds text only. A run never reads `X\redacted\` or `X\_redact\` as
input.

If `X` already has a `redacted` folder of your own, the run stops and asks you to rename
it, rather than mixing your files into the folder Claude reads.

Before 0.2.0 the output went beside the matter, in `X - redacted\`. A run leaves that
folder alone and prints its path. Delete it when you no longer need it.

A file or subfolder is treated as part of its matter, which is the nearest folder at or
above it that has a `_redact` folder: after a first `run "X"`, `run "X\emails"` or
`run "X\notice.pdf"` uses `X\_redact` and writes into `X\redacted\`, leaving the
outputs for the rest of the matter alone. The CLI prints the matter folder it used.

**Which version ran?** The CLI's first line, the top of `review.html`, `_summary.json`
(`"build"`) and the first line of each output file show it as `0.2.0 (b62ff95)`: the
version, then the git commit when the tool runs from a checkout. `+changes` after the
commit means `src\` or `config\` had uncommitted changes. `redact-local --version` shows
the same thing.

Before detection the text is normalized so variants can't slip past: Unicode NFKC
(ligatures, fullwidth letters), soft hyphens and zero-width characters removed, curly
quotes straightened, `\r\n` made `\n`, and words hyphenated across a line break rejoined.
So the output text can differ from the source in those small ways.

**Tip:** the matter folder's own path is visible to Claude (it's in the command). Name
matter folders without personal names where you can (`2026-014 account notice`, not
`Jane Example`).

## names.txt

```
# One person per line. Aliases separated by |. Optional role after =>.
Jane Example | Janie | @jexample | jane@example.com => CLIENT
Pat Staffer => STAFF
Sam Staffer => STAFF
Lee Witness
```

- With a role: `[CLIENT]`, and their email/handle/phone become `[CLIENT-EMAIL]`,
  `[CLIENT-HANDLE]`, `[CLIENT-PHONE]`. Two lines with the same role are numbered:
  `[STAFF-1]`, `[STAFF-2]`. Numbers stick to the person, so adding someone later never
  renumbers anyone. Without a role: the next `[PERSON-n]`. A role must start with a
  letter and can't be a built-in category (`PERSON`, `EMAIL`, `ADDRESS`...); the run
  stops and names the line if it is.
- Matching ignores case. For `Jane Q. Example` it also matches `Jane Example`,
  `Example, Jane`, `J. Example`, `jane_example`, `JaneExample`, `Example2`, `the
  Examples`, and `Jane` / `Example` on their own. Which variants are generated is
  `name_variants` in `config/profiles.toml`.
- Suffixes (`Jr.`, `Sr.`, `III`, `Esq.`) are ignored when building variants, an entry can
  be written `Example, Jane`, and each half of a hyphenated surname (`Example-Smith`)
  also matches on its own.
- A one-word variant that is an ordinary English word (`Grant`, `Will`) only matches
  when capitalized. One that is on the keep list (`Washington`) is skipped.
- names.txt wins over the keep list. In the `court-records` profile, a legal citation
  wins over names.txt: `State v. Example, 123 Wn.2d 456` stays as written because
  published case names are public record. The prose mentions are still redacted.
- `restore` puts back the first alias on the line. **To correct a name, put the right
  spelling first and keep the old one after a `|`**, then rerun and run `restore` again:
  `Jane Example | Jane Exampel => CLIENT`. The placeholder stays the same, so drafts
  written with it restore the corrected name. The run says which placeholders changed and
  on which line. A name that only gets fuller (`Example` to `Jane Example`) also keeps the
  placeholder of its role.
- If the old spelling is no longer on the line, the tool can't tell a correction from
  another person, so the line gets a new number (`[CLIENT-2]`) and the run says so. Drafts
  that use `[CLIENT]` still restore the old name. If it is the same person, add the old
  spelling after a `|` and rerun: both placeholders then restore the corrected name.
- A line starting with `#` is a comment, and so is anything after ` #` on a line
  (`Jane Example => CLIENT   # met 3/2`).

### Opt-in: you choose what is redacted

The default `client` profile is opt-in for people. Every run lists each value the
detectors found that `names.txt` doesn't list yet, grouped by kind (government and
account numbers first, then people, emails, phones, addresses, vehicles, other).
**People are listed commented out; identifiers are listed uncommented**, so they are
redacted unless you keep them:

```
# Government and account numbers:
219-44-6012 =>                            # [SSN-1], 1 mention in 1 file
# People:
# Jane Example =>                         # [PERSON-1], 7 mentions in 3 files
# Phone numbers:
(206) 555-0142 =>                         # [PHONE-1], 2 mentions in 2 files
```

- **Delete the `# ` to redact** a person. Their line is then a names.txt entry like any
  other (role, aliases, variants).
- **Put `# ` in front to leave a value in.** An identifier's line is matched by its
  `# [PHONE-1]` note, so leave the note in place.
- **A line commented out when you save is left in the output.**
- **Until you save, everything listed stays redacted.** The same goes for values a later
  run adds (under a `# NEW on <date>` heading, one per run however many passes it makes):
  redacted until you save the file again.
  The run prints how many are waiting. The tool tells your save from its own by a hash
  kept in `_redact\names.state.json` (placeholders only, no values); its own writes
  (the run's check, `roles`, `adopt`) don't count as your save.
- **Other spellings go on their value's line.** When the run's check finds a listed value
  written another way (OCR, capitals, run together), it adds that spelling to the value's
  own line, which keeps its state: an active line redacts it, a commented-out line leaves
  it in. A new name part or identifier shape gets a new, uncommented line under a
  `# FOUND BY CHECK` heading.
- **Don't delete lines** you don't need: a deleted value is listed again as new.
- A names.txt match is always redacted. `=> KEEP` still works and means the same as
  leaving the line commented out.
- **Matters from before 0.4.0** have their identifier lines commented out, and saved that
  way they are left in. `run --redact-identifiers` uncomments every commented-out
  identifier line once (people's lines are not touched; a `names.txt.bak` is kept). Set
  `identifiers_redacted = false` in `profiles.toml` to list identifiers commented out as
  before.

**Pages blanked whole.** A page that reads as an ID card (a short page with a licence,
passport or ID-card title and at least three of its field labels) is replaced in the
output by `[WITHHELD-PAGE-ID]`; turn that off with `withhold_id_pages = false`. To blank
other pages, add a line to `names.txt`:

```
PAGES 6-7, 9: Loan docs        # pages 6, 7 and 9 of each file whose path contains "Loan docs"
PAGES ALL: licence scan        # every page of those files
```

The part after the colon is matched against the file's path inside the matter, ignoring
case. A blanked page reads `[WITHHELD-PAGE]` in the output, has no row in the key, and is
not checked: nothing of it is left to check.

**Values typed by hand.** A line you type yourself is read as a person, and a person's
name is also matched word by word (`Example` alone). For anything else that no detector
found, such as an employer, an account or policy number, or an amount, use a `VALUE` line. It
redacts the text as typed, in any case and with up to three spaces or punctuation marks
between its words, and never splits it:

```
VALUE: Fakerton Widget Works | FAKERTON WIDGET => EMPLOYER   # [EMPLOYER]
VALUE: Credit score 712 => CREDIT-SCORE                      # only "credit score 712", not every 712
VALUE: FK0099123                                             # [VALUE-1]
# VALUE: Odometer 712 miles                                  # commented out: left in
```

- Several forms of one value go on one line after `|`; they share the placeholder.
- A role after `=>` names the placeholder; without one it is `[VALUE-n]`. `=> KEEP` adds the
  forms to this run's keep list.
- To redact a number only where it follows its label, type the label with it. A bare number
  is redacted everywhere it appears.
- Leave out a `#` inside the value (`Policy 123`, not `Policy #123`): ` #` starts a comment.
  The `#` in the text is still matched, as punctuation between the words.
- `restore` puts back the first form.

**The client is seeded from the folder name.** A new matter in a folder named by date
and matter (`26.03.14ExampleLease`) gets an active `Example => CLIENT` line on its first
run: the first word after the date, unless it is an ordinary English word. Every form of
that surname is then redacted from the start (capitals, run together, OCR-garbled). Add
the first name to the line, or delete the line if the word isn't the client's surname.
Turn it off with `seed_client_from_folder = false` in `profiles.toml`.

**Capitals.** Names printed in capitals on forms (`JANE EXAMPLE`) are found by reading
all-capitals words a second time with ordinary casing. In OCR'd text, a street address
with every space lost (`1234EXAMPLEPLUNIT5`) and a ZIP+4 glued to its city and state are
found too.

A matter that was run before opt-in keeps redacting everything, and the run says so.
`run --convert` switches it: identifiers are listed, and everything stays redacted until
you save `names.txt`.

`--profile strict` is the old behaviour: every detection is redacted whatever
`names.txt` says, and only people are suggested. The rest of this section describes
`strict` and `court-records`.

### Suggested names (strict and court-records)

While `names.txt` is new, or still the untouched blank template, a run adds the people
the model found to it, **commented out**, under a "Suggested by redact-local" header:

```
# Jane Example =>                         # [PERSON-1], 7 mentions in 3 files
# Pat Staffer =>                          # [PERSON-2], 2 mentions in 1 file
```

Nothing changes until you delete the `# ` at the start of a line. Then the person is a
names.txt entry like any other: add a role after `=>` (`Jane Example => CLIENT`) or leave
it empty to keep the `[PERSON-n]` shown, and all their variants (`Jane`, `Example, Jane`,
`J. Example`...) are matched on the next run. Mentions that already share a placeholder
(`Jane` linked to `Jane Example`) are one suggestion, spelled the fullest way the scan
saw. A suggestion that isn't a person (a business or place the model mistook) can stay
commented out; to stop it being redacted, add it to the keep list.

Once you've edited `names.txt`, runs leave it alone. `run --suggest-names` adds people
found since (a new document, say) who aren't on any line yet, commented out, below
your own lines, which it never changes: one `# More found on <date>` heading per run, however
many passes it makes. The CLI prints only how many it added.

**Not a person?** The model sometimes calls a part name (`Dexron VI`) or a line of work
notes (`Trans 6 hrs`) a person. Mark the suggestion `Dexron VI => KEEP`: the next run
adds it to this matter's keep list, so it stays in the output, and it isn't suggested
again. (Leaving it commented out keeps it redacted.)

Some mistakes are never suggested at all, so the list you check is mostly people:
- form and header labels (`Email`, `Full Name`, `Phone:`)
- code names built from ordinary words (`IsChecked`, `UseLayoutRounding`)

Real names with an inner capital still are (`McDonald`, `DeShawn`, `JaVale`). The model
may still redact these labels and code names, which is harmless; they just aren't put
in front of you. Technical terms it trips on, like "Deep Packet Inspection", go in
`config\keep.txt` so they stay in the output.

### Setting roles by placeholder

```
redact-local roles "C:\path\to\matter" PERSON-4=OWNER PERSON-2=SHOP PERSON-9=KEEP PERSON-5=
```

Sets roles in `names.txt` without anyone typing a name, which is what lets Claude
propose roles from the redacted text (`[PERSON-4]` signs the repair order as the
customer, so OWNER) while the names stay on your machine. Each placeholder is found by
the active line that produces it now, then by a commented line's suggestion note, then
by any spelling `key.csv` has for it; someone in the key but on no line is added. One
person spread over several lines (and so several placeholders) is merged into one line
with `+`: `PERSON-2+PERSON-22+PERSON-27=OWNER` keeps every spelling as an alias, puts the
plainest full name first (what `restore` puts back) and drops form labels swept into a
name ("... Address"). The previous file is kept as `names.txt.bak`. `=KEEP` marks it not a person; an empty role (`PERSON-5=`) makes the
line active without one. All or nothing: if a placeholder can't be found, or a role isn't
valid, nothing is written. It prints counts and line numbers. Rerun to apply.

## What gets detected

**Redacted by default** (the `redact` list in `config/profiles.toml`):

| Category | How |
|---|---|
| PERSON | spaCy NER via Presidio, plus names.txt |
| EMAIL, PHONE | Presidio (plus a US phone regex as a backstop) |
| HANDLE | `@handles`; usernames in profile URLs (`github.com/<user>`, `x.com/<user>`, `linkedin.com/in/<user>`...) become `github.com/[HANDLE-1]`. Site pages like `github.com/settings` are left alone. |
| SSN, DRIVER-LICENSE, CARD, IBAN, IP | Presidio (plus Washington's `WDL…` licence format) |
| ADDRESS | custom regex for US street addresses and PO boxes (Presidio has none), with a unit after the street in any case ("apartment 4B", "Apt 5", "#12"), and a ZIP+4 after a state ("WA 98105-4321"). City, state and five-digit ZIP stay. |
| DOB | custom: a date next to "DOB", "date of birth", "born"... |
| TICKET | custom: numbers after ticket / case / account / order / reference..., and `#1234567` |
| VIN | custom: 17-character vehicle identification numbers that pass the check digit, or follow "VIN"; and a 13-18 character code beside a "VIN" label (same line or the next), which is how OCR garbles a VIN on a repair order |
| PLATE | custom: a licence plate beside a "License plate", "Plate", "Tag" or "License No." label (on its line, or first on the next line when the label ends its line); not after "driver's" |

**Email header display names**: in `From:`, `To:` and `Cc:` lines, a display name before an
address (`"Example, Jane (J.)" <jane@x.com>`) is redacted whole as a person, because the
model often takes only one half of a "Last, First" name. A display name with a business
word (Inc, LLC, Law, Auto, Repair, Brake, Bank, Support, Notifications...) or made only of
ordinary words is left to the other detectors.

**What the model tags as a person is trimmed** before it gets a placeholder. Form labels at its
ends (Buyer, Co-Buyer, Purchaser, Phone, Signature, Date...) come off while two words are left,
so "Quentin Fakerton Co-Buyer" gets the same placeholder and names.txt line as "Quentin
Fakerton". A detection made only of labels ("Purchaser's Signature") is dropped. A number run into
either end comes off. In typed text, a "name" made only of one- or two-letter lower-case scraps
("de", "la el"), which a PDF text layer that splits its words apart produces, is dropped too.
A first name that is also a word ("Miles", "Will") is the word right after a number ("60,000 Miles").

**OCR'd text** (photos, scanned pages, and pictures inside Word files, on PDF text pages and in
email bodies) gets three more rules, because handwriting and photographed forms defeat exact matching:

- A form field with a label in capitals ("NAME", "CUSTOMER", "ADDRESS", "STREET") has the
  rest of its line redacted, as a person or an address. Anywhere, a label with a colon
  ("Name: ...", "Address: ...") does the same.
- A `names.txt` name the OCR misspelled is matched: one edit away (two for names of 7+
  letters; names of 5 letters or fewer must keep their first letter), including words the
  OCR ran together ("QuentinExampel") or split ("Exam ple"). Ordinary English words never
  match, so "Grand" is never a misreading of "Grant"; two ordinary words side by side count
  as a split name only when joined they are the name exactly and the first has a capital.
- Anywhere, typed text included, the word right before or after a `names.txt` name match
  (same line, capitalized, not an ordinary word) is matched the same way against the listed
  names, whole words only: "Jane Exampel" is redacted as Jane Example. The run prints
  `Misspellings of listed names redacted: N (M in typed text)`.
- Anywhere, a multi-word `names.txt` name run into the next word ("ToJaneExample") is
  matched at the lowercase-to-capital break.
- Anywhere, a one-word `names.txt` name (a first name or surname alone, three letters or
  more, capitalized) is matched inside a run-together word where the word was plainly
  several words: at a lowercase-to-capital break with a capital, digit or the end after it
  ("JaneWorkCell", "ManagerForJane"), before a possessive ("Jane'scar"), or before a
  short word such as "and" or "with" when the rest also reads as ordinary words and there
  is another capital in the word or a break before the name ("PatandJane", "askJaneat").
  Text read from phone screenshots loses its spaces this way. Not matched: a word that
  merely contains the name ("Patrick" for Pat, "Janeville"), a name after a prefix
  ("McDonald" for Donald), a real word ("Markdown" for Mark), and all-capitals runs.
  **A name that isn't in `names.txt` is not found this way**, and the language model rarely
  finds one inside a run-together word either: check screenshots by eye.

Street addresses also match with a lowercase street type ("1234 N Example lane") after a
capitalized street name, and run together with capitalized street words
("1234NExampleDr", "Home1234ExampleLn"), which `check` reports as an identifier shape too.

An address can wrap onto a second line, but it doesn't take in the lines above it. A page
number, the year of a letter's date, or the ZIP that ends the entry above in a list of
addresses stays in the output, so a footer has one placeholder on every page. A recipient's
name between the date and the street is redacted as a person whether or not the model finds
it. Any other number above an address (a unit, an account, part of a phone number) is
redacted with the address, as is a number whose address doesn't stand on lines of its own.

Email addresses are also matched in two damaged forms:

- written with spaces they don't have ("jane @ example. com"), as a mail client's preview
  line or OCR can leave them. Only before a common lowercase ending (com, net, org, edu,
  gov, mil, law, info, biz, us), so "see you @ noon. We left" is not one;
- cut off by the edge of a picture or page: "jane.example@exa" or "jane.example@" at the
  end of a line, and "<jane.exa" at the end of a line, where the angle bracket never
  closes.

A cut-off address gets its own `[EMAIL-n]`: the tool doesn't know which whole address it
was. **An address cut off anywhere else, or spaced out inside its words ("ja ne @"), is
not found**: check screenshots of email by eye.

**Cyrillic text** (Russian, Ukrainian, Belarusian). The English model can't read it, so
names are found by capitalization, which in these languages marks proper nouns:

- Two or more capitalized words together ("Квентин Фейкертон"). At the start of a
  sentence the first word isn't redacted unless it looks like a name (in "Привет
  Тимофей", "Привет" stays); a run that fills its whole line (a signature) is redacted
  whole.
- A common first name or short form in any case form ("Тимофею", "Анны", "Сергею").
  Names that are ordinary words (Вера, Надежда, Любовь, Роман) are left out.
- Mid-sentence, a capitalized word with a surname ending (-ов, -ева, -ин, -ский, -енко,
  -чук...), and anywhere, a patronymic (-ович, -евна...). A few cities with those endings
  (Киев, Ростов...) are spared.
- What the English model tags as a name in Cyrillic text is cut down to its capitalized
  words, since it also tags lowercase Russian words.

In OCR'd images, lines that look like misread Cyrillic are re-read with the East Slavic
model if it's installed (see [Installing](#installing)). A Latin word inside such a line
keeps the default model's reading, and stray look-alike letters are made to match the
word's script. names.txt entries can be written in Cyrillic. Places caught by these rules
are over-redaction, not a leak.

**Kept by default:** organizations, city/state-level places, ordinary dates, legal
citations (reporter and statute parts always: `123 Wn.2d 456`, `RCW 9A.04.110`, WAC,
U.S.C., C.F.R., court rules), and anything on a keep list. The citation patterns are
adapted from [wa-cite-check](https://github.com/skirby359/wa-cite-check).

Kept orgs and places still appear under "Possible misses" when they aren't on a keep
list, because a person mislabeled as a place is the classic miss.

**A person inside a business name** (`client` profile, `redact_possessive_names`): the
model calls "Jane's Truck Repair" an organization, so it would be kept whole. The
possessive name in a kept org or place is redacted: `[PERSON-1]'s Truck Repair`. In file
and folder names, which have no sentence around them, any capitalized possessive counts
(`Jane's truck invoice`). Ordinary words (`Driver's`, `Children's`, `Owner's`) and
keep-list terms are left alone. A business named after someone without a possessive
("Example Auto") is still kept: add the person to `names.txt`.

**First names that are also ordinary words** (Will, Hope, Grace, Mark, Bill, Joy...):
the model often reads them as the word, and "Possible misses" skips ordinary words. So
they get their own rules, in every profile.

They are redacted where a name goes:
- after a greeting or header label ("Hi Will,", "Dear Grace,", "From: Will");
- alone on the line under a closing ("Best,\nHope");
- capitalized mid-sentence ("Bill and Will said", "I spoke with Joy");
- at the start of a sentence with a comma or a "said"-type verb after ("Will, please...",
  "Hope wrote...").

They are left alone where they're the word:
- at a sentence start otherwise ("Will you...", "Hope this helps");
- after "the/a/your/last..." ("the Bill of Sale", "Last Will and Testament");
- before "of", a number, or a place or company word ("Grant County", "Rose Garden").

Alone on a line with no closing above, one is listed as a possible miss. The word list is
`WORD_NAMES` in `detect.py`. Lowercase ("hi will,") isn't caught.

**Metadata is never read.** Only text goes to the text output: PDF page text and OCR, image
OCR, DOCX body, tables, content controls, text boxes, every header and footer, footnotes,
endnotes, comments and the text in its pictures (tracked changes accepted: deleted text is
left out), and email headers and body. PDF document properties (author, title), image EXIF
(camera, GPS) and DOCX properties (author, last modified by) are not extracted. The redacted
copies have them cleared (see [Metadata](#metadata-in-the-copies)).

## Redacted copies in the original format

Each run also writes a redacted `_redact\copies\[CLIENT] notice.pdf` to go with
`redacted\[CLIENT] notice.pdf.txt`: the document in its own format, from the same decisions
as the text. Word files (`.docx`), PDFs and images get copies; emails and text files don't
(their `.txt` is the copy). The copies stay in the private `_redact\copies\` so that the
folder Claude reads holds text only; `publish` is the only way they leave the matter.

- **Word**: each value is replaced by its placeholder in the body, tables, every header and
  footer, footnotes, endnotes, comments, text boxes, content controls, field codes and
  `mailto:` links. A value split across runs ("**Quen**tin Example") goes into the run it starts
  in, keeping that run's formatting; so does one that runs over several paragraphs, as an
  address block does. Tracked changes are accepted, so deleted text is gone.
  Pictures get black boxes, labelled with the placeholder, where OCR read a redacted value.
- **PDF**: pages with a text layer get true redaction: the text under each box is removed,
  not covered, and picture pixels under it are blacked out. Each box is labelled with its
  placeholder. Scanned pages get black boxes from the OCR and are then **flattened to a
  picture**, so no hidden text survives. So do pages read as scanned pages because they are
  a searchable scan's or their text layer is split into scraps or can't be read (see below); such a page is
  also boxed wherever its own text layer holds a redacted value, so a name the scanner read
  where RapidOCR misread it is still covered. Attachments, comments, form fields, links,
  bookmarks, thumbnails and JavaScript are removed.
- **Images**: black boxes from the OCR, saved without EXIF or other metadata.

**Every occurrence is redacted.** The copy finds each value the run redacted in that file
wherever it appears, so it can redact a little more than the text did: a first name that
is also a word ("Will") where the text kept the word, or a case name inside a citation in the
`court-records` profile. Values you left in (opt-in) stay in.

**The copy hides what the text hides.** One redaction in the text can cover a long stretch: a
page number, blank lines and the address in the footer, or the year of a letter's date, the
recipient's name and their street. The copy looks for each stretch as the text had it, blank
lines included, and a Word file is searched as one text rather than paragraph by paragraph. It
also takes out the values the matter knows (`key.csv` and `names.txt`, the same list `check`
uses) wherever this file's text output doesn't show them, link targets and field codes
included. Before `COPY_SCHEMA` 3 a copy could miss such a stretch, keep the name or address in
it and still be counted as written; only `check` reported it, and only when the value was a
known one. Run a matter again before you publish copies made before that.

**A page blanked whole is left out.** Where the text output has `[WITHHELD-PAGE-ID]` (a
driver's licence, an ID card) or `[WITHHELD-PAGE]` (a `PAGES` line), a PDF copy has a page that
says so, and an image copy is one black box. Before `COPY_SCHEMA` 3 the copy could still show
the page. If the page can't be told apart for certain (the document's own text has lines like
`--- page 2 ---`), the file gets no copy.

**Each copy is read back** (text layer and OCR, as a run reads an original) and searched for
the values it should no longer hold. If one can still be read (a box that missed on a scanned
page), the copy is **withheld**: not kept, counted, and named in the review sheet's Files
table. So is a copy in which a value the text redacts was found nowhere, since nobody can say
what it still shows. The text output is unaffected. A Word file with an embedded object (an OLE object,
chart or embedded file) gets no copy, since that can't be redacted.

**A scanned page or an image must have been read well.** The boxes on a scanned PDF page or
an image file are only as good as the OCR, so its copy is also withheld when:

- OCR read any line of it with low confidence (below `copy_min_ocr_confidence`, default
  0.80): a misread value isn't found, so it isn't boxed; or
- it has ink OCR didn't read as text (handwriting, a signature, a stamp, a photo), more
  than `copy_max_unread_ink` of the page's area (default 0.0002, about a short scribble on
  a letter-size page). Ruled lines and form boxes, and specks, don't count. That ink can't
  be checked for names.

Both settings are in `[defaults]` in `config/profiles.toml` and can be set per profile.
The console prints how many copies were withheld for each reason. Pictures inside Word
files and inside PDF pages read by their text layer aren't tested this way (see below). A
searchable scan's page is read as a scanned page, so it is tested.

**Look at the pictures.** A copy shows each picture as a picture. Anything in it that OCR
didn't read as text (handwriting, a signature, a photo, a logo, a picture too small to OCR)
is **not** redacted, and was never in the text output either. The run prints how many
pictures the copies hold. Look at them before you publish the copies.

The console prints how many copies were written, withheld or not made, how many values were
replaced and boxes drawn, and how many metadata fields were cleared. `run --no-copies` skips
them for one run; `copies` in `config/profiles.toml` picks the kinds.

### Metadata in the copies

- **Word**: all document properties (author, last modified by, title, subject, keywords,
  description, category, last printed...), the company, manager and template in the app
  properties, custom properties, the list of people who edited it, customXml data (cover-page
  and SharePoint properties), document variables, the attached-template path, the thumbnail
  (a picture of the first page), and picture names and alt text. Comment authors become
  "Reviewer 1", "Reviewer 2" (initials "R1", "R2").
- **PDF**: the document information (author, title, subject, producer...), XMP and bookmarks.
- **Images**: EXIF, XMP and text chunks.

`check` searches each copy's metadata for known values too, as `copies\<file> [metadata]`.

## Publish

```
redact-local publish "C:\path\to\matter" "C:\path\to\destination"
```

copies the reviewed output out of the matter, for example into a project folder Claude can
read or a folder you will send. It is the only way the copies in `_redact\copies\` leave the
matter. For each source file it copies the redacted copy where there is one, and the text
otherwise, named after the original with " (redacted)": `notice.pdf` →
`notice (redacted).pdf`, `mail.eml` → `mail (redacted).txt`. Only where a file or folder name
itself held a redacted value is its redacted form used (`[CLIENT] notice (redacted).pdf`).
Subfolders are kept.

If `names.txt` leaves values in on purpose (opt-in: their lines are commented out), each
file that still holds one is named " (partly redacted)" instead (`notice (partly
redacted).pdf`), and the console and `redact-local.json` say how many values are left in and
how many files hold some.

It refuses (exit 1) when what it would copy isn't what you reviewed and checked:

- `check` hasn't run since the last run (check records a fingerprint of the output and
  copies folders);
- `names.txt` has changed since the last run, or lists NEW values you haven't saved;
- the last check has a finding of possible personal data (a known value, a word next to a
  placeholder, a word of a name, an identifier shape) that is neither fixed nor marked
  reviewed: edit its names.txt line and rerun (put `# ` in front to leave it in), or, for
  a finding with no line, once you've read it in `check.txt` and it is fine, mark it with
  `check --ok <id>` (see [Check before reading](#check-before-reading)). names.txt
  problems don't hold it up, and in a focused review neither do findings graded "probably
  nothing" (see [Focused review](#focused-review-the-graded-check)). Nor does a finding in
  a file you cleared that was there when you cleared it (see
  [Cleared files](#cleared-files-scan-a-document-once)); publish itself copies every file,
  cleared or not;
- the last check couldn't read a redacted copy back;
- the last run couldn't remove an earlier output, or blocked a network attempt;
- the destination is inside the matter (the next run would read the copies as input).

It writes `redact-local.json` in the destination: the tool version and commit, the profile,
the run, check and publish times, how many check findings were published as they are
(marked reviewed), each published file's name and SHA-256 and whether it is
partly redacted (and how many occurrences were left in), and the matter-wide count of values
left in. No original names. A file already in the destination is replaced only if an earlier publish wrote it;
anything else is left alone and the new file gets " (2)". The console prints counts and the
destination path.

## Profiles

| Profile | What it does |
|---|---|
| `client` (default) | Opt-in. `names.txt` lists every value the scan found; only the lines you uncomment are redacted, and the rest is left in once you have saved the file. |
| `strict` | Every detection not on a keep list is redacted, including names inside citations, whatever `names.txt` says. Use it for voter data. |
| `court-records` | For public court records. Also keeps case names in citations, court case numbers, WSBA numbers, names right after a judicial title (Judge, Justice, Hon., Commissioner...) and names directly followed by a WSBA number (counsel). Add judges and counsel you've decided may stay to `config/keep-court-records.txt`. Contact details and IDs are still removed. |

**Choosing a looser profile is your policy call, not the tool's.** And **voter data stays
on `strict`** even though it's public record: never run voter files through `client` or
`court-records`.

## The review sheet

`review.html` (local only, no network requests, contains originals) has:

- **Possible misses**: capitalized words and long numbers left in the output that
  aren't on a keep list or in the English word list (spaCy's lemmatizer tables, about
  83,000 words, plus `config/common-words.txt`). Most are harmless; look for people,
  usernames and account numbers. They are listed in three groups, most likely first:
  - **Likely**: right next to a redacted name (often the half nobody listed), or on an
    email header, a name field or a signature line. Read every one.
  - **Worth a look**: proper nouns no list explains, words the model called a place or a
    business, long numbers.
  - **Probably ordinary words** (collapsed): capitalized words the model didn't take for
    names, and single words in OCR'd text, where the model calls most OCR noise and
    catalogue codes proper nouns. Runs of two or more words in OCR'd text stay in
    "worth a look".

  The run prints the count in each group, and `_summary.json` has them under
  `possible_misses_by_level`.

  In a **focused** review (the profile's `review` setting; `client` is focused) the list
  is cut down to what is new. Listed open, under **New and worth reading**: values that
  were in no file when you cleared it and that are Likely or a long number. Folded away,
  each with its count, one click to open: **Worth a look**, **Probably ordinary words**,
  and **Seen before** (every value that was a possible miss in a file when you cleared it
  with `redact-local clear`, wherever it turns up now). The run prints one line:
  `Possible misses: 4,120 values on the sheet; 17 new and worth reading`, and
  `_summary.json` has the counts under `possible_miss_values`. A focused review also
  grades two things lower: a header or name-field line counts only with a colon after its
  label (`To: ...`, not a sentence that starts "To ..."), or as a labelled field on an
  OCR'd form; and a "proper noun" made only of ordinary words (a capitalized heading) is
  probably ordinary. `strict` and `court-records` are full reviews: every value under its
  level, graded as before, whatever has been cleared. `run --full-review` does the same
  for one run.
- **Redacted**: every distinct value with placeholder, category, count, detector and files.
- **Kept**: values a detector flagged but a keep list, citation or title rule kept.
- Keep-list terms found, and orgs/places/dates kept by policy (collapsed).
- **Files**: how each was read (text layer, OCR pages, embedded images, attached files)
  and any failures.

## Check before reading

```
redact-local check "C:\path\to\matter"
```

Every `run` runs it on its own output when it is done (`check_after_run` in `profiles.toml`;
`run --no-check` skips it), so you rarely need to type it. A run on a single file or
subfolder is checked too, and its check looks at the whole matter's output: the findings,
the reviewed marks and `_cleared.json` describe every output file, so a check of one part
would leave them wrong about the rest. If that run's check adds lines to `names.txt`, only
the file or subfolder you ran is written again; run the whole matter to apply them
everywhere (the console says so). What a run's check finds goes into `names.txt` (see below), and the
output is written again. Run `check` on its own after editing the output by hand, or to
see the findings again without writing anything. It reads
the output, `key.csv` and `names.txt` (the tool reads them; nothing is printed). The redacted
copies are read back the way a run reads an original (text layer and OCR) and their
metadata is searched too. It looks for:

- **Known values**: a spelling the key holds, or an alias on any names.txt line
  (commented-out suggestions too), still in the output. The run redacted it somewhere, so
  finding it elsewhere is a miss. A value an opt-in run left in on purpose (its line is
  commented out) is not reported by any of the checks; `check` prints how many there are.
- **Words next to a person's placeholder**: a capitalized word right beside one
  (`[PERSON-3], Jane`, `JANE' [PERSON-3]`), usually the half of a name nobody listed.
- **Words of a person's name on their own**, capitalized.
- **Identifier shapes**: the run's own pattern detectors run again over the output, plus
  SSN and card numbers.
- **Possible personal data (local AI)**, when turned on: a language model running on this
  computer reads the output and points at what the detectors missed (see below).
- **names.txt problems**: one role on several lines (numbered as different people), a role
  typed on a line that still starts with `#`, two lines from the same suggestion.

**In a run, findings go into names.txt.** A known value written another way is added to
that value's own line (an active line redacts it on the second pass; a commented-out line
leaves it in). A word beside or of a person's name, and an identifier shape, gets a new
line, uncommented, under a `# FOUND BY CHECK` heading (one per run, however many rounds of
fixes it makes), so it is redacted. If one of them is
fine as it is, put `# ` in front of its line and save: it is then left in on purpose and
not reported again. That replaces `check --ok` for anything that has a line. The run
prints the names.txt line numbers it added to, never the values.

### Focused review: the graded check

`review` in `profiles.toml` sets how much of this you are asked to read. `client` uses
`"focused"`; `strict` and `court-records` use `"full"`, which is also the default.

- **`full`**: every finding is open. Exit code 5, `publish` and the run's own names.txt
  fixes act on all of them. Nothing is graded and nothing is left out.
- **`focused`**: each finding gets a grade, and `check.txt` has two parts.
  - **NEEDS YOUR EYE**, in full: known values, words of a known name, identifier shapes,
    and a capitalized word beside a person's placeholder that no rule explains. These are
    the open findings: exit code 5 and `publish` wait on them, and a run writes them into
    names.txt.
  - **PROBABLY NOTHING**, one line each with the rule that put it there. Only a word beside
    a placeholder can land here: a month or weekday; ordinary or keep-list words run
    together (with a capital inside, or a keep-list word among them); one letter off an
    ordinary word of six letters or more; three to five letters that start an ordinary
    word ("Misc"); or a single word found only in OCR'd text. `publish` doesn't wait on
    these and a run doesn't write them into names.txt. Read the list now and then: a real
    name can look like any of these, and if one is there, add it to names.txt or `adopt` it.
  - Not findings at all in a focused review: a contraction or possessive of an ordinary
    word after a placeholder (`[CLIENT], I'm`), ordinary and calendar words joined by
    hyphens (`October-November [CLIENT]`), a "known value" made only of ordinary words where
    it isn't capitalized, and the second report of one place (a known value that is also the
    word beside a placeholder).

Two things always need your eye, whatever else they look like: a word **close to a listed
name** (the same test the run uses for OCR misreadings), and any word beside the
placeholder of **a person listed by one name only**, since it may be the other half of the
name. The console gives those names.txt line numbers; add the full name to quiet them.

`check --full-review` and `run --full-review` use `full` for that one command. Nothing on
the command line narrows a review. Detection doesn't depend on the setting: it changes
what you are asked to read, not what a run redacts. In any review, a run never writes a
person line made only of ordinary words, a contraction, words run together or fewer than
three letters; such a finding stays open for you. `check.json` records each finding's
`grade` and `why`, and `redact-local.json` (publish) counts the findings that were graded
"probably nothing".

The run also prints where its time went, summed over its rounds:
`Time: 2m10s (read 0m06s, detect 1m20s, copies 0m30s, copies read back 0m00s, check 0m14s; 1 round)`.
The parts don't add up to the total: loading the model and writing files are not itemized.
Each redacted copy is read back once per pass: the run caches what it read in
`_redact\cache\copies\` (by the copy's bytes) and its check reuses that, so a scanned page
isn't OCR'd a second time. A pass that writes a copy again reads it again unless the new
file is byte-for-byte the same, which image copies are and Word and PDF copies usually aren't.

### Reruns: only what changed is done again

A rerun does the slow work only for what changed, and prints what it did:
`Files: 96 (3 new, 1 changed, 92 unchanged: 90 kept as they were, 2 rewritten)`.

- **Reading** (OCR included) is cached per file, as before.
- **The model** (spaCy and Presidio: the slow part of detection) runs once per text. What
  it found is kept in `_redact\cache\model\`, keyed by the text, the model and library
  versions, the score threshold, the keep list, the common-words list and `DETECT_SCHEMA`
  (a number in `detect.py`, raised on purpose when the model pass changes).
  **`names.txt` is not part of that key.** Everything that reads `names.txt` runs on every
  text on every run: the name and `VALUE:` matchers, the misspelling passes, the pattern
  detectors, the keep-list and citation rules, the opt-in decisions and the copies of
  known identifiers. So a name you add reaches every file on the next run, cleared files
  included, without the model running again. (A `=> KEEP` line joins the keep list, so
  adding one runs the model again.)
- **Outputs and copies.** An unchanged file for which the run decides the same (the same
  text, the same redactions in the same places with the same placeholders) keeps its text
  output if the file on disk is byte for byte what the run would write, and keeps its
  redacted copy if the copy would be made from the same things (the known values the file
  holds among them) and still has the hash the last run recorded. A kept copy is not made again and not read back again; its counts
  come from the manifest. A copy that was withheld for what the file shows (low OCR
  confidence, unread ink, a value still readable) is not tried again either while the
  file and the decisions are the same. Anything else is removed and written again, as
  before: the outputs of files that are gone or changed, and of files where a `names.txt`
  edit, a keep-list change or another profile changed a decision. An output or copy
  someone edited is written again. A copy that failed, or was not made, is always tried
  again.

`run --no-cache` does all of it again: reads every file, runs the model over every text,
writes every output and makes every copy. **What is redacted is the same either way**; the
suite runs the same matter both ways and compares the outputs, the key and the manifest.
The caches are pruned after a whole-matter run and can be deleted at any time.

What could go stale: a change to the tool that makes the model pass or the copies come out
differently needs its number raised (`DETECT_SCHEMA`, `COPY_SCHEMA` in `copies.py`), as
`EXTRACT_SCHEMA` does for reading. That is a practice, not something the tool enforces: a
test pins the model pass's source to `DETECT_SCHEMA`, so a change there fails the suite
until someone looks, but only if the suite is run; `COPY_SCHEMA` has no pin. Library
upgrades that the cache key doesn't name (it names Presidio, spaCy, the model, phonenumbers
and tldextract) are not noticed either. `check` still searches every copy's text, kept or
not (from the cached reading while the copy's bytes are the same). When in doubt,
`run --no-cache`.

### Cleared files: scan a document once

```
redact-local clear "C:\path\to\matter"
redact-local clear "C:\path\to\matter" "emails" --as-is
redact-local status "C:\path\to\matter"
```

Once you have reviewed a file, clear it. From then on a run or a check asks you only about
what is new: a new document, a file that changed, a finding the file didn't have before.
Adding one document to a matter of 60 leaves the other 59 as they were.

`clear` is always your act, in every profile: nothing clears a file by itself, and until
you clear, `check` behaves exactly as it did. Run it after `check` (a full `run` ends with
one), on the same output: it refuses if anything was rerun or edited since, as `check --ok`
does, so what you clear is what that check looked at.

- `clear <matter>` clears every waiting file that has no open finding ("needs your eye",
  or any finding in a full review).
- `clear <matter> --as-is` also clears the files that do have open findings: you have read
  them in `check.txt` and they are fine as they are. Those findings are then not shown
  again for those files, and `publish` no longer waits on them.
- A file or subfolder of the originals after the matter folder clears only that.
- A file whose output you edited by hand after the run is not cleared: the next run would
  write it again without your edit. To take something out for good, put it in names.txt
  and rerun.

It prints counts only:
`Cleared: 12 files (58 cleared in all). Still waiting: 2 files with 3 findings that need your eye.`

**What re-opens a cleared file.** Every run, check and status judges each cleared file
again:

- **changed on disk**: the original's bytes are not the ones you cleared;
- **read differently**: the same bytes now yield different text (the way files are read
  changed: `EXTRACT_SCHEMA` in `extract.py`, or another OCR model);
- **less redacted**: some place that was redacted when you cleared the file no longer is,
  for instance because a names.txt line was deleted.

More redaction never re-opens a file: a name added later is redacted in the cleared files
too, and they stay cleared. **A value you decide to leave in doesn't re-open the files it is
in either**: a line you comment out in names.txt (opt-in), a line you mark `=> KEEP`, a term
you put on a keep list. You made that decision about the value, not file by file; the run
says how many cleared files now show such values
(`Left in on purpose since they were cleared: 3 cleared files now show a value ...`).
Where the tool can't tell that a place shows again because of such a decision, the file
re-opens. Two cases of that today: a `VALUE:` line you comment out (delete or comment, the
files it was in re-open), and a listed name the run redacted as a split OCR misreading.
The test goes by the value's text, as `check` does for a value left in. So one case errs
the other way: if two people share a spelling ("Robert"), you leave one in, and the other's
redaction is lost for another reason (their line was deleted), the place where the second
name shows again reads as the value you left in, and that file stays cleared.

A page number, a year or a ZIP above an address doesn't re-open a file either. Earlier
versions redacted it as part of the address; the next run shows it again, keeps the file
cleared, and says how many files that is
(`Addresses keep to their own lines now: 8 cleared files show a page number ...`), until
you clear again. Those addresses get new placeholders. The key keeps the old ones, so a
draft written against the earlier output still restores.

**What you see afterwards.** `check` and `run` print where the files stand, and the check
lists only what you haven't seen:

```
Files: 58 cleared (not listed), 2 new, 1 reopened (1 changed on disk, 0 less redacted, 0 read differently)
Needs your eye: 1 finding in 1 file
```

(In a full review the check prints `Possible personal data: 1 open, ...` in place of the
second line; `status` prints both lines in any review.)

In a cleared file, a finding that was there when you cleared it is counted, not listed, and
nothing waits on it. A finding the file didn't have then is shown and graded like any
other (a new name's neighbour, a value another document added to the key). A word beside a
placeholder is remembered without the placeholder, so giving a person a role later brings
nothing back. `check --all` lists everything. `check.json` records, per finding, `open` and
`seen_places`.

`status <matter>` prints the same two lines from what the last run and check recorded. It
reads no document and loads no model.

**What Claude may read.** `redacted\_cleared.json` lists the outputs that are cleared and
have nothing open, by their redacted names, with a count of the files that wait. While
that count is above zero Claude opens only the listed files and doesn't list or search the
folder (the skill's rule 4), so you can keep working on the cleared part of a matter while
new documents wait for you. After a run the list is empty until a check has looked at the
new output.

**Stable text.** A cleared file is cleared on the text it yielded. The extraction cache
used to be dropped with every new version of the tool, so an upgrade re-read every scan
and could hand you different OCR text. It is now keyed by `EXTRACT_SCHEMA`, a number in
`extract.py` that is raised on purpose when a change makes files yield different text, and
by the OCR models (the `rapidocr-onnxruntime` version and the Cyrillic model; for another
`ocr_models` set, the RapidOCR 3 version and the set's files). Raising it
makes every matter read its files again once, and re-opens cleared files whose text came
out differently. Schema 1 is the text 0.4.0 yields, so cache entries written by 0.4.0 are
taken over as they are instead of being read again (under the default `ocr_models` only:
0.4.0 read with those). Schema 2 reads a PDF page whose text
layer is split into scraps over a full-page picture by OCR (below). Schema 3 reads words a PDF
text page spells out one letter at a time (letters in a form's boxes) as words (below). Schema 4
reads a searchable scan's page by OCR (a hidden text layer, below), and OCRs a picture on a
page turned by its `/Rotate` (a scan saved sideways and shown upright) where the page shows it;
before, the crop OCR'd could be another part of the page, so a name in that picture went
unread. Schema 5 ends the text read from each picture in a Word file with an
`[end of text in embedded image]` line, so the OCR rules stop where the typed text resumes
(below). Schema 6 OCRs the pictures an email's body shows (below), between the same two lines.
Schema 7 reads a PDF page whose text layer can't be turned into letters by OCR (below).
Every other file reads as before, so its entry from 0.4.0 or schema 1 to 6 is taken over and
only the files a later schema reads differently are read again: the PDFs schemas 2 to 4 and 7 read
differently (telling which those are opens each PDF and reads its text layer, without OCR),
Word files with any picture in them (from before schema 5), emails whose body shows any
picture (from before schema 6), and PDFs with attached files (one may be such a Word file or
email). A cleared Word file or email whose pictures held text re-opens as read differently.
With the OCR rules, picture text can also lose a little redaction: a one- or two-letter
lower-case word at either end of a name the model found ("lily wu") is taken for OCR noise, as
on a scanned page. A cleared file where that happens (a Word file or a PDF with such a picture)
re-opens as less redacted. Until a run writes them again, `check` reads Word outputs from
before schema 5 as before: their picture text as typed text, since it has no end line.

The files: `_redact\manifest.json` gains a `sources` map (per source file: SHA-256 of the
original and of its text, the redacted intervals as text offsets, the intervals that show
a value on purpose, a hash of the run's decisions, hashes of the output and the copy, the
copy's result as counts with a hash of what it was made from, and short hashes of the
possible misses). `_redact\cleared.json` holds what `clear` recorded:
the same hashes and intervals, the keys of the findings each file had, when, and the
build. Neither adds a value from a document: both are keyed by the originals' file names,
as the manifest always was, and hold hashes, offsets and counts. They stay private like the
rest of `_redact\`: a short hash of a single word can be guessed back by trying words.

### Local AI review (off by default)

**Off unless you turn it on** (`local_ai = "auto"` in `profiles.toml`, or `REDACT_LOCAL_AI=auto`). On its first
real matter, 15 files of scanned loan papers and email, it suggested 95 values and the user kept 6:
the rest were businesses, account numbers the user was content to leave in, labels and noise. It
did find garbled header addresses and phones nothing else caught, but reviewing 95 lines to keep 6
cost more than it saved.

Pattern detectors can't recognize a phone number OCR turned into letters, an address run
together on a scanned form, or a member number with no label. A language model reading the
page can. When [Ollama](https://ollama.com) is running on this computer, `check` (and so
every run) sends each page of the redacted output to a model there and asks what personal
data about private people is still in it: names, addresses and PO boxes, phones, emails,
birth dates, ID and account numbers. Businesses, employers, vehicles, prices, incomes and
ordinary dates are not asked for.

- **Nothing leaves the machine.** The one connection is to `127.0.0.1`, by number, made
  past the network guard by `netguard.open_loopback`; everything else stays blocked.
- **A guess is checked against the text.** Each item the model names must be found in the
  page it was given, or it is dropped; the console counts how many. Values already
  redacted, left in on purpose (commented-out lines, `# VALUE:` lines), keep-list terms and
  ordinary words are not findings.
- **Findings go into names.txt** like check's others, uncommented: a name as a person line,
  anything else as a `VALUE:` line (matched as written, so a garbled phone works), each noted
  `found by local AI`. Comment out a line to leave the value in. The run says how many lines
  came from the model.
- **Answers are cached** in `_redact\cache\ai` by model, prompt and page text, so a rerun only
  asks about pages whose text changed. About 2 seconds a page on a 12 GB graphics card once
  the model is loaded (the first question loads it, about 10 seconds).
- **Settings** in `profiles.toml`: `local_ai = "off"` (the default), `"auto"` (use it when Ollama answers, and say
  "not run" with the reason when it doesn't), `"on"` (the same, as a WARNING);
  `local_ai_model = "qwen3.5:9b"`; `local_ai_port = 11434`. The environment variables
  `REDACT_LOCAL_AI` (off/on/auto) and `REDACT_LOCAL_AI_PORT` override them. Install a model
  with `ollama pull qwen3.5:9b`.

It is a second reader, not a guarantee: a model misses things too, and the findings are its
best guess.

Ordinary English words, keep-list terms and KEEP lines, form labels and citations are
skipped. The console prints finding ids, placeholders, names.txt line numbers and counts;
the text, file and line of each finding are in `_redact\check.txt`, for you. Exit code 5
means something is open: a finding of the first five kinds that is neither fixed nor
marked reviewed (in a focused review, one graded "needs your eye"), a names.txt problem, or
a copy it couldn't read back. Nothing found lowers
the risk; it doesn't prove the output clean.

```
redact-local check "C:\path\to\matter" --ok F3 F7
redact-local check "C:\path\to\matter" --ok neighbour
```

is for findings that can't go on a names.txt line. It marks findings from the last check
**reviewed**: you have read them in `check.txt` and they are fine as they are (a capitalized word that isn't a name, say). Give ids, or a kind
(`known`, `neighbour`, `word`, `shape`, `ai`) to mark all of that kind. Then it checks again.
The marks are kept in `_redact\check-ok.json` as hashes only: of the finding (kind and
value) and of each place it was found (file and surrounding text). A marked finding stays
reviewed across reruns until it turns up somewhere new, which reopens it. Ids are only
taken from a check of the current output: after a rerun, check again before marking.
`--clear-ok` drops every mark. names.txt problems can't be marked; fix names.txt.

```
redact-local adopt "C:\path\to\matter" F4 F6
```

adds a finding's word to that person's names.txt line (making a commented-out line
active), so a miss can be fixed without anyone typing the name. A run's check does this by
itself for the findings it can place; `adopt` is for the rest, and for Claude, who must not
edit names.txt. It works for findings tied
to a person; it keeps a `names.txt.bak`. Rerun, then check again.

```
redact-local where "C:\path\to\matter" PERSON-26 CLIENT
```

prints the names.txt line each placeholder is on now. Line numbers move when `roles` merges
lines, so look them up rather than reuse an old number.

### Check key.csv for look-alike variants

After each run, open `<matter>\_redact\key.csv` yourself (Claude must not) and scan
each category for near-duplicates. These are one person, address or username split across
several placeholders because a character or two differs. For example,
`jexample0x@example.me`, `jexampleOx@example.me` and `jexampleox@example.me` would come out
as three separate `[EMAIL-n]`s. The usual causes:

- **OCR confusions** in screenshots and scanned pages: `0`/`O`/`o`, `1`/`l`/`I`,
  `rn`/`m`, `5`/`S`, a dropped or extra `.`. When the source is an image, there's no way
  to recover which character was really there. Ask for the original (an `.eml`, or a
  text PDF) if it matters.
- **Characters from another alphabet**: Cyrillic `о а е х с р` look identical to Latin
  `o a e x c p` but are different characters, so they don't match. Case, Unicode
  compatibility forms and zero-width characters are already folded; look-alike letters
  aren't.
- **Real aliases**: one mailbox under several domains (Proton's `@proton.me`,
  `@protonmail.com` and `@pm.me`, for example).

**Why it matters:**
- Anyone reading the redacted text, Claude included, will take three placeholders as
  three different people or addresses and may reason from that.
- `restore` puts each variant back exactly as captured, so a misread version goes back
  into your draft. Proofread restored copies.

**Fix:** list every variant on the person's line in `names.txt` and rerun. They become
`[CLIENT-EMAIL]`, `[CLIENT-EMAIL-2]`, `[CLIENT-EMAIL-3]`..., so it's clear they belong to
one person. Put the correct spelling first and draft with that placeholder.

```
Jane Example | jexample0x@example.me | jexampleOx@example.me | jexampleox@example.me => CLIENT
```

## Restore

`restore <draft> --matter <folder>` swaps placeholders for the primary values in
`key.csv` (for someone in `names.txt`, the first name on their line as of the last run)
and writes `<draft> - restored.<ext>` next to the draft. After correcting a name, rerun,
then restore again: copies made earlier keep the old name. Supports `.txt`, `.md`
and `.docx`. In a Word draft it covers the body, every header and footer (first-page and
even-page ones too), footnotes, endnotes, comments, tables, text boxes and content controls,
and keeps the formatting; a placeholder split across Word runs takes the formatting it
starts with. It doesn't restore text deleted with tracked changes, link addresses or the
document properties. Placeholders not in the key are left as they are.
If the draft is inside the output folder (`<matter>\redacted\`, or an older
`<matter> - redacted\`), the restored copy goes to `<matter>\_redact\restored\` instead,
so real names never land where Claude reads. `--matter` accepts the matter folder, its
`_redact` folder or its output folder.

### Court copies

`restore <draft> --matter <folder> --court` writes `<draft> - court copy.<ext>` for
filing. Names, contact details and everything else come back in full, but the categories
in the `[court_filing]` table of `config/profiles.toml` are handled differently:

| Setting | Default categories | In the court copy |
|---|---|---|
| `last4` | `SSN`, `CARD`, `IBAN` | every letter and digit but the last four becomes X: `XXX-XX-6012` |
| `withhold` | `DRIVER-LICENSE` | replaced by `withheld_text` (`[REDACTED]`) |

The defaults follow Washington GR 31(e)(1). Check the current rule, and any rule for your
case type, before relying on them. `TICKET` also catches some account numbers; add it to
`last4` if your draft cites a financial account that way. The console prints how many
values were cut or withheld, and warns if a placeholder that isn't in the key is still in
the text.

This is for drafts written with placeholders (pleadings, declarations, letters). It is not
a way to file exhibits: the `redacted` output and the copies have every name replaced by
a placeholder. For those, see Exhibits.

## Exhibits

```
redact-local exhibit "C:\path\to\matter\repair order.pdf"
```

makes a court copy of an original document (PDF, or a `.jpg`, `.png`, `.tif` or `.bmp`
image) with only GR 31(e) identifiers removed, by the same `[court_filing]` rules:
SSNs and card/account numbers cut to their last four characters, driver's licence numbers
withheld. Names and everything else stay, as in the filed original.

- **What it looks for**: values in those categories that the matter's key already holds,
  plus SSN, card (Luhn-checked), IBAN (checksum) and Washington driver's licence patterns.
- **Where**: on a PDF page with a text layer, from the exact character positions; on a
  scanned page or an image, from OCR lines (the value's share of the line, padded). A
  scanned page turned by its `/Rotate` (a scan saved sideways and shown upright) is OCR'd as
  it shows, upright; read sideways, OCR could miss a whole line, and a value it never read
  was neither masked nor reported.
- **How**: real redaction. Text under a box is removed and image pixels are blacked out.
  Image copies are saved without the original's metadata (EXIF).
- **Read back**: the copy is read again (text layer and OCR); anything hidden that can
  still be read is reported, with exit code 5.

The copy goes to `<matter>\_redact\court\<name> - court copy.<ext>`, since it still holds
names. The console shows counts and page numbers, never the file name. **Look at every
page before filing**: OCR can miss a value it misreads, and a value split across two lines
isn't found.

## The network guard

Neither Presidio nor spaCy documents any telemetry, but the tool doesn't rely on that.
Before any heavy import it:

- sets `TLDEXTRACT_PUBLIC_SUFFIX_LIST_URLS=""` (tldextract, used by Presidio's email
  recognizer, otherwise fetches the Public Suffix List on first use; with no URLs it uses
  its bundled snapshot), `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, `PRESIDIO_DEVICE=cpu`;
- replaces `socket.socket.connect` / `connect_ex` / `sendto`, `socket.create_connection`,
  `getaddrinfo` and the `gethostby*` lookups with a function that raises
  `NetworkBlockedError` naming the module that tried, and records the attempt.

If anything tries, the run exits with code 3 and names the module, even if the library
caught the error. The one exception is the local AI review's connection to a model on this
computer: `netguard.open_loopback` connects to `127.0.0.1` only, by number, with no name lookup. Presidio would otherwise download a missing spaCy model on the fly; the
tool checks for the model first and stops with an install hint instead.

**Limits:** this is in-process only. It covers Python code in this process that goes
through `socket`. It does not cover native code opening sockets on its own, or child
processes. It's a tripwire, not a firewall. For a hard guarantee, add an outbound
firewall rule blocking your venv's `python` executable (that also blocks `pip` from the
venv, so lift it while updating packages).

## Known gaps

- spaCy misses some names, especially single unusual names, names in ALL CAPS, and names
  in UI text with no sentence around them. names.txt and the possible-misses list exist
  for this.
- A first name that is also an ordinary word is caught only in the positions listed under
  [What gets detected](#what-gets-detected). One at the very start of a sentence with
  nothing name-like after it ("Hope is coming tomorrow") can be left in. So can one that
  isn't on the `WORD_NAMES` list. Surnames that are ordinary words (Baker, Brown) have no
  such rules. Put the person in names.txt: then every capitalized mention is matched.
- Lowercase usernames on their own (`jexample` with no `@` or profile URL) aren't
  detected unless they're in names.txt.
- OCR quality depends on the image. Low-contrast or tiny text can come out garbled, and a
  garbled name may slip past detection (it will usually show up as a possible miss).
- OCR misreads and look-alike letters from other alphabets split one identity into several
  placeholders. They aren't merged automatically. See
  [Check key.csv for look-alike variants](#check-keycsv-for-look-alike-variants).
- EML attachments are named, not opened: save them into the matter folder to include them.
  Pictures the body shows (a screenshot pasted into the email, an inline picture, a picture
  carried in the HTML itself) *are* OCR'd, as a Word file's pictures are: each distinct one
  once, after the body text, from a `[text in embedded image]` line to an
  `[end of text in embedded image]` line, with the OCR rules. Pictures smaller than a line of
  text (spacers, tracking pixels) are skipped, and pictures linked from the web aren't fetched.
  A signature's logo is read too, so its words show in the output. When Outlook saves an email
  with no file attached, a pasted screenshot sits beside the body rather than inside it; it is
  read as one of the body's pictures, not listed as an attachment. A picture that can't be
  opened (SVG, a damaged one) is counted with the Word files' pictures below, and the review
  sheet's Files table names the email: check it by hand. A picture sent as a part of its own
  beside the text (attached as a file, or as some phones and Apple Mail send photos) is still
  listed as an attachment and not opened.
  Files attached to a PDF (a PDF Portfolio's documents, whose only page is usually a cover
  sheet, and paperclip attachments on a page) *are* read if they're a supported type. The
  rest are counted as "not opened"; one that can't be read makes the run partial (exit 4).
- PDF comments (sticky notes, comments on highlights) aren't extracted. Text boxes drawn on
  the page are.
- A PDF text layer can be split into scraps the page doesn't show: words broken by spaces
  that take no room ("Qu en ti n" for a printed "Quentin"), as some web-page and design
  exports write it. Names in such a layer don't match, and a picture filling the page under
  it used to be OCR'd too, reading the same text a second time. A page like that (35% or
  more of its 40+ words one or two letters long, one picture covering it) is OCR'd whole, at
  the 200 DPI used for pictures, so it reads exactly what the picture's OCR read before; if
  OCR reads it normally (at least 10 points fewer short words, and 70% of the letters) the
  page is read as a scanned page: OCR text only, marked `[OCR]` so the OCR rules apply, and
  flattened to a picture in the redacted copy. The review sheet's Files notes say how many
  pages. A split layer with no full-page picture is still read as it is.
- A PDF text layer can spell words out one letter at a time: letters typed into a form's
  boxes (a flattened comb field), or drawn with wide gaps. MuPDF reads that as
  "Q U E N T I N", often with a new line at a wide gap, so names in it didn't match, and with
  no picture there was no OCR to catch them (on synthetic forms OCR read such pages worse than
  the layer: the boxes break its lines). A stretch of three or more one-character words in a row on one
  baseline (two on a page where most words are one character), most of them no more than 2.5
  font sizes apart, is now read back into words from where the letters sit: a gap well over the
  stretch's usual one (an empty box, a space) parts two words, any other gap is closed. The usual
  gap is measured the way that varies least: centre to centre (letters centred in boxes), left
  edge to left edge, or edge to edge (letters drawn with wide gaps). The redacted copy and
  `exhibit` find values in the same reading, so the letters are blacked out too. The review
  sheet's Files notes say how many pages. Not handled: a field whose letters MuPDF reads two
  at a time ("Q U E N T IN", when the boxes are barely wider than the letters), letters
  drawn top to bottom or at an angle, and form fields that are still fillable (not in the
  text at all, see above). Ordinary text with three one-letter words in a row ("A B C") is
  closed up too ("ABC"). Form boxes usually hold capitals, and the model misses many names in
  ALL CAPS (above): put the people in names.txt.
- A **searchable scan** (a scanner's or Acrobat's "searchable PDF") carries the scanner's own
  OCR as a text layer the page doesn't show: drawn invisible, or under the picture. Its words
  used to come out twice, from that layer and from OCR of the picture, and every
  near-duplicate misread became another name in `names.txt`. A page whose layer is mostly
  hidden (half its characters or more) and that has a picture OCR would read is now read like
  any scanned page: OCR of the whole page at 300 DPI, marked `[OCR]` so the OCR rules apply,
  without the layer, and flattened to a picture in the redacted copy. If that OCR reads less
  than 70% of the layer's letters (a faint or blank picture, or text the page hides), the
  page is read as before, layer and picture both. The scanner's reading is not compared with
  RapidOCR's for quality: where the scanner read a name better, only the copy's boxes use it.
  Its copy must pass the same checks as any scanned page's (low confidence, unread ink), so a
  searchable scan with a stamp, a signature or a faint line now gets its copy withheld, where
  the copy used to be redacted through the layer and kept untested. `exhibit` OCRs such pages
  as well as boxing their layer.
- A PDF page can look normal while its **text layer can't be read**: a PDF draws glyphs, and
  a font's Unicode map says which letters they are. Some programs drop that map when they save
  a PDF again (Ghostscript can). The layer then comes out as stray symbols, so no name in it
  could be found, the symbols turned up in `names.txt`, and the redacted copy still showed
  the names. A page where 10% or more of the characters have no letter known is now read like
  a scanned page: OCR of the whole page at 300 DPI, marked `[OCR]`, without the layer, and
  flattened to a picture in the redacted copy; `exhibit` OCRs it too. If part of the layer is
  readable and OCR reads less than 70% of that part, the page is read from the layer as before,
  and the review sheet's Files notes say to look at it. Not caught: a page with only a few
  words in such a font (under 10% of its characters), and a font whose map gives the wrong
  letters rather than none.
- DOCX: everything that holds text is read (see [What gets detected](#what-gets-detected)),
  but not embedded objects (an embedded spreadsheet, a chart's data). Pictures placed in the file
  (a screenshot pasted under a caption) are OCR'd where they sit, from a
  `[text in embedded image]` line to an `[end of text in embedded image]` line; pictures
  smaller than a line of text are skipped. A picture in
  an old vector format (EMF, WMF) is read only where the imaging library can render it,
  which is on Windows. One that can't be opened is counted, the run prints how many, and
  the review sheet's Files table names the file: its text isn't in the output, so check
  that file by hand. Text read from a picture gets the OCR rules for scanned pages (form
  labels, names the OCR misspelled), and the typed text after it doesn't. The same holds for
  a picture on a PDF text page: it is read after the page's text layer, so its text runs to
  the end of the page and needs no end line.
- Licence plates are found only beside a label. A plate in a column of a form whose header
  row lists several labels ("COLOR LICENSE NO. MILEAGE") can't be tied to its column.
- Email display names: a person's name made of business words ("Rose Law") is left to the
  model; a business name with no business word in it can be redacted as a person.
- `exhibit` boxes on scanned pages are proportional estimates from OCR lines, padded; a
  value OCR misreads isn't found at all. Check every page of a court copy.
- Redacted copies: pictures inside Word files and inside PDF pages with a text layer show
  whatever OCR didn't read (handwriting, signatures, photos); scanned pages and image files
  with unread ink or low-confidence OCR are withheld instead, but a misread OCR line with a
  high confidence still isn't found. Boxes on pictures are estimates from OCR lines (the
  read-back withholds a copy where one missed); a value split across two Word paragraphs isn't found in the copy (the read-back
  withholds it); in a PDF copy's text layer the placeholders come after the page's other
  text, so read the `.txt` for the text in order; PDF comments and form fields aren't in the
  copy (nor in the text). On a PDF page turned by its `/Rotate`, a box's placeholder label is
  written along the page as stored, so it can show sideways.
- English, plus the Cyrillic rules above. Cyrillic detection is rule-based: a name at the
  start of a sentence with no surname or patronymic ending and not on the first-name list
  ("Петров ответил") can be left in, and so can names in ALL CAPS. Put the person in
  names.txt. Without the East Slavic OCR model, Cyrillic in images isn't read at all (the
  run warns). Cyrillic OCR in ALL CAPS can look like plain Latin and isn't re-read. With
  `ocr_models = "pp-ocrv6-small"` a Cyrillic word in a mostly Latin line can be dropped
  without a trace (PP-OCRv6 has no Cyrillic letters; only lines with a gap are re-read).
  Other scripts (Greek, Arabic, Hebrew, Chinese names) have no rules.

## Tests

```
<venv>/Scripts/python -m pip install -e ".[docx,test]"
<venv>/Scripts/python -m pytest -q
```

On Linux, install Liberation Sans first (`fonts-liberation` on Debian and Ubuntu), as CI
does: the tests draw their pictures in Arial, or in Liberation Sans, which has Arial's
letter widths. In the font Pillow falls back to, OCR reads them with too little confidence
for their redacted copies to be kept, and the tests that expect a copy fail.

All fixtures are synthetic and generated in code (Quentin Fakerton, Marisol Testwell...).
The suite covers names.txt roles and variants, the keep list, citations in both profiles,
placeholder stability across files and reruns, redacted file names, OCR on a rendered PNG,
Cyrillic OCR and Cyrillic names (the OCR tests skip when the model isn't installed), the
OCR model sets (the setting, the cache fingerprint per set, a set that isn't installed or
whose file differs, and reading, redacting and blacking out with PP-OCRv6 when it is installed),
PDF text layer and scanned-page fallback, words spelled out one letter at a time (form boxes,
wide gaps), searchable scans and split text layers read once, text layers that can't be read, pages turned by `/Rotate` (a
picture OCR'd, a split layer found, a picture's name blacked out in the copy, an exhibit of a
turned scan, read as shown), files attached to PDFs (portfolios, paperclips, nesting, unreadable attachments),
EML and DOCX, restore round trips (text and DOCX) and
court copies, check / where / adopt, the run's own check writing its findings into names.txt, the graded check (one case per noise shape, focused and full review), addresses kept to their own lines (page footers, letters, lists of addresses, an earlier run's key), cleared files (what stays cleared, what re-opens, what a check then hides and shows, `clear`, `status`, the list Claude may read), the OCR cache, its fingerprint and the copies' read-back cache, reruns (the model's cache, kept outputs and copies, call counts showing only what changed is done again, the same matter run with and without the caches and compared, a run on one file checking the matter), the review sheet's possible misses in a focused and a full review, ID-card and listed pages blanked whole, exhibits (text-layer PDF, scanned PDF, image), redacted
copies (a Word file with the name split across runs and in the header, footer, footnote,
comment, text box, tracked changes, a picture and the properties; a PDF with a text page, a
screenshot, a scanned page, metadata, XMP, a bookmark and a link; an image), check reading
them back and their metadata, publish and its refusals, the network guard, and a check that
the CLI's stdout and stderr never contain any fake name or value, including when a file fails.

## Layout

```
src/redact_local/
  cli.py          entry point; routes library output to the private run.log
  netguard.py     in-process network block
  extract.py      PDF / image / text / EML / DOCX → text (and where OCR read it)
  ocrmodels.py    the OCR model sets profiles.toml can name, with their files' pinned SHA256s
  docxml.py       Word internals shared by extract and copies (paragraph text, tracked changes)
  copies.py       redacted copies in the original format, metadata scrub, read-back
  detect.py       Presidio + spaCy + names.txt + regexes; keep list; citations; misses
  patterns.py     custom regexes (handles, profile URLs, addresses, ZIP+4, DOB, tickets,
                  VINs, plates, email display names)
  citations.py    citation spans (adapted from wa-cite-check)
  names.py        names.txt parsing and matching; roles, where, add_spellings
  placeholders.py key.csv
  review.py       review.html
  restore.py      restore command (and --court)
  check.py        check command: what a run left in the output
  ledger.py       clear and status commands: the files the user cleared, and what re-opens them
  autofix.py      a run's check findings written into names.txt
  exhibit.py      exhibit command: court copies of original documents
  publish.py      publish command: checked output copied out of the matter
  pipeline.py     ties a run together
config/           keep.txt, keep-court-records.txt, profiles.toml, common-words.txt
skill/            SKILL.template.md (SKILL.md is generated by scripts/install_skill.py)
scripts/          install_skill.py, fetch_ocr_models.py; ocr_bench/ (the OCR model comparison)
tests/            pytest, synthetic fixtures only
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). The short version: **never attach real documents
or paste real names into an issue.** Build a synthetic reproduction.

## License

MIT, see [LICENSE](LICENSE).

The dependencies are under their own licenses. Most are permissive (Presidio, spaCy and
`en_core_web_lg`, python-docx and ONNX Runtime are MIT; RapidOCR, its bundled PP-OCR
models and the optional East Slavic model are Apache-2.0; Pillow is MIT-CMU). The exception is **PyMuPDF, which is
AGPL-3.0** (or a commercial license from Artifex). This repository doesn't include
PyMuPDF; pip installs it separately. If you redistribute a bundle that includes PyMuPDF
(a frozen executable, a container image, a hosted service), the AGPL applies to that
bundle.
