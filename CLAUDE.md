# redact-local: rules for Claude in this repo

This tool exists because reading a file in a Claude Code session sends its contents to a
hosted model. There is no safe peek. So: **never read, print, sample or search a record
about an identifiable person** while working on this repo.

Scope: this is about data held on this machine, such as matter folders, voter files and
client records, even where they are public record. Information that is published and openly
shared online, looked up on the web for a task, can be read and reported normally: public
GitHub profiles, repositories, published DMCA notices, websites. The exception is a public
value taken from a matter file, which still ties a person to the matter. Use the redacted
copy for that.

## What that means here

- **Test only with synthetic data generated in code** (`tests/`). Use obviously fake names
  (Quentin Fakerton, Marisol Testwell). Never copy a real document into this repo, not even
  "to reproduce a bug". Build a fake document with the same shape instead.
- **Never open a matter folder's `_redact/` subfolder.** `names.txt`, `keep.txt`, `key.csv`,
  `review.html`, `manifest.json` and `run.log` all hold real values, and `_redact/copies/`
  holds the redacted Word/PDF/image copies, whose pictures show whatever OCR didn't read.
- **Never open the input documents.** Run the CLI and report its counts.
- **Never open `* - restored.*` files** or `_redact/restored/`. They hold the real names.
- **Read a matter's `redacted\` subfolder only after the user says they've checked
  `review.html`.** Matters run before 0.2.0 have an older `* - redacted` folder beside them,
  with the same rule. Reach the `redacted\` folder by its full path; listing the matter
  folder to find it would show the original file names. It holds text only.
- **Published Word files, PDFs and images** (`publish` output) show the copies' pictures:
  open one only after the user has looked at it.
- **The CLI must never print document text, detected values, or the contents of names.txt,
  key.csv or review.html.** Counts and paths only. Exception messages must not echo document
  text either: raise `redact_local.errors.SafeError` with a fixed message, and send details to
  the private `_redact/run.log`. `tests/test_cli.py` checks this; keep it passing.
- **Don't run a recursive search from a directory that holds data.** Scope searches to `src/`,
  `tests/`, `config/`, `skill/` and `scripts/`.
- **No enforcement hook.** The skill is a working practice, not an enforced control, and the
  docs say so. Don't describe it as more than that.

## Layout

- `src/redact_local/`: `cli` (entry point), `netguard` (in-process network block, installed
  before heavy imports), `extract` (PDF/image/text to text), `ocrmodels` (the OCR model sets
  profiles.toml can name), `detect` (Presidio + spaCy + custom
  regexes), `patterns`, `citations`, `names` (names.txt), `placeholders` (key.csv), `review`
  (review.html), `restore`, `pipeline` (ties it together), `copies` (redacted Word/PDF/image
  copies and their metadata scrub), `docxml` (Word internals shared by extract and copies),
  `publish` (checked output copied out of the matter).
- `config/`: `keep.txt`, `keep-court-records.txt`, `profiles.toml`, `common-words.txt`.
- `skill/SKILL.template.md`: the skill. `scripts/install_skill.py` renders `skill/SKILL.md`
  (gitignored, holds local paths) and links it into `~/.claude/skills/redact-local`.

## Running tests

```
<venv>/Scripts/python -m pytest -q
```

Keep the venv outside any synced folder; the spaCy model is about 400 MB.
