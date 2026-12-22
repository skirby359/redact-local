"""OCR model sets (profiles.toml ``ocr_models``): the setting, the cache fingerprint, a set
that isn't installed, and reading with PP-OCRv6.

Synthetic data only (Quentin Fakerton, Marisol Testwell). The tests that read with PP-OCRv6
run when RapidOCR 3 and the set's files are installed:
    pip install -e ".[ocr-v6]"
    python scripts/fetch_ocr_models.py --models pp-ocrv6-small
"""

from __future__ import annotations

import hashlib
import importlib.util
import shutil

import pytest
from conftest import CLIENT, CONFIG, STAFF, assert_no_secrets, cli, outputs, render_png

from redact_local import config, extract, ocrmodels, pipeline
from redact_local.errors import SafeError, UsageError

V6 = ocrmodels.SETS["pp-ocrv6-small"]


def _installed(models) -> bool:
    return importlib.util.find_spec("rapidocr") is not None and all(
        (extract.models_dir() / f.name).is_file() and (extract.models_dir() / f.name).stat().st_size == f.size
        for f in models.files)


needs_v6 = pytest.mark.skipif(not _installed(V6), reason="RapidOCR 3 or the pp-ocrv6-small files not installed")


@pytest.fixture(autouse=True)
def default_set(monkeypatch):
    """extract keeps the chosen set for the process: every test starts and ends on the default."""
    monkeypatch.setattr(extract, "_MODELS", ocrmodels.DEFAULT)
    monkeypatch.setattr(extract, "_OCR", None)
    yield


def _config_with(tmp_path, setting: str):
    """A copy of the test config with [defaults] ocr_models set to ``setting``."""
    cfg = tmp_path / "config"
    shutil.copytree(CONFIG, cfg)
    p = cfg / "profiles.toml"
    text = p.read_text(encoding="utf-8")
    assert text.count('ocr_models = "pp-ocrv3"') == 1
    p.write_text(text.replace('ocr_models = "pp-ocrv3"', f'ocr_models = "{setting}"'), encoding="utf-8")
    return cfg


# ── the setting ──

def test_the_default_set_is_the_bundled_one_and_its_cache_id_is_what_0_4_0_wrote():
    assert config.load_profile("client", CONFIG).ocr_models == "pp-ocrv3" == ocrmodels.DEFAULT
    assert ocrmodels.SETS["pp-ocrv3"].bundled
    # The text-cache fingerprint for the default set is unchanged, so no matter is read again.
    assert extract.ocr_models_id().startswith("rapidocr-onnxruntime ")
    assert len(pipeline._earlier_fingerprints()) == 8     # schema 6's to 1's, then 0.4.0's two


def test_profiles_toml_chooses_the_set_and_refuses_an_unknown_one(tmp_path):
    cfg = _config_with(tmp_path / "a", "pp-ocrv6-small")
    assert config.load_profile("client", cfg).ocr_models == "pp-ocrv6-small"
    assert config.load_profile("strict", cfg).ocr_models == "pp-ocrv6-small"   # from [defaults]
    assert config.default_ocr_models(cfg) == "pp-ocrv6-small"
    with pytest.raises(UsageError, match="ocr_models"):
        config.load_profile("client", _config_with(tmp_path / "b", "tesseract"))


def test_every_set_s_files_are_pinned():
    for models in ocrmodels.SETS.values():
        for f in models.files:
            assert f.remote.endswith("/" + f.name) and f.size > 0
            assert len(f.sha256) == 64 and int(f.sha256, 16) >= 0


def test_each_set_reads_into_its_own_cache_and_0_4_0_entries_serve_only_the_default(monkeypatch):
    default = pipeline._extractor_fingerprint()
    monkeypatch.setattr(extract, "_MODELS", "pp-ocrv6-small")
    small = pipeline._extractor_fingerprint()
    assert "pp-ocrv6-small" in extract.ocr_models_id() and small != default
    # 0.4.0's cache entries hold PP-OCRv3 text: never taken over for another set. Schema 1's
    # to 6's (same models, named in their fingerprints) still are.
    six, five, four, three, two, one = (hashlib.sha256(f"extract schema {n}; {extract.ocr_models_id()}".encode()).hexdigest()[:16]
                                   for n in (6, 5, 4, 3, 2, 1))
    assert pipeline._earlier_fingerprints() == ((six, 6), (five, 5), (four, 4), (three, 3), (two, 2), (one, 1))


# ── a set that isn't installed ──

def test_a_run_with_a_set_that_is_not_installed_stops_before_reading(matter, tmp_path, monkeypatch):
    monkeypatch.setenv("REDACT_LOCAL_MODELS", str(tmp_path / "no-models"))
    render_png(matter / "Note.png", [f"{CLIENT} signed the contract."])
    with pytest.raises(SafeError, match="fetch_ocr_models.py --models pp-ocrv6-small"):
        pipeline.run(matter, "client", _config_with(tmp_path, "pp-ocrv6-small"))
    assert not (matter / "redacted").exists()
    # Nothing fell back to the default set.
    assert extract.ocr_models() == ocrmodels.DEFAULT and extract._OCR is None


def test_a_model_file_that_differs_from_the_pinned_one_is_refused(tmp_path, monkeypatch):
    models = tmp_path / "models"
    models.mkdir()
    for f in V6.files:   # right names and sizes, wrong bytes
        with (models / f.name).open("wb") as fh:
            fh.truncate(f.size)
    monkeypatch.setenv("REDACT_LOCAL_MODELS", str(models))
    with pytest.raises(SafeError, match="differs from the one pinned"):
        extract.use_ocr_models("pp-ocrv6-small")
    assert extract.ocr_models() == ocrmodels.DEFAULT


def test_the_cli_says_what_to_fetch_and_prints_no_document_text(matter, tmp_path, monkeypatch):
    monkeypatch.setenv("REDACT_LOCAL_MODELS", str(tmp_path / "no-models"))
    render_png(matter / "Note.png", [f"{CLIENT} and {STAFF} signed the contract."])
    proc = cli("run", str(matter), "--config", str(_config_with(tmp_path, "pp-ocrv6-small")))
    out = proc.stdout + proc.stderr
    assert proc.returncode != 0 and "fetch_ocr_models.py --models pp-ocrv6-small" in out
    assert_no_secrets(out)


# ── reading with PP-OCRv6 ──

@needs_v6
def test_pp_ocrv6_reads_a_scan_and_keeps_the_boxes_copies_black_out(tmp_path):
    extract.use_ocr_models("pp-ocrv6-small")
    lines = ["BUYER (NAME AND ADDRESS)", CLIENT, "1234 Fakewood Ave NE, Apt 5"]
    ex = extract.extract(render_png(tmp_path / "form.png", lines, size=28))
    for line in lines:
        assert line in ex.text
    layout = ex.regions[0].layout
    start = layout.text.index("Fakerton")
    boxes = layout.boxes(start, start + len("Fakerton"))
    assert boxes and all(x1 > x0 and y1 > y0 for x0, y0, x1, y1 in boxes)


@needs_v6
def test_a_run_with_pp_ocrv6_redacts_names_in_a_screenshot(matter, tmp_path):
    render_png(matter / "Chat 1.png", [f"From {STAFF}: please call me back", f"{CLIENT} owes the balance."])
    pipeline.run(matter, "client", _config_with(tmp_path, "pp-ocrv6-small"))
    out = outputs(matter)["Chat 1.png.txt"]
    assert "balance" in out
    for leaked in ("Quentin", "Fakerton", "Marisol", "Testwell"):
        assert leaked not in out, leaked
    # The redacted image copy is blacked out from the v6 boxes: read back, the names are gone.
    copy = matter / "_redact" / "copies" / "Chat 1.png"
    assert copy.is_file()
    back = extract.extract(copy).text
    assert "balance" in back and "Fakerton" not in back and "Testwell" not in back


@needs_v6
@pytest.mark.skipif(extract.cyrillic_model_path() is None, reason="Cyrillic OCR model not installed")
def test_cyrillic_lines_are_reread_under_pp_ocrv6(tmp_path):
    extract.use_ocr_models("pp-ocrv6-small")
    ex = extract.extract(render_png(tmp_path / "ru.png", ["Привет, меня зовут Квентин Фейкертон.",
                                                           "Contact: Marisol Testwell"], size=32))
    assert "Квентин Фейкертон" in ex.text and "Marisol Testwell" in ex.text
