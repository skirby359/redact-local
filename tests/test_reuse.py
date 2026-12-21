"""Reruns in seconds: the model's cache, the outputs and copies a rerun keeps, a run on one
file checking the matter, and check's per-file pre-filter. What a run redacts must be the
same with and without all of it. Synthetic data only: every name, word and file is invented.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import re
from pathlib import Path

import pytest
from conftest import CONFIG, assert_no_secrets, cli, outputs, render_png, run

from redact_local import check, copies, detect, extract, ledger, names, patterns, pipeline

NAMES = "Quentin Fakerton => CLIENT\nMarisol Testwell => MANAGER\n"
MEMO_KEY = str(Path("sub") / "memo.txt")   # as a run keys it: with this system's separator
LETTER = ("Quentin Fakerton wrote to Marisol Testwell about the lease. Call (206) 555-0142.\n"
          "The zorbleflax account is overdue.\n")
MEMO = "Memo for Quentin Fakerton about the parking space.\n"
FORM = "Form for Quentin Fakerton about the lease and the zorbleflax account."


def _build(root, with_pdf: bool = False):
    """A matter with two text files (one in a subfolder), a Word file and a picture."""
    import docx

    m = root / "Matter 070"
    (m / "_redact").mkdir(parents=True)
    (m / "_redact" / "names.txt").write_text(NAMES, encoding="utf-8")
    (m / "letter.txt").write_text(LETTER, encoding="utf-8")
    (m / "sub").mkdir()
    (m / "sub" / "memo.txt").write_text(MEMO, encoding="utf-8")
    d = docx.Document()
    d.add_paragraph(FORM)
    d.save(str(m / "form.docx"))
    render_png(m / "shot.png", ["Hello", "Signed by Quentin Fakerton"])
    if with_pdf:
        import pymupdf

        doc = pymupdf.open()
        doc.new_page().insert_text((72, 72), "Letter to Quentin Fakerton about the lease.", fontsize=11)
        doc.save(str(m / "plain.pdf"))
        doc.close()
    return m


def _add_name(m, line: str = "Zorbleflax => VENDOR\n") -> None:
    p = m / "_redact" / "names.txt"
    p.write_text(p.read_text(encoding="utf-8") + line, encoding="utf-8")


def _manifest(m) -> dict:
    return json.loads((m / "_redact" / "manifest.json").read_text(encoding="utf-8"))


def _engine(tmp_path, names_txt: str = "", cache=None, profile: str = "client", keep=None, **kw):
    from redact_local.config import load_common_words, load_keep_terms, load_profile

    p = tmp_path / "names.txt"
    p.write_text(names_txt, encoding="utf-8")
    prof = load_profile(profile, CONFIG)
    terms = load_keep_terms(prof, CONFIG, None) + list(keep or [])
    return detect.Engine(prof, terms, load_common_words(CONFIG), names.parse(p), model_cache=cache, **kw)


def _facts(a) -> tuple:
    """Everything an analysis decided, to compare two of them."""
    return ([(s.start, s.end, s.category, s.detector, s.ident, s.fixed, s.primary, s.kind) for s in a.spans],
            [(k.start, k.end, k.category, k.reason, k.detector) for k in a.kept],
            sorted(a.keep_hits), sorted(a.protected), a.misses)


# ── The model pass and its cache ───────────────────────────────────────────


TEXT = ("From: Marisol Testwell <mtestwell@example.org>\nTo: Quentin Fakerton\n\n"
        "Hi Quentin,\n\nZelphine Qorvath of Northside Example Brake called about ticket #4471029. "
        "The Dexron fluid for JANE FAKENAME is on order; see https://example.com/Parts and Unit B12.\n"
        "Best,\nYlvarra Qzm\n\nQUENTIN FAKERTON owes 1234567 for the Fakemotor Quillby   Vqzpl work.\n")


def test_a_cached_model_pass_gives_the_same_analysis(tmp_path, monkeypatch):
    cache = tmp_path / "model"
    plain = _engine(tmp_path, NAMES)
    first = _engine(tmp_path, NAMES, cache)
    again = _engine(tmp_path, NAMES, cache)
    monkeypatch.setattr(detect, "_CHUNK", 2000)                   # so a short text is cut into chunks
    filler = "the quick brown fox walks over the old stone bridge near the mill.\n"
    long_text = TEXT + filler * 60 + TEXT
    assert len(detect._chunks(long_text)) == 3
    for text, is_name in ((TEXT, False), ("Quentin Fakerton letter", True), (long_text, False), ("", False)):
        want = _facts(plain.analyze(text, is_name=is_name))
        assert _facts(first.analyze(text, is_name=is_name)) == want
        assert _facts(again.analyze(text, is_name=is_name)) == want
        if text is long_text:                                     # found in the second chunk too
            assert any(start > detect._CHUNK for start, *_ in want[0]) and any(m[0] > detect._CHUNK for m in want[4])
    assert (plain.model_runs, first.model_runs, first.model_reused) == (4, 4, 0)
    assert (again.model_runs, again.model_reused) == (0, 4) and again.model_used == first.model_used
    assert len(list(cache.glob("*.json"))) == 4
    # What is kept holds positions and labels, never a word of the text.
    stored = "\n".join(p.read_text(encoding="utf-8") for p in cache.glob("*.json"))
    labels = {"schema", "chars", "chunks", "true", "false", *detect.PRESIDIO_ENTITIES}
    assert all(w in labels or w.endswith("Recognizer") for w in set(re.findall(r"[^\W\d]+", stored)))


def test_possible_misses_from_the_token_table_match_the_models_own_tokens(tmp_path):
    """The model pass keeps only the tokens a possible miss can be made of. The misses built
    from them must be the ones the full token list gives (the loop as it was before)."""
    eng = _engine(tmp_path, NAMES, profile="strict")
    text = TEXT + "Dear Sir Or Madam at Example Motors,  Please Call  Robert at Fakewood-Qorvath LLC re: Invoice Zq9.\n"
    a = eng.analyze(text)
    named = {"LOCATION", "ORG", "NRP"}
    covered = [(s.start, s.end) for s in a.spans]
    covered += [(k.start, k.end) for k in a.kept if not (k.reason.startswith("policy") and k.category in named)]
    covered += [(x, y) for x, y, _ in (*a.keep_hits, *a.protected)]
    want, run_ = [], []
    doc = eng.analyzer.nlp_engine.process_text(text, "en").tokens
    for tok in [*doc, None]:
        flag = False
        if tok is not None:
            x, y, word = tok.idx, tok.idx + len(tok.text), tok.text
            flag = (len(word) >= 2 and word[0].isupper() and any(c.isalpha() for c in word)
                    and not tok.like_url and not tok.like_email
                    and not any(x < c1 and c0 < y for c0, c1 in covered)
                    and word.lower() not in eng.common and not eng.on_keep_list(word)
                    and not (tok.pos_ != "PROPN" and (word.lower() in eng.english or tok.lemma_.lower() in eng.english)))
        if flag:
            run_.append(tok)
            continue
        if run_:
            want.append((run_[0].idx, run_[-1].idx + len(run_[-1].text)))
            run_ = []
    got = [(x, y) for x, y, _v, why, _l in a.misses if why.startswith(("proper noun", "not in the English", "kept:"))]
    assert want and sorted(got) == sorted(want)


def test_the_faster_lookups_answer_as_the_plain_ones_did():
    """``_Cover`` and ``_line_above`` replace a scan of every interval and a split of the whole
    text above a line. They must answer exactly the same."""
    import random

    rng = random.Random(7)
    for _round in range(300):
        spans = [(a, a + rng.randint(0, 6)) for a in (rng.randint(0, 60) for _ in range(rng.randint(0, 8)))]
        cover = detect._Cover(spans)
        for _q in range(20):
            a = rng.randint(0, 66)
            b = a + rng.randint(0, 5)
            assert cover.overlaps(a, b) == any(detect._overlaps(a, b, c0, c1) for c0, c1 in spans)
    for _round in range(300):
        text = "".join(rng.choice(["a", "b", " ", ">", "\t", "\n", "\n"]) for _ in range(rng.randint(0, 40)))
        for i in range(len(text) + 1):
            ls = text.rfind("\n", 0, i) + 1
            want = next((ln for ln in reversed(text[:ls].split("\n")) if ln.strip(" \t>")), "")
            assert detect._line_above(text, ls) == want


def test_names_txt_is_not_in_the_models_key_but_the_keep_list_and_threshold_are(tmp_path):
    base = _engine(tmp_path, NAMES)._model_settings()
    assert _engine(tmp_path, NAMES + "Zelphine Qorvath => WITNESS\nVALUE: Unit B12\n")._model_settings() == base
    assert _engine(tmp_path, "")._model_settings() == base
    assert _engine(tmp_path, NAMES, focused=False)._model_settings() == base            # the review mode neither
    assert _engine(tmp_path, NAMES, keep=["Qorvath Brake"])._model_settings() != base   # a names.txt KEEP line too
    eng = _engine(tmp_path, NAMES)
    eng.common = {*eng.common, "zorbleflax"}
    assert eng._model_settings() != base
    eng = _engine(tmp_path, NAMES)
    eng.profile.score_threshold = 0.9
    assert eng._model_settings() != base
    eng = _engine(tmp_path, NAMES)
    schema = detect.DETECT_SCHEMA
    try:
        detect.DETECT_SCHEMA = schema + 1
        assert eng._model_settings() != base
    finally:
        detect.DETECT_SCHEMA = schema


def test_a_new_name_reaches_a_text_whose_model_pass_is_cached(tmp_path):
    cache = tmp_path / "model"
    text = "The zorbleflax account was opened by Quentin Fakerton and Zelphine Qorvath.\n"
    before = _engine(tmp_path, NAMES, cache, profile="strict").analyze(text)
    assert not any(text[s.start:s.end].lower() == "zorbleflax" for s in before.spans)
    eng = _engine(tmp_path, NAMES + "Zorbleflax => VENDOR\n", cache, profile="strict")
    after = eng.analyze(text)
    assert (eng.model_runs, eng.model_reused) == (0, 1)
    assert [s.fixed for s in after.spans if text[s.start:s.end] == "zorbleflax"] == ["VENDOR"]
    assert _facts(after) == _facts(_engine(tmp_path, NAMES + "Zorbleflax => VENDOR\n", profile="strict").analyze(text))


def test_a_damaged_or_foreign_cache_entry_is_not_used(tmp_path):
    cache = tmp_path / "model"
    eng = _engine(tmp_path, NAMES, cache)
    want = _facts(eng.analyze(TEXT))
    entry = next(cache.glob("*.json"))
    good = entry.read_text(encoding="utf-8")
    data = json.loads(good)
    bad = [good[: len(good) // 2], "{}", json.dumps({**data, "schema": detect.DETECT_SCHEMA + 1}),
           json.dumps({**data, "chars": data["chars"] + 1}),
           json.dumps({**data, "chunks": [[0, [["PERSON", 0, len(TEXT) + 50, "SpacyRecognizer"]], [], []]]}),
           json.dumps({**data, "chunks": [[0, [["NOT_A_TYPE", 0, 4, "x"]], [], []]]})]
    for raw in bad:
        entry.write_text(raw, encoding="utf-8")
        eng = _engine(tmp_path, NAMES, cache)
        assert _facts(eng.analyze(TEXT)) == want and (eng.model_runs, eng.model_reused) == (1, 0)
        assert json.loads(entry.read_text(encoding="utf-8")) == data          # written again, whole


def test_the_model_pass_source_is_pinned_to_detect_schema():
    """A change to anything the model pass is made of can make a cached pass stale: one that
    hides a detection the new code would make. If this fails, decide whether the same text
    and settings can now yield something else. If so, bump detect.DETECT_SCHEMA. Then pin the
    new hash here."""
    from redact_local import config

    parts = [detect.Engine.__init__, detect.Engine._model_pass, detect.Engine._capitals_names,
             detect.Engine._ordinary, detect.Engine.on_keep_list, detect._chunks, detect._analyzer,
             detect.english_words, detect._trim, config.flexible_term_body, config.normalize_term,
             config.term_is_case_sensitive]
    source = "\n".join(inspect.getsource(f) for f in parts)
    source += repr([sorted(detect.PRESIDIO_ENTITIES.items()), sorted(detect._NER_MAPPING.items()), detect._CHUNK,
                    detect._CAPS_WORD.pattern, sorted(detect._IRREGULAR_PLURALS.items())])
    pin = hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]
    assert (detect.DETECT_SCHEMA, pin) == (1, "69d36f565523119d"), "the model pass changed: see this test's docstring"


# ── A rerun does only what changed ─────────────────────────────────────────


def test_only_what_changed_is_read_analyzed_and_copied(tmp_path, monkeypatch):
    m = _build(tmp_path)
    copies_dir = m / "_redact" / pipeline.COPIES
    read, passes, made = [], [], []
    real_extract, real_pass, real_copy = extract.extract, detect.Engine._model_pass, copies.make_copy
    monkeypatch.setattr(extract, "extract", lambda p: read.append(p) or real_extract(p))
    monkeypatch.setattr(detect.Engine, "_model_pass", lambda self, text: passes.append(text) or real_pass(self, text))
    monkeypatch.setattr(copies, "make_copy", lambda src, *a, **kw: made.append(src.name) or real_copy(src, *a, **kw))

    def counts():
        return (sum(1 for p in read if p.parent != copies_dir and copies_dir not in p.parents),
                sum(1 for p in read if p.parent == copies_dir), len(passes), len(made))

    def stamps():
        files = [*(m / "redacted").rglob("*.txt"), *copies_dir.rglob("*.*")]
        return {str(p.relative_to(m)): p.stat().st_mtime_ns for p in files}

    first = run(m, "strict")
    texts = len(set(passes))
    assert counts() == (4, 2, texts, 2) and texts == len(passes) == 9        # 4 files, 5 name parts
    assert first.summary["reuse"] == {"files": 4, "new": 4, "changed": 0, "unchanged": 0, "kept": 0, "rewritten": 0,
                                      "model_passes_run": 9, "model_passes_reused": 0, "cache": True}
    assert "zorbleflax" in "\n".join(outputs(m).values())
    assert len(list((m / "_redact" / pipeline.CACHE / pipeline.MODEL_CACHE).glob("*.json"))) == 9
    rec = _manifest(m)["sources"]["form.docx"]
    assert rec["copy"]["status"] == "written" and rec["copy"]["replaced"] == 1 and len(rec["copy_basis"]) == 32
    assert_no_secrets(json.dumps(rec))

    # 1. Nothing changed: nothing is read, analyzed by the model, copied or written again,
    #    and the summary says what the first run's did.
    before, at = counts(), stamps()
    second = run(m, "strict")
    assert counts() == before and stamps() == at
    assert second.summary["reuse"] == {"files": 4, "new": 0, "changed": 0, "unchanged": 4, "kept": 4, "rewritten": 0,
                                       "model_passes_run": 0, "model_passes_reused": 9, "cache": True}
    for key in ("copies", "redactions", "possible_misses", "possible_misses_by_level", "kept", "files", "pages"):
        assert second.summary[key] == first.summary[key], key
    assert second.reuse["kept"] == {"letter.txt", "form.docx", "shot.png", MEMO_KEY}
    # The kept copies' readings are still cached: the check that follows doesn't OCR them again.
    assert check.run_check(m, CONFIG).copies == 2 and counts() == before

    # 2. A name added to names.txt: the model is not run again, and the name is taken out of
    #    every file that has it. Only those files are written again, and only their copies made.
    _add_name(m)
    third = run(m, "strict")
    assert counts() == (before[0], before[1] + 1, before[2], before[3] + 1) and made[-1] == "form.docx"
    assert "zorbleflax" not in "\n".join(outputs(m).values()).lower()
    assert "zorbleflax" not in extract.extract(copies_dir / "form.docx").text.lower()
    assert third.reuse["rewritten"] == {"letter.txt", "form.docx"} and third.reuse["kept"] == {"shot.png", MEMO_KEY}
    assert {k: v for k, v in stamps().items() if "memo" in k or "shot" in k} \
        == {k: v for k, v in at.items() if "memo" in k or "shot" in k}
    assert third.summary["reuse"]["model_passes_run"] == 0

    # 3. A new file and a changed one: those two are read and analyzed, nothing else.
    before = counts()
    (m / "new.txt").write_text("Marisol Testwell sent the keys back.\n", encoding="utf-8")
    (m / "sub" / "memo.txt").write_text(MEMO + "It is the second space.\n", encoding="utf-8")
    fourth = run(m, "strict")
    assert counts() == (before[0] + 2, before[1], before[2] + 3, before[3])       # two texts and one new name part
    assert (fourth.reuse["new"], fourth.reuse["changed"]) == ({"new.txt"}, {MEMO_KEY})
    assert fourth.reuse["kept"] == {"letter.txt", "form.docx", "shot.png"} and not fourth.reuse["rewritten"]
    # The caches hold what this run used and nothing else.
    cache = m / "_redact" / pipeline.CACHE
    assert len(list((cache / pipeline.MODEL_CACHE).glob("*.json"))) == 11
    assert len(list(cache.glob("*.pkl"))) == 5 and len(list((cache / pipeline.COPY_CACHE).glob("*.pkl"))) == 2

    # 4. A file removed: its output and copy go, the rest stay as they are.
    at = stamps()
    (m / "shot.png").unlink()
    fifth = run(m, "strict")
    assert not (copies_dir / "shot.png").exists() and not (m / "redacted" / "shot.png.txt").exists()
    assert fifth.summary["reuse"]["kept"] == 4 and {k: v for k, v in at.items() if "shot" not in k} == stamps()
    assert len(list((cache / pipeline.COPY_CACHE).glob("*.pkl"))) == 1

    # 5. --no-cache does all of it again.
    before = counts()
    sixth = run(m, "strict", use_cache=False)
    assert counts() == (before[0] + 4, before[1] + 1, before[2] + 9, before[3] + 1)
    assert sixth.summary["reuse"]["kept"] == 0 and sixth.summary["reuse"]["rewritten"] == 4
    assert sixth.summary["reuse"]["cache"] is False and sixth.summary["reuse"]["model_passes_reused"] == 0


def test_an_output_or_copy_someone_changed_is_written_again(tmp_path):
    m = _build(tmp_path)
    run(m, "strict")
    out = m / "redacted" / "letter.txt.txt"
    good = out.read_bytes()
    out.write_bytes(good + b"edited by hand\n")
    copy = m / "_redact" / pipeline.COPIES / "form.docx"
    made = copy.read_bytes()
    copy.write_bytes(made[:-1] + bytes([made[-1] ^ 1]))
    res = run(m, "strict")
    assert out.read_bytes() == good and res.reuse["rewritten"] == {"letter.txt", "form.docx"}
    assert "Quentin" not in extract.extract(copy).text
    # A copy that is missing is made again; so is every copy when the way copies are made changes.
    copy.unlink()
    (m / "redacted" / "shot.png.txt").unlink()
    res = run(m, "strict")
    assert copy.is_file() and res.reuse["rewritten"] == {"form.docx", "shot.png"}
    schema = copies.COPY_SCHEMA
    try:
        copies.COPY_SCHEMA = schema + 1
        res = run(m, "strict")
    finally:
        copies.COPY_SCHEMA = schema
    assert res.reuse["rewritten"] == {"form.docx", "shot.png"} and res.reuse["kept"] == {"letter.txt", MEMO_KEY}
    # --no-copies removes the copies, as it always did; the next run makes them again.
    res = run(m, "strict", copies=False)
    assert not copy.exists() and _manifest(m)["sources"]["form.docx"]["copy"] is None
    assert run(m, "strict").summary["copies"]["written"] == 2


def test_a_withheld_copy_is_not_tried_again_until_something_changes(tmp_path, monkeypatch):
    m = _build(tmp_path)
    made = []
    real = copies.make_copy

    def withhold(src, dst, *a, **kw):
        made.append(src.name)
        if src.suffix == ".png":
            return copies.CopyResult(None, "withheld", "A scanned page or image has ink OCR didn't read.",
                                     withheld_kind="unread-ink")
        return real(src, dst, *a, **kw)

    monkeypatch.setattr(copies, "make_copy", withhold)
    first = run(m, "strict")
    assert first.summary["copies"]["withheld_unread_ink"] == 1 and sorted(made) == ["form.docx", "shot.png"]
    second = run(m, "strict")
    assert len(made) == 2 and second.summary["copies"] == first.summary["copies"]
    assert second.reuse["kept"] >= {"shot.png"}
    review = (m / "_redact" / "review.html").read_text(encoding="utf-8")
    assert "redacted copy withheld: A scanned page or image has ink OCR didn&#x27;t read." in review
    # What may have been a passing trouble is always tried again: a copy that failed, one that
    # was not made, one that couldn't be read back.
    for again in (copies.CopyResult(None, "failed", "The copy could not be made (details in run.log)."),
                  copies.CopyResult(None, "not made", "The file could not be opened."),
                  copies.CopyResult(None, "withheld", "The copy could not be read back to check it.",
                                    withheld_kind="readable")):
        monkeypatch.setattr(copies, "make_copy", lambda src, *a, result=again, **kw: made.append(src.name) or result)
        run(m, "strict", use_cache=False)
        count = len(made)
        res = run(m, "strict")
        assert len(made) == count + 2 and res.reuse["rewritten"] >= {"form.docx", "shot.png"}, again.status
    # One withheld because a value could still be read in it is settled, like the ink.
    monkeypatch.setattr(copies, "make_copy", lambda src, *a, **kw: made.append(src.name) or copies.CopyResult(
        None, "withheld", "1 redacted value(s) could still be read in the copy.", residue=1, withheld_kind="readable"))
    run(m, "strict", use_cache=False)
    count = len(made)
    res = run(m, "strict")
    assert len(made) == count and res.summary["copies"]["withheld_readable"] == 2


def test_a_kept_output_takes_the_name_it_would_be_given(tmp_path):
    """Two files whose redacted names collide are numbered in order. When a new file takes
    the first name, the file that had it is written again under the second."""
    m = tmp_path / "Matter 071"
    (m / "_redact").mkdir(parents=True)
    (m / "_redact" / "names.txt").write_text(NAMES, encoding="utf-8")
    (m / "Quentin Fakerton note.txt").write_text("A note about the lease.\n", encoding="utf-8")
    run(m, "strict")
    assert list(outputs(m)) == ["[CLIENT] note.txt.txt"]
    (m / "Fakerton, Quentin note.txt").write_text("Another note about the parking space.\n", encoding="utf-8")
    for use_cache in (True, False):
        res = run(m, "strict", use_cache=use_cache)
        outs = outputs(m)
        assert sorted(outs) == ["[CLIENT] note (2).txt.txt", "[CLIENT] note.txt.txt"]
        assert "parking space" in outs["[CLIENT] note.txt.txt"] and "lease" in outs["[CLIENT] note (2).txt.txt"]
        assert _manifest(m)["outputs"] == {"Fakerton, Quentin note.txt": "[CLIENT] note.txt.txt",
                                           "Quentin Fakerton note.txt": "[CLIENT] note (2).txt.txt"}
    assert res.summary["stale_outputs_not_removed"] == 0


# ── With and without the caches: the same result ───────────────────────────


def _snapshot(m, with_check: bool) -> dict:
    """Everything a run decided and wrote, without what differs from run to run by design
    (times, the run's id, how much was reused, the bytes of a Word or PDF copy)."""
    private = m / "_redact"
    manifest = _manifest(m)
    volatile = {"run_at", "run_id", "timing", "reuse"}
    summary = json.loads((m / "redacted" / "_summary.json").read_text(encoding="utf-8"))
    copies_dir = private / pipeline.COPIES
    findings = check.run_check(m, CONFIG).findings if with_check else []
    return {
        "outputs": {k: v for k, v in outputs(m).items()},
        "key": (private / "key.csv").read_text(encoding="utf-8"),
        "names": (private / "names.txt").read_text(encoding="utf-8"),
        "sources": {s: {k: v for k, v in rec.items() if k != "copy_sha256"} for s, rec in manifest["sources"].items()},
        "tables": {k: manifest[k] for k in ("outputs", "copies", "publish_names", "left_in")},
        "summary": {k: v for k, v in summary.items() if k not in volatile},
        "copies": {str(p.relative_to(copies_dir)): extract.extract(p).text
                   for p in sorted(copies_dir.rglob("*.*"))},
        "copy_names": sorted(str(p.relative_to(copies_dir)) for p in copies_dir.rglob("*.*")),
        "findings": sorted((f.kind, f.value, f.placeholder, len(f.hits), f.grade) for f in findings),
        "review": (private / "review.html").read_text(encoding="utf-8").split("<h2>Possible misses", 1)[1],
    }


@pytest.mark.parametrize("profile", ["client", "strict"])
def test_a_run_redacts_the_same_with_and_without_the_caches(tmp_path, profile):
    import shutil

    cached = _build(tmp_path / "cached", with_pdf=True)
    plain = tmp_path / "plain" / cached.name                   # the same files, byte for byte
    shutil.copytree(cached, plain)
    reused = []

    def step(change=None, with_check: bool = False):
        """The same change and the same run on both matters; they must come out the same
        (``with_check``: and a check of each must find the same)."""
        for m in (cached, plain):
            if change:
                change(m)
        a = run(cached, profile)
        run(plain, profile, use_cache=False)
        reused.append(a.summary["reuse"])
        one, two = _snapshot(cached, with_check), _snapshot(plain, with_check)
        for part in one:
            assert one[part] == two[part], part
        return one

    def edit(m):
        (m / "sub" / "memo.txt").write_text(MEMO + "Zelphine Qorvath signed for it.\n", encoding="utf-8")
        (m / "new.txt").write_text("Marisol Testwell sent the keys back to Zelphine.\n", encoding="utf-8")
        (m / "shot.png").unlink()

    first = step(with_check=True)
    assert "zorbleflax" in "\n".join(first["outputs"].values())
    step()                                                     # nothing changed
    assert reused[-1]["kept"] == 5 and reused[-1]["model_passes_run"] == 0
    third = step(_add_name)                                    # a name added (in client: and names.txt saved)
    assert "zorbleflax" not in "\n".join(third["outputs"].values()).lower()
    assert "zorbleflax" not in "\n".join(third["copies"].values()).lower()
    assert reused[-1]["model_passes_run"] == 0 and reused[-1]["kept"] >= 1 and reused[-1]["rewritten"] >= 2
    step(edit)                                                 # a file changed, one added, one removed
    assert (reused[-1]["new"], reused[-1]["changed"]) == (1, 1) and reused[-1]["kept"] >= 2
    last = step(lambda m: _add_name(m, "Zelphine Qorvath => WITNESS\nVALUE: parking space\n"), with_check=True)
    assert reused[-1]["model_passes_run"] == 0 and "parking space" not in "\n".join(last["outputs"].values())


# ── A run on one file checks the matter ────────────────────────────────────


def test_a_run_on_one_file_leaves_a_fresh_check_and_a_right_list(tmp_path):
    m = tmp_path / "Matter 072"
    (m / "_redact").mkdir(parents=True)
    (m / "_redact" / "names.txt").write_text(NAMES, encoding="utf-8")
    files = {"letter.txt": "Quentin Fakerton wrote to Marisol Testwell about the gizmo account.\n",
             "note.txt": "Marisol Testwell called about the deposit.\n",
             "sub/memo.txt": "Memo for Quentin Fakerton about the parking space.\n"}
    for name, text in files.items():
        (m / name).parent.mkdir(parents=True, exist_ok=True)
        (m / name).write_text(text, encoding="utf-8")
    private, out = m / "_redact", m / "redacted"
    run(m)
    check.run_check(m, CONFIG)
    assert ledger.clear(m).cleared_total == 3

    def public() -> dict:
        return json.loads((out / ledger.PUBLIC).read_text(encoding="utf-8"))

    def fresh() -> bool:
        return ledger._fresh_check(private, out) is not None

    # A new file, run alone: it is checked, and the list is right for the whole matter.
    (m / "new.txt").write_text("Marisol Testwell sent the keys back.\n", encoding="utf-8")
    proc = cli("run", str(m / "new.txt"), "--config", str(CONFIG), cwd=tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "Files: 1 (1 new, 0 changed, 0 unchanged: 0 kept as they were, 0 rewritten)" in proc.stdout
    section = proc.stdout.split("Check (run as part of this run):")[1]
    assert "The check looked at every output file in the matter" in section
    assert "Output files checked: 4" in section and "Files: 3 cleared (not listed), 1 new, 0 reopened" in section
    assert "Before anyone reads the output" not in proc.stdout
    assert fresh() and public()["checked"] is True and public()["waiting"] == 1
    assert public()["cleared"] == ["letter.txt.txt", "note.txt.txt", "sub/memo.txt.txt"]
    assert ledger.clear(m, "new.txt").cleared_now == 1 and public()["waiting"] == 0
    assert_no_secrets(proc.stdout + proc.stderr)

    # names.txt gains a value that a cleared file outside the run still shows. A run on a
    # subfolder (nothing changed in it: its file is kept) doesn't rewrite that other file.
    # Its check finds the value there, so that file is not listed as open to read.
    _add_name(m, "VALUE: gizmo account\n")
    proc = cli("run", str(m / "sub"), "--config", str(CONFIG), cwd=tmp_path)
    assert proc.returncode == 5, proc.stdout + proc.stderr
    assert "Files: 1 (0 new, 0 changed, 1 unchanged: 1 kept as they were, 0 rewritten)" in proc.stdout
    assert "Known values still in the output: 1" in proc.stdout and "Needs your eye: 1 finding in 1 file" in proc.stdout
    assert fresh() and public()["checked"] is True
    assert public()["cleared"] == ["new.txt.txt", "note.txt.txt", "sub/memo.txt.txt"] and public()["waiting"] == 1
    assert "gizmo" in (out / "letter.txt.txt").read_text(encoding="utf-8")
    assert_no_secrets(proc.stdout + proc.stderr)
    # The whole matter, run: the value goes, and every file is open to read again.
    proc = cli("run", str(m), "--config", str(CONFIG), cwd=tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "Files: 4 (0 new, 0 changed, 4 unchanged: 3 kept as they were, 1 rewritten)" in proc.stdout
    assert "This run covered one file or subfolder" not in proc.stdout
    assert "gizmo" not in (out / "letter.txt.txt").read_text(encoding="utf-8")
    assert fresh() and len(public()["cleared"]) == 4 and public()["waiting"] == 0
    # A run that isn't checked (run --no-check) leaves nothing listed until a check has looked.
    run(m, target=m / "note.txt")
    assert not fresh() and public()["checked"] is False and public()["cleared"] == []


# ── check: a file that can't hold a value isn't searched for it ────────────


def test_fold_agrees_with_case_insensitive_matching():
    """Two characters a case-insensitive pattern treats as the same must fold to the same
    string, or the pre-filter could skip a file that holds a match."""
    import _sre

    casefix = pytest.importorskip("re._casefix")
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        while parent.get(x, x) != x:
            x = parent[x]
        return x

    for a, others in casefix._EXTRA_CASES.items():
        for c in others:
            if find(a) != find(c):
                parent[find(c)] = find(a)
    groups: dict[int, set[int]] = {}
    for cp in range(0x110000):
        if not 0xD800 <= cp <= 0xDFFF:
            low = _sre.unicode_tolower(cp)
            groups.setdefault(find(low), set()).update((cp, low))
    assert not [g for g in groups.values() if len({patterns.fold(chr(c)) for c in g}) > 1]
    # The cases plain casefold gets wrong, and the words the pre-filter looks for.
    rx = patterns.known_value_regex("Fakertin", "PERSON")
    for text in ("FAKERTİN", "fakertın", "Fakertin"):
        assert rx.search(text) and patterns.longest_word("Fakertin", "PERSON") in patterns.fold(text)
    assert patterns.longest_word("1234 Fakewood Ave NE", "ADDRESS") == "fakewood"
    assert patterns.longest_word("(206) 555-0142", "PHONE") == "" and patterns.longest_word("--", "PERSON") == ""


def test_check_finds_the_same_with_and_without_the_pre_filter(tmp_path, monkeypatch):
    m = _build(tmp_path)
    (m / "third.txt").write_text("Nothing about anyone here, only the lease.\n", encoding="utf-8")
    run(m, "strict")
    out = m / "redacted"
    (out / "letter.txt.txt").write_text((out / "letter.txt.txt").read_text(encoding="utf-8")
                                        + "QUENTIN  FAKERTON and marisol-testwell were here. Fakerton signed. "
                                        "Call 206.555.0142.\n", encoding="utf-8")
    (out / "sub" / "memo.txt.txt").write_text((out / "sub" / "memo.txt.txt").read_text(encoding="utf-8")
                                              + "Testwell, Marisol\n", encoding="utf-8")

    def findings():
        res = check.run_check(m, CONFIG)
        return sorted((f.kind, f.value, f.placeholder, sorted((h.file, h.line) for h in f.hits)) for f in res.findings)

    searched = []
    real = check._Doc.folded.fget
    monkeypatch.setattr(check._Doc, "folded", property(lambda d: searched.append(d.rel) or real(d)))
    with_filter = findings()
    assert {kind for kind, *_ in with_filter} >= {"known", "word"} and searched
    monkeypatch.setattr(patterns, "fold", lambda text: "")
    monkeypatch.setattr(patterns, "longest_word", lambda value, category="": "")
    assert findings() == with_filter
