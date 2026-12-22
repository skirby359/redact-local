"""Turn a source file into plain text, on this machine.

- PDF: PyMuPDF text layer. A page with (almost) no text is rendered and OCR'd, and so is a
  searchable scan's page, whose text layer the page doesn't show (hidden_layer_page), a page
  whose text layer has no letters behind its glyphs (unreadable_layer_page), and a
  page whose text layer is split into scraps over a full-page picture (split_layer_page).
  Large images on a text page are OCR'd too, so text inside an embedded
  screenshot isn't lost. Files attached to the PDF are read as well: a PDF
  Portfolio is just a cover page plus these, and a page can carry a paperclip
  attachment.
- PNG/JPG/WEBP/BMP/TIFF/GIF: RapidOCR, with the models the profile's ``ocr_models``
  names (ocrmodels.py): the PP-OCRv3 models inside rapidocr-onnxruntime by default, or
  PP-OCRv6 on RapidOCR 3. A set whose files or engine aren't installed stops the run; it
  never falls back to another set, which would read the files differently.
  The default model reads Latin and Chinese script only: Cyrillic comes out as
  lookalike Latin ("npoeKToB" for "проектов"). Lines that look like that are
  re-read with the East Slavic model if scripts/fetch_ocr_models.py installed it,
  and counted as unread Cyrillic (flagged for a manual check) if not.
- TXT/MD: read as text. EML: headers and body; attachments are named, not opened. Pictures
  the body shows (pasted, inline, or carried in the HTML as data: URLs) are OCR'd, after the
  body text.
- DOCX: every part that holds text (python-docx, if installed): body, tables, content
  controls, text boxes, every header and footer, footnotes, endnotes and comments, with
  tracked changes accepted (deleted text left out, inserted text read). Pictures placed in
  the file are OCR'd where they sit, so a screenshot pasted into a Word file is read like
  one on a PDF page.

A picture's text is marked as OCR'd (PICTURE_HEAD), so the OCR rules apply to it
(detect.ocr_ranges). On a PDF text page the pictures come after the text layer, so their text
runs to the end of the page; in a Word file and an email typed text goes on after a picture,
so its text ends at a PICTURE_END line.

Only text comes out. Images are never copied anywhere.
"""

from __future__ import annotations

from redact_local import netguard

netguard.install()

import email  # noqa: E402
import hashlib  # noqa: E402
import io  # noqa: E402
import logging  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import sys  # noqa: E402
import unicodedata  # noqa: E402
from dataclasses import dataclass, field  # noqa: E402
from email import policy  # noqa: E402
from html.parser import HTMLParser  # noqa: E402
from pathlib import Path  # noqa: E402

from redact_local import ocrmodels  # noqa: E402
from redact_local.errors import SafeError  # noqa: E402
from redact_local.textnorm import normalize_text  # noqa: E402

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif"}
TEXT_EXT = {".txt", ".md", ".markdown"}
SUPPORTED = IMAGE_EXT | TEXT_EXT | {".pdf", ".eml", ".docx"}

MIN_TEXT_CHARS = 25        # fewer characters than this on a PDF page -> OCR it
PAGE_DPI = 300
REGION_DPI = 200
REGION_MIN_SHARE = 0.10    # OCR embedded images covering >= 10% of a text page
# Longest side, in pixels, of anything handed to OCR. Phone-scanner apps can size each PDF
# page from the photo's pixels at 72 per inch (a 35 x 46 in "page"): at 300 DPI that is a
# 145 MP render, and the OCR model fails to allocate memory. Letter and legal pages at
# 300 DPI fit under this, so ordinary documents render exactly as before.
MAX_OCR_SIDE = 4200
# Pictures in a Word file or an email's body smaller than this are bullets, rules and spacers,
# not text.
DOCX_PICTURE_MIN_SIDE = 12   # pixels
DOCX_PICTURE_MIN_AREA = 1500
MAX_DOCX_PICTURES = 500      # distinct pictures OCR'd per Word file or email
VECTOR_PICTURE_DPI = 200     # a WMF sized at 72 DPI is rendered at this instead
MAX_ATTACHMENT_DEPTH = 3   # a portfolio inside a portfolio inside a portfolio
MAX_ATTACHMENTS = 1000     # per file on disk, all levels: nested copies can multiply from a few KB
SNIFF_MAX_BYTES = 64 * 2**20   # an attached file with no usable extension is only unpacked to check its type below this

# The text a file yields, as a number. A cached extraction (_redact\cache\) is reused while
# this number and the OCR models (ocr_models_id) are the same, whatever else in the tool
# changes: a new version no longer reads every file again, and the text a cleared file was
# cleared on stays the text it has (ledger.py).
#
# BUMP IT ON PURPOSE, in the same commit, whenever a change here, in textnorm.py or in
# docxml.py makes any file yield different text: other characters, another order, a page
# marker, an "[OCR]" label, a constant above that decides what is OCR'd. Every matter then
# reads its files again once (OCR included) and every cleared file re-opens as "read
# differently". Leave it alone for a change that yields the same text.
#
# 1: the text 0.4.0 yields.
# 2: a page with a text layer split into scraps over a full-page picture is read by OCR, as a
#    scanned page (split_layer_page).
# 3: words a PDF text page spells out one letter at a time (letters in a form's boxes, or drawn
#    with wide gaps) are read as words (spelled_text).
# 4: a searchable scan's page, whose text layer the page doesn't show (the scanner's own OCR,
#    drawn invisible or under the picture), is read by OCR, as a scanned page, without the
#    layer (hidden_layer_page). And on a page turned by its /Rotate, a picture is measured and
#    OCR'd where the page shows it: before, its rectangle (in the page's unturned coordinates)
#    was cut with the turned page's, and the crop OCR'd was another part of the page.
# 5: the text of a picture in a Word file ends at a PICTURE_END line.
# 6: the pictures an email's body shows are OCR'd (PICTURE_HEAD to PICTURE_END, after the body),
#    and a picture Outlook puts beside the body with no file attached is one of them rather than
#    an attachment.
# 7: a PDF page whose text layer has no letters behind its glyphs (a re-saved PDF whose fonts
#    lost their Unicode maps) is read by OCR, as a scanned page (unreadable_layer_page).
# Nothing else changed in 2 to 7: an entry made under an earlier schema is taken over for a
# file same_as_schema clears (pipeline._extract_cached).
EXTRACT_SCHEMA = 7

# The lines around text OCR'd from a picture inside a file (see the module's docstring).
PICTURE_HEAD = "[text in embedded image]"
PICTURE_END = "[end of text in embedded image]"

log =logging.getLogger("redact_local.extract")  # the pipeline sends this to the private run.log


@dataclass
class Extracted:
    text: str
    kind: str
    pages: int = 0
    text_pages: int = 0
    ocr_pages: int = 0
    ocr_regions: int = 0
    images_ocr: int = 0
    images_unread: int = 0         # pictures in a DOCX or an email's body that couldn't be opened: their text isn't in the output
    attachments: int = 0           # files attached to a PDF that were read
    attachments_skipped: int = 0   # not opened: an unsupported type, or an email's attachment
    attachments_failed: int = 0    # attached to a PDF but couldn't be read: the run is partial
    cyrillic_lines: int = 0        # OCR lines re-read with the Cyrillic model
    cyrillic_unread: int = 0       # OCR lines that look like misread Cyrillic, left as read (no model)
    notes: list[str] = field(default_factory=list)  # private: shown in review.html only
    # Where OCR read each region, kept in memory so the redacted copy can box what was
    # redacted without reading the picture again. Never written anywhere.
    regions: list = field(default_factory=list)


def share_box(x0: float, y0: float, x1: float, y1: float, chars: int, lo: int, hi: int) -> tuple[float, float, float, float]:
    """The box of characters ``lo:hi`` of an OCR item ``chars`` long: their share of its
    width, padded by half a character each side and 15% of the height above and below.
    OCR gives a box per item, not per character, so this is an estimate (used by the
    redacted copies and by ``exhibit``)."""
    cw, h = (x1 - x0) / max(chars, 1), y1 - y0
    return x0 + cw * lo - 0.5 * cw, y0 - 0.15 * h, x0 + cw * hi + 0.5 * cw, y1 + 0.15 * h


@dataclass
class OcrLayout:
    """One OCR read: the text as extraction wrote it, and where each part of it sits."""
    text: str
    items: list   # (x0, y0, x1, y1, text) per OCR item, in the OCR'd array's pixels
    where: list   # (start, end, item) of each item's text in ``text``
    scores: list = field(default_factory=list)   # OCR confidence (0-1) per item

    def boxes(self, a: int, b: int) -> list[tuple[float, float, float, float]]:
        """Pixel boxes covering ``text[a:b]``: for each OCR item it touches, the share of the
        item's width those characters take, padded by half a character and 15% of the height."""
        out = []
        for s0, s1, k in self.where:
            lo, hi = max(a, s0), min(b, s1)
            if lo >= hi:
                continue
            x0, y0, x1, y1, item = self.items[k]
            out.append(share_box(x0, y0, x1, y1, len(item), lo - s0, hi - s0))
        return out


@dataclass
class OcrRegion:
    kind: str                      # "pdf-page" (scanned page), "pdf-image" (picture on a text page), "image", "picture"
    layout: OcrLayout
    page: int = 0                  # PDF page index, or the frame of an image
    clip: tuple | None = None      # pdf-image: the picture's rectangle on the page as shown (turned by its /Rotate)
    size: tuple[int, int] = (0, 0)  # the OCR'd array's width and height
    scale: float = 1.0             # image and picture: the picture's pixels per OCR'd pixel
    key: bytes = b""               # picture: sha256 of the picture's bytes in the Word file


def _read(src: Path | bytes) -> bytes:
    """A file on disk, or the bytes of a file embedded in a PDF."""
    return src.read_bytes() if isinstance(src, Path) else src


# ── OCR ────────────────────────────────────────────────────────────────────

_OCR = None
CYRILLIC_MODEL = "eslav_PP-OCRv5_rec_mobile.onnx"   # Russian, Ukrainian, Belarusian, and Latin
_MIN_SCORE = 0.5                                     # RapidOCR's own text_score: lines below it are dropped
# OCR lines re-read in Cyrillic, and lines that looked misread with no model to re-read them.
# extract() reports the change over one file.
_STATS = {"cyrillic": 0, "unread": 0}


def models_dir() -> Path:
    """Where scripts/fetch_ocr_models.py puts optional models: inside the venv, so they stay
    out of synced folders. REDACT_LOCAL_MODELS overrides it."""
    env = os.environ.get("REDACT_LOCAL_MODELS")
    return Path(env) if env else Path(sys.prefix) / "share" / "redact-local" / "models"


def cyrillic_model_path() -> Path | None:
    p = models_dir() / CYRILLIC_MODEL
    return p if p.is_file() else None


_VERSIONS: dict[str, str] = {}
_MODELS = ocrmodels.DEFAULT   # the model set OCR uses: the profile's ocr_models (use_ocr_models)


def use_ocr_models(name: str) -> None:
    """Read with the model set ``name`` (a key of ocrmodels.SETS) from now on, and check now
    that it is installed: a run stops before it reads anything rather than failing file by
    file. The pipeline calls this with the profile's ``ocr_models``."""
    global _MODELS, _OCR
    if name not in ocrmodels.SETS:
        raise SafeError("Unknown OCR model set in profiles.toml (ocr_models).")
    models = ocrmodels.SETS[name]
    if not models.bundled:
        _model_files(models)
        import importlib.util

        if importlib.util.find_spec("rapidocr") is None:
            raise SafeError(_NO_RAPIDOCR3.format(name=name))
    if name != _MODELS:
        _MODELS, _OCR = name, None


def ocr_models() -> str:
    return _MODELS


def _version(package: str) -> str:
    if package not in _VERSIONS:
        from importlib import metadata

        try:
            _VERSIONS[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            _VERSIONS[package] = "unknown"
    return _VERSIONS[package]


def ocr_models_id() -> str:
    """What identifies the OCR models, for the extraction cache's fingerprint. For the
    default set, the rapidocr-onnxruntime version (its detection and recognition models ship
    inside the package) and the Cyrillic model's file name, or "none" when it isn't
    installed: exactly what 0.4.0 used, so its cache stays good. For another set, the
    RapidOCR 3 version, the set's name and its files' pinned SHA256s. Read from package
    metadata: nothing is imported."""
    cyr = cyrillic_model_path()
    cyrillic = f"cyrillic {cyr.name if cyr else 'none'}"
    models = ocrmodels.SETS[_MODELS]
    if models.bundled:
        return f"rapidocr-onnxruntime {_version('rapidocr-onnxruntime')}; {cyrillic}"
    files = " ".join(f.sha256[:16] for f in models.files)
    return f"rapidocr {_version('rapidocr')}; {models.name} {files}; {cyrillic}"


def _ocr_engine():
    """The OCR engine for the current model set: called with a BGR array, it returns
    ``([(box, text, score), ...], seconds)`` as rapidocr-onnxruntime does."""
    global _OCR
    if _OCR is None:
        models = ocrmodels.SETS[_MODELS]
        if models.bundled:
            from rapidocr_onnxruntime import RapidOCR

            engine = RapidOCR()
            engine.text_recognizer = _ScriptAwareRecognizer(engine.text_recognizer, _cyrillic_recognizer())
            _OCR = engine
        else:
            _OCR = _RapidOCR3(models, _model_files(models), _cyrillic_recognizer())
    return _OCR


_NO_RAPIDOCR3 = ("The OCR models the profile names ({name}) run on RapidOCR 3, which is not installed: "
                 "pip install -e \"<clone>[ocr-v6]\" with the venv's python, or set ocr_models back to "
                 "\"pp-ocrv3\" in profiles.toml.")
_VERIFIED: dict[tuple[str, str], dict[str, Path]] = {}   # (set, models folder) -> its files, checked once


def _model_files(models) -> dict[str, Path]:
    """The set's files in the models folder, each checked against its pinned SHA256 (once
    per process). A file that is missing or different stops the run: reading with other
    models would give other text, and the cache would take it for this set's."""
    key = (models.name, str(models_dir()))
    if key in _VERIFIED:
        return _VERIFIED[key]
    out = {}
    for role, f in (("det", models.det), ("rec", models.rec), ("cls", models.cls)):
        p = models_dir() / f.name
        ok = p.is_file() and p.stat().st_size == f.size
        if ok:
            h = hashlib.sha256()
            with p.open("rb") as fh:
                for block in iter(lambda: fh.read(1 << 20), b""):
                    h.update(block)
            ok = h.hexdigest() == f.sha256
        if not ok:
            raise SafeError(f"The OCR models the profile names ({models.name}) are not installed, or a file differs "
                            f"from the one pinned. Run scripts/fetch_ocr_models.py --models {models.name} with the "
                            "venv's python, or set ocr_models back to \"pp-ocrv3\" in profiles.toml.")
        out[role] = p
    _VERIFIED[key] = out
    return out


class _RapidOCR3:
    """RapidOCR 3 with one set's model files, called like rapidocr-onnxruntime's engine.

    Pages are not shrunk (RapidOCR 3 would cut a 300 DPI page to 2000 pixels; the pipeline
    already caps renders at MAX_OCR_SIDE), and its logging is kept to errors, which never
    hold document text."""

    def __init__(self, models, files: dict[str, Path], cyrillic):
        try:
            from rapidocr import OCRVersion, RapidOCR
        except ImportError:
            raise SafeError(_NO_RAPIDOCR3.format(name=models.name)) from None
        version = OCRVersion(models.ocr_version)
        self.engine = RapidOCR(params={
            "Global.log_level": "error",
            "Global.text_score": _MIN_SCORE,
            "Global.max_side_len": MAX_OCR_SIDE,
            "Det.model_path": str(files["det"]),
            "Det.ocr_version": version,
            "Rec.model_path": str(files["rec"]),
            "Rec.ocr_version": version,
            "Cls.model_path": str(files["cls"]),
        })
        base = self.engine._load_rec_model()   # built now, so the wrapper below is the one used
        self.engine.text_rec = _ScriptAwareRecognizer3(base, cyrillic)

    def __call__(self, bgr):
        out = self.engine(bgr)
        if not getattr(out, "txts", None):
            return [], 0.0
        boxes = [[[float(x), float(y)] for x, y in box] for box in out.boxes]
        return [[b, t, float(s)] for b, t, s in zip(boxes, out.txts, out.scores)], float(out.elapse)


def _cyrillic_recognizer():
    path = cyrillic_model_path()
    if path is None:
        return None
    from rapidocr_onnxruntime.ch_ppocr_v3_rec import TextRecognizer

    # The model carries its own character list, which TextRecognizer reads.
    return TextRecognizer({"model_path": str(path), "use_cuda": False, "rec_img_shape": [3, 48, 320],
                           "rec_batch_num": 6})


# What the default model makes of Cyrillic: Greek or Cyrillic letters from its own character
# set, lowercase-uppercase flips inside a word ("npoeKToB", "MeHA"), and digits glued to
# lowercase letters (6 for б, 3 for з, 4 for ч, 0 for о: "6onee", "3OByT").
_CYR_OR_GREEK = re.compile(r"[Ͱ-ϿЀ-ӿ]")
_OCR_TOKEN = re.compile(r"[A-Za-z0-9]+")
_ORDINAL = re.compile(r"\d+(?:st|nd|rd|th|s)")
_GLUED_DIGIT = re.compile(r"[a-z][0346]|[0346][a-z]")
# A flip into a capital that isn't the start of a lowercase run ("GitHub", "iPhone" are fine).
_ODD_FLIP = re.compile(r"[a-z][A-Z](?:[A-Z0-9]|[a-z]?$)")


def _garbled(token: str) -> bool:
    if sum(c.isalpha() for c in token) < 2 or _ORDINAL.fullmatch(token):
        return False
    flips = len(re.findall(r"[a-z][A-Z]", token))
    return bool(_GLUED_DIGIT.search(token)) or flips >= 2 or bool(_ODD_FLIP.search(token))


def misread_cyrillic(line: str) -> bool:
    """True if an OCR line from the default model looks like Cyrillic read as Latin."""
    if _CYR_OR_GREEK.search(line):
        return True
    tokens = [t for t in _OCR_TOKEN.findall(line) if sum(c.isalpha() for c in t) >= 2]
    if not tokens:
        return False
    bad = sum(1 for t in tokens if _garbled(t))
    return bad >= 1 and bad / len(tokens) >= 0.3 and (bad >= 2 or len(tokens) <= 2)


_LAT_TO_CYR = str.maketrans("aceopxyACEHKMOPTXB", "асеорхуАСЕНКМОРТХВ")
_CYR_TO_LAT = str.maketrans("асеорхуАСЕНКМОРТХВіІјЈѕЅ", "aceopxyACEHKMOPTXBiIjJsS")


def _is_cyr(c: str) -> bool:
    return "Ѐ" <= c <= "ӿ"


def _cyr_share(text: str) -> float:
    letters = [c for c in text if c.isalpha()]
    return sum(map(_is_cyr, letters)) / len(letters) if letters else 0.0


def fix_homoglyphs(text: str) -> str:
    """Make each word one script: a Latin "a" in a Cyrillic word becomes "а", a Cyrillic "о"
    in a Latin word becomes "o". Mixed words don't match names or keep-list terms."""
    def fix(m: re.Match) -> str:
        w = m.group(0)
        cyr = sum(map(_is_cyr, w))
        lat = sum(1 for c in w if c.isascii() and c.isalpha())
        if cyr > lat:
            return w.translate(_LAT_TO_CYR)
        if lat > cyr:
            return w.translate(_CYR_TO_LAT)
        return w
    return re.sub(r"[^\W\d_]+", fix, text)


def _merge(default: str, cyrillic: str) -> str:
    """The Cyrillic model's line, keeping the default model's reading of Latin words when the
    two split the line into the same words (the Cyrillic model reads "GitHub" as "GitНиb")."""
    dw, cw = default.split(" "), cyrillic.split(" ")
    if len(dw) != len(cw):
        return fix_homoglyphs(cyrillic)
    out = []
    for d, c in zip(dw, cw):
        c = fix_homoglyphs(c)
        # A word that is still partly Latin after the fix ("GіtНиb") is a Latin word the
        # Cyrillic model misread; the default model read it.
        latin_left = any(ch.isascii() and ch.isalpha() for ch in c)
        out.append(d if latin_left and not _CYR_OR_GREEK.search(d) else c)
    return " ".join(out)


class _ScriptAwareRecognizer:
    """RapidOCR's recognizer, with lines that look like misread Cyrillic re-read by the
    Cyrillic model. Its line wins only if it is mostly Cyrillic, so English stays with the
    default model. Once two lines in a picture turn out Cyrillic, the rest are re-read too,
    which catches Cyrillic lines that happened to look like plain Latin ("He Mory")."""

    def __init__(self, base, cyrillic):
        self.base = base
        self.cyrillic = cyrillic

    def __call__(self, crops):
        res, elapse = self.base(crops)
        return self.recheck(crops, [list(r) for r in res], elapse)

    def suspect(self, text: str) -> bool:
        return misread_cyrillic(text)

    def recheck(self, crops, res, elapse):
        suspects = [i for i, (text, _score) in enumerate(res) if self.suspect(text)]
        if not suspects:
            return res, elapse
        if self.cyrillic is None:
            _STATS["unread"] += len(suspects)
            return res, elapse
        replaced, more = self._reread(crops, res, suspects)
        elapse += more
        if replaced >= 2:
            done = set(suspects)
            n, more = self._reread(crops, res, [i for i in range(len(res)) if i not in done])
            replaced, elapse = replaced + n, elapse + more
        _STATS["cyrillic"] += replaced
        return res, elapse

    def _reread(self, crops, res, idx) -> tuple[int, float]:
        if not idx:
            return 0, 0.0
        found, elapse = self.cyrillic([crops[i] for i in idx])
        n = 0
        for i, (text, score) in zip(idx, found):
            if float(score) >= _MIN_SCORE and _cyr_share(text) >= 0.5:
                res[i] = [_merge(res[i][0], text), score]
                n += 1
        return n, elapse


def dropped_letters(text: str) -> bool:
    """True if an OCR line from PP-OCRv6 looks like it held letters the model has no
    characters for. PP-OCRv6 has no Cyrillic: it reads a Cyrillic word as nothing, leaving
    the spaces and punctuation around it ("    ", ",    .", ":  "), with high confidence.
    On English it puts two spaces together only in lines it can't read at all."""
    return bool(text) and (not text.strip() or "  " in text)


class _ScriptAwareRecognizer3(_ScriptAwareRecognizer):
    """The same, around RapidOCR 3's recognizer, which takes a TextRecInput and returns a
    TextRecOutput. The Cyrillic model still runs on rapidocr-onnxruntime's recognizer. A line
    is also re-read when PP-OCRv6 seems to have dropped its letters (``dropped_letters``):
    otherwise a Cyrillic name would leave no trace in the text, nor a box to black out."""

    def suspect(self, text: str) -> bool:
        return misread_cyrillic(text) or dropped_letters(text)

    def __call__(self, args):
        out = self.base(args)
        if out.txts is None:
            return out
        crops = [args.img] if not isinstance(args.img, list) else args.img
        res, _elapse = self.recheck(crops, [[t, s] for t, s in zip(out.txts, out.scores)], 0.0)
        out.txts = tuple(t for t, _s in res)
        out.scores = tuple(float(s) for _t, s in res)
        return out


def ocr_layout(rgb) -> OcrLayout:
    """OCR an RGB numpy array: lines in reading order, and where each piece sits."""
    import numpy as np

    bgr = np.ascontiguousarray(rgb[:, :, ::-1])
    result, _ = _ocr_engine()(bgr)
    if not result:
        return OcrLayout("", [], [])
    boxes, scores = [], []
    for box, text, score in result:
        ys = [p[1] for p in box]
        xs = [p[0] for p in box]
        boxes.append((min(xs), min(ys), max(xs), max(ys), text))
        try:
            scores.append(float(score))
        except (TypeError, ValueError):
            scores.append(0.0)
    order = sorted(range(len(boxes)), key=lambda k: ((boxes[k][1] + boxes[k][3]) / 2, boxes[k][0]))
    lines: list[dict] = []
    for k in order:
        _x0, top, _x1, bottom, _t = boxes[k]
        mid, height = (top + bottom) / 2, max(1.0, bottom - top)
        if lines and abs(mid - lines[-1]["mid"]) <= max(4.0, 0.45 * height):
            lines[-1]["items"].append(k)
        else:
            lines.append({"mid": mid, "items": [k]})
    parts, where, pos = [], [], 0
    for n, line in enumerate(lines):
        if n:
            parts.append("\n")
            pos += 1
        for m, k in enumerate(sorted(line["items"], key=lambda k: boxes[k][0])):
            if m:
                parts.append(" ")
                pos += 1
            text = boxes[k][4]
            parts.append(text)
            where.append((pos, pos + len(text), k))
            pos += len(text)
    return OcrLayout("".join(parts), boxes, where, scores)


def ocr_array(rgb) -> str:
    """OCR an RGB numpy array; return lines in reading order."""
    return ocr_layout(rgb).text


def _pil_to_rgb(img):
    """RGB array; transparent areas become white (black would hide dark text from OCR).
    Shrunk to fit MAX_OCR_SIDE."""
    import numpy as np
    from PIL import Image

    if img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        img = Image.alpha_composite(background, rgba)
    rgb = img.convert("RGB")
    if max(rgb.size) > MAX_OCR_SIDE:
        rgb.thumbnail((MAX_OCR_SIDE, MAX_OCR_SIDE), Image.Resampling.LANCZOS)
    return np.array(rgb)


def _ocr_dpi(rect, dpi: int) -> int:
    """``dpi``, lowered if needed so a render of ``rect`` fits MAX_OCR_SIDE."""
    longest = max(abs(rect.width), abs(rect.height))
    if longest <= 0:
        return dpi
    return max(1, min(dpi, int(72 * MAX_OCR_SIDE / longest)))


def _pixmap_to_rgb(pix):
    import numpy as np

    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.n == 1:
        arr = np.repeat(arr, 3, axis=2)
    return arr[:, :, :3]


# ── per type ───────────────────────────────────────────────────────────────

MAX_FRAMES = 50


def _ocr_frames(img, regions: list | None = None, kind: str = "image", key: bytes = b"") -> tuple[str, int]:
    """OCR every frame of an open image (a multi-page TIFF, a GIF), up to MAX_FRAMES.
    Each frame's layout is added to ``regions`` when given."""
    from PIL import ImageSequence

    parts = []
    frames = 0
    for frame in ImageSequence.Iterator(img):
        frames += 1
        if frames > MAX_FRAMES:
            break
        rgb = _pil_to_rgb(frame)
        layout = ocr_layout(rgb)
        parts.append(layout.text)
        if regions is not None:
            regions.append(OcrRegion(kind, layout, page=frames - 1, size=(rgb.shape[1], rgb.shape[0]),
                                     scale=frame.width / max(rgb.shape[1], 1), key=key))
    return "\n\n".join(p for p in parts if p), frames


def _image(src: Path | bytes) -> Extracted:
    from PIL import Image, UnidentifiedImageError

    try:
        img = Image.open(io.BytesIO(_read(src)))
    except (UnidentifiedImageError, OSError):
        raise SafeError("An image file could not be opened.") from None
    regions: list = []
    with img:
        text, frames = _ocr_frames(img, regions)
    # Marked like an OCR'd PDF page, so the OCR-only rules (form labels, misspelled names) apply.
    ex = Extracted(text="[OCR]\n" + text if text.strip() else "", kind="image", pages=frames, ocr_pages=frames,
                   images_ocr=1, regions=regions)
    if not ex.text.strip():
        ex.notes.append("OCR found no text.")
    return ex


# A PDF text layer can be split into scraps the page doesn't show: words broken by real space
# characters that take no room ("Qu entin Fa ker ton", printed as "Quentin Fakerton"), as some
# web-page and designer exports write it. Names in it can't be matched, and when a picture fills
# the page under it, the picture's OCR reads the same text a second time. In English about a
# quarter of the words have one or two letters; a split layer has far more.
SPLIT_SHORT_SHARE = 0.35   # this share of the layer's words one or two letters long or more...
SPLIT_MIN_WORDS = 40       # ...out of at least this many words...
SPLIT_MARGIN = 0.10        # ...while OCR of the page has this much less (it reads the page normally)
SPLIT_OCR_LETTERS = 0.7    # ...and reads at least this share of the layer's letters
COVER_SHARE = 0.98         # one picture covers this much of the page: a background or a scan
_LETTERS = re.compile(r"[^\W\d_]+")


def short_word_share(text: str) -> tuple[int, float]:
    """(words, share of them one or two letters long)."""
    words = _LETTERS.findall(text)
    return len(words), (sum(len(w) <= 2 for w in words) / len(words) if words else 0.0)


def _unrotated_rect(page):
    """The page's rectangle in the coordinates its text, pictures and drawing log use: those
    ignore the page's /Rotate, ``page.rect`` doesn't. (``page.get_pixmap(clip=)`` takes the
    turned ones: a rectangle from here times ``page.rotation_matrix``.)"""
    return page.rect * page.derotation_matrix


def _covered(page) -> bool:
    """One picture covers the whole page."""
    full = _unrotated_rect(page)
    area = abs(full.width * full.height) or 1.0
    for img in page.get_images(full=True):
        try:
            rects = page.get_image_rects(img[0])
        except Exception:
            continue
        for rect in rects:
            rect = rect & full
            if not rect.is_empty and abs(rect.width * rect.height) / area >= COVER_SHARE:
                return True
    return False


def _letters(text: str) -> int:
    return sum(len(w) for w in _LETTERS.findall(text))


def _reads_better(layer: str, ocr: str) -> bool:
    """OCR of the whole page reads it normally where the layer is split: far fewer one- and
    two-letter words, and most of the layer's letters (so the layer isn't text the page hides)."""
    return (short_word_share(ocr)[1] <= short_word_share(layer)[1] - SPLIT_MARGIN
            and _letters(ocr) >= SPLIT_OCR_LETTERS * _letters(layer))


def split_layer_page(page, text: str) -> bool:
    """True for a text page whose layer looks split into scraps and that one picture covers:
    it is OCR'd whole (``_pdf``, ``exhibit``). ``text``: the page's text layer."""
    words, share = short_word_share(text)
    return words >= SPLIT_MIN_WORDS and share >= SPLIT_SHORT_SHARE and _covered(page)


# A PDF text layer can spell words one letter at a time: letters typed into a form's boxes (a
# comb field, flattened), or drawn with wide gaps. MuPDF puts a space between every two letters
# and starts a new line at a wide gap ("Q U E N T\nI\nN\nF\nA K E R T O N"), so no name in it
# matches, and with no picture under it there is no OCR to fall back on. Such a stretch of
# one-character words on one baseline is read back into words from where the letters sit
# (spelled_text): a gap well over the stretch's usual one (an empty box, a space) is a space,
# any other is no gap.
SPELLED_MIN_RUN = 3        # one-character words in a row on one baseline...
SPELLED_PAGE_RUN = 2       # ...or this many on a page where most words are one character
SPELLED_PAGE_SHARE = 0.5   # (this share of its 10+ words)
SPELLED_MAX_PITCH = 2.5    # font sizes apart at most, centre to centre: further apart they are a table's columns
SPELLED_BREAK = 1.5        # a gap over this many times the usual one (plus a tenth of the size) parts two words
SPELLED_STEADY = 0.15      # the usual gap is measured the way that varies least within this share:
#                            centre to centre (letters centred in boxes), left edge to left edge
#                            (letters set in boxes), or edge to edge (letters drawn with wide gaps)
_ONE_CHAR_PAIR = re.compile(r"(?<!\S)\S\s+\S(?!\S)")   # two one-character words in a row


@dataclass
class LayerChar:
    """One character of a PDF page's text layer, as ``layer_chars`` reads it."""
    c: str
    bbox: tuple | None   # None for a line end
    line: int            # the text line it is on; every letter of a spelled-out stretch is on the first one's


@dataclass
class _Glyph:
    c: str
    bbox: tuple | None
    line: int
    size: float = 0.0
    y: float = 0.0       # baseline
    flat: bool = False   # on a left-to-right line


def _spellable(c: str) -> bool:
    """A character a box on a form can hold: a letter, digit or punctuation mark, "$" or "+"."""
    cat = unicodedata.category(c)
    return cat[0] in "LNPM" or cat in ("Sc", "Sm")


def _step(a: _Glyph, b: _Glyph) -> float:
    """Centre to centre."""
    return (b.bbox[0] + b.bbox[2] - a.bbox[0] - a.bbox[2]) / 2


def _next_letter(a: _Glyph, b: _Glyph) -> bool:
    """``b`` can be the letter after ``a`` in words spelled out on one line, an empty box or two
    between them at most."""
    size = max(a.size, b.size)
    return (size > 0 and min(a.size, b.size) >= 0.8 * size and abs(a.y - b.y) <= 0.2 * size
            and 0 < _step(a, b) <= 2 * SPELLED_MAX_PITCH * size)


def _spelled_out(run: list[_Glyph]) -> bool:
    """Most of the letters are close enough together to be words, not a table's columns."""
    steps = sorted(_step(a, b) for a, b in zip(run, run[1:]))
    return steps[(len(steps) - 1) // 2] <= SPELLED_MAX_PITCH * max(g.size for g in run)


def _word_breaks(run: list[_Glyph]) -> list[bool]:
    """For each gap between two letters of a spelled-out stretch: whether it parts two words."""
    size = max(g.size for g in run)
    pairs = list(zip(run, run[1:]))
    # On a tie, the first: edge to edge, where a word's space adds the most (in Courier with a
    # space between letters and two between words, the step from centre to centre grows by half).
    measures = (
        [b.bbox[0] - a.bbox[2] for a, b in pairs],      # edge to edge
        [_step(a, b) for a, b in pairs],                # centre to centre
        [b.bbox[0] - a.bbox[0] for a, b in pairs],      # left edge to left edge
    )
    best = None
    for values in measures:
        usual = max(0.0, sorted(values)[(len(values) - 1) // 2])   # most gaps are inside words
        steady = sum(abs(v - usual) <= SPELLED_STEADY * usual + 0.05 * size for v in values)
        if best is None or steady > best[0]:
            best = (steady, values, usual)
    _steady, values, usual = best
    return [v > SPELLED_BREAK * usual + 0.1 * size for v in values]


def layer_chars(page, flags) -> tuple[list[LayerChar], int]:
    """A PDF page's text layer as characters with their boxes, line by line, each line ended by
    "\\n", as MuPDF reads it, except that stretches of one-character words spelled out on one
    baseline are read as words: the spaces and line ends between their letters become a space
    where the gap parts two words (its box: the gap) and nothing elsewhere. Returns the
    characters and how many of those gaps now read differently (0: the page reads as MuPDF
    reads it)."""
    glyphs: list[_Glyph] = []
    n = 0
    for block in page.get_text("rawdict", flags=flags).get("blocks", []):
        for line in block.get("lines", []):
            dx, dy = line.get("dir", (1.0, 0.0))
            flat = dx > 0 and abs(dy) < 1e-3
            got = False
            for span in line.get("spans", []):
                size = float(span.get("size") or 0.0)
                for ch in span.get("chars", []):
                    glyphs.append(_Glyph(ch["c"], tuple(ch["bbox"]), n, size, float(ch["origin"][1]), flat))
                    got = True
            if got:
                glyphs.append(_Glyph("\n", None, n))
                n += 1
    words: list[tuple[int, int]] = []   # (first, end) of each run of characters that aren't spaces
    k = 0
    while k < len(glyphs):
        if glyphs[k].c.isspace():
            k += 1
            continue
        end = k
        while end < len(glyphs) and not glyphs[end].c.isspace():
            end += 1
        words.append((k, end))
        k = end

    def one(w: tuple[int, int]) -> bool:
        g = glyphs[w[0]]
        return (w[1] - w[0] == 1 and g.flat and len(g.c) == 1 and _spellable(g.c)
                and g.bbox[2] > g.bbox[0] and g.size > 0)

    ones = [one(w) for w in words]
    shortest = (SPELLED_PAGE_RUN if len(words) >= 10 and sum(ones) >= SPELLED_PAGE_SHARE * len(words)
                else SPELLED_MIN_RUN)
    runs: list[list[int]] = []
    current: list[int] = []
    for w, single in zip(words + [(len(glyphs), len(glyphs))], ones + [False]):
        if single and current and _next_letter(glyphs[current[-1]], glyphs[w[0]]):
            current.append(w[0])
            continue
        if len(current) >= shortest and _spelled_out([glyphs[i] for i in current]):
            runs.append(current)
        current = [w[0]] if single else []
    join: dict[int, tuple[int, str, tuple | None]] = {}   # letter -> (next letter, what goes between, its box)
    line_of: dict[int, int] = {}
    changed = 0
    for run in runs:
        breaks = _word_breaks([glyphs[i] for i in run])
        for i in run:
            line_of[i] = glyphs[run[0]].line
        for (i, j), brk in zip(zip(run, run[1:]), breaks):
            a, b = glyphs[i].bbox, glyphs[j].bbox
            box = (a[2], min(a[1], b[1]), b[0], max(a[3], b[3])) if brk else None
            new = " " if brk else ""
            changed += "".join(g.c for g in glyphs[i + 1:j]) != new
            join[i] = (j, new, box)
    out: list[LayerChar] = []
    k = 0
    while k < len(glyphs):
        g = glyphs[k]
        out.append(LayerChar(g.c, g.bbox, line_of.get(k, g.line)))
        if k in join:
            j, new, box = join[k]
            if new:
                out.append(LayerChar(new, box, line_of[k]))
            k = j
        else:
            k += 1
    return out, changed


def spelled_text(page, flags, text: str) -> str:
    """The page's text: ``text`` (MuPDF's own reading of the page with ``flags``), or, where it
    spells words out one letter at a time, the layer with those read as words (``layer_chars``)."""
    if not _ONE_CHAR_PAIR.search(text):
        return text
    chars, changed = layer_chars(page, flags)
    return "".join(ch.c for ch in chars) if changed else text


# A searchable scan: a scanned page that carries the scanner's own OCR as a text layer the page
# doesn't show, drawn invisible (render mode 3, as most scanners and OCR tools write it) or under
# the picture. Read as a text page, its words came out twice, from that layer and from OCR of the
# picture, and every near-duplicate misread became another name. It is read like any scanned page
# instead: OCR of the whole page at the scan DPI, without the layer. Unless that OCR reads clearly
# less than the layer (a blank or faint picture, or text the page hides on purpose): then the page
# is read as before, layer and picture both, so nothing in it goes unread.
HIDDEN_SHARE = 0.5          # this share of the layer's characters can't be seen...
HIDDEN_OCR_LETTERS = 0.7    # ...and OCR of the page reads at least this share of the layer's letters


def _picture_to_read(page) -> bool:
    """A picture covers REGION_MIN_SHARE of the page or more, so a text page's OCR reads it."""
    full = _unrotated_rect(page)
    area = abs(full.width * full.height) or 1.0
    for img in page.get_images(full=True):
        try:
            rects = page.get_image_rects(img[0])
        except Exception:
            continue
        for rect in rects:
            rect = rect & full
            if not rect.is_empty and abs(rect.width * rect.height) / area >= REGION_MIN_SHARE:
                return True
    return False


def _hidden_chars(page) -> tuple[int, int]:
    """(characters in the page's text layer, those the page doesn't show): drawn invisible
    (render mode 3, or fully transparent), or under an opaque picture drawn after them (one
    with a mask, such as a watermark PNG laid over the page, lets the text show through).
    Spaces aren't counted. Text spans and pictures are numbered in the order they are drawn."""
    import pymupdf

    pictures = [(info["number"], pymupdf.Rect(info["bbox"])) for info in page.get_image_info()
                if not info.get("has-mask")]
    total = hidden = 0
    for span in page.get_texttrace():
        n = sum(1 for c in span["chars"] if c[0] < 0 or not chr(c[0]).isspace())
        if not n:
            continue
        total += n
        if span.get("type") == 3 or span.get("opacity", 1.0) == 0:
            hidden += n
            continue
        box, seq = pymupdf.Rect(span["bbox"]), span.get("seqno", -1)
        area = box.width * box.height
        for k, rect in pictures:
            if k > seq and (((box & rect).get_area() >= 0.9 * area) if area > 0 else rect.contains(box.tl)):
                hidden += n
                break
    return total, hidden


def hidden_layer_page(page, text: str) -> bool:
    """True for a text page with a picture OCR would read, whose layer the page mostly doesn't
    show (a searchable scan): it is OCR'd whole (``_pdf``, ``exhibit``). ``text``: the page's
    text layer."""
    if len(text.strip()) < MIN_TEXT_CHARS or not _picture_to_read(page):
        return False
    total, hidden = _hidden_chars(page)
    return total > 0 and hidden >= HIDDEN_SHARE * total


# A PDF draws glyphs, and a font's Unicode map says which letters they are. Some programs drop
# that map when they save a PDF again (Ghostscript can): the page looks the same, but nothing
# says what its glyphs mean, and MuPDF hands out the glyph numbers as if they were characters.
# Names in that gibberish can't be matched, and a redacted copy would still show them. Such a
# page is read like a scanned one, by OCR, without the layer. In ordinary PDFs a few percent of
# the characters at most have no letter known (bullets, tick boxes). A page where only a few
# words are in such a font stays under the share and is read from its layer.
UNREADABLE_SHARE = 0.10        # this share of the layer's characters have no letter known...
UNREADABLE_OCR_LETTERS = 0.7   # ...and OCR of the page reads this share of the letters that are known


def _known_text(page) -> str:
    """The page's text layer with U+FFFD for each character MuPDF knows no letter for (by
    default it gives the glyph's number in the font instead)."""
    import pymupdf

    flags = pymupdf.TEXTFLAGS_TEXT & ~pymupdf.TEXT_PRESERVE_LIGATURES & ~pymupdf.TEXT_CID_FOR_UNKNOWN_UNICODE
    return page.get_text("text", flags=flags) or ""


def unreadable_layer_page(page, text: str) -> bool:
    """True for a text page whose layer mostly can't be turned into letters: it is OCR'd whole
    (``_pdf``, ``exhibit``). ``text``: the page's text layer."""
    if len(text.strip()) < MIN_TEXT_CHARS:
        return False
    known = [c for c in _known_text(page) if not c.isspace()]
    return bool(known) and known.count("\ufffd") >= UNREADABLE_SHARE * len(known)


def _pdf_pages_same(p: Path, schema: int) -> bool:
    """Steps 1 to 3 of ``same_as_schema``, which read PDF pages differently: whether ``p`` yields
    the same text under schema 4 as under ``schema`` (1, 2 or 3). Schema 2 reads a PDF with a
    page ``split_layer_page`` picks differently from schema 1; schema 3 also reads a PDF with a
    text page that ``spelled_text`` reads differently; schema 4 also reads a PDF with a hidden
    text layer (``hidden_layer_page``) or a picture to OCR on a page turned by its /Rotate
    differently. A PDF with files attached (they aren't looked into) or a password is taken to
    read differently. Anything but a PDF reads the same."""
    if p.suffix.lower() != ".pdf":
        return True
    import pymupdf

    flags = pymupdf.TEXTFLAGS_TEXT & ~pymupdf.TEXT_PRESERVE_LIGATURES
    try:
        with pymupdf.open(p) as doc:
            if doc.needs_pass or doc.embfile_count() or any(
                    True for page in doc for _a in page.annots(types=[pymupdf.PDF_ANNOT_FILE_ATTACHMENT])):
                return False
            for page in doc:
                text = page.get_text("text", flags=flags) or ""
                if len(text.strip()) < MIN_TEXT_CHARS:
                    continue
                if schema < 2 and split_layer_page(page, text):
                    return False
                if schema < 3 and spelled_text(page, flags, text) != text:
                    return False
                if schema < 4 and (hidden_layer_page(page, text) or (page.rotation and _picture_to_read(page))):
                    return False
    except Exception:
        return False
    return True


# A relationship to a picture, in any of a Word file's .rels parts (any namespace's "/image").
_IMAGE_REL = re.compile(rb'Type="[^"]*/image"')


def same_as_schema_4(p: Path) -> bool:
    """Whether ``p`` yields the same text under schema 5 as under schema 4: anything but a Word
    file with a picture in it (whose text now ends at PICTURE_END) or a PDF with files attached
    (one may be such a Word file). Whether a picture holds text isn't looked into: any picture
    counts. A file that can't be looked into counts as changed."""
    ext = p.suffix.lower()
    if ext == ".docx":
        import zipfile

        try:
            with zipfile.ZipFile(p) as z:
                for info in z.infolist():
                    name = info.filename.lower()
                    if "/media/" in f"/{name}" or (name.endswith(".rels") and _IMAGE_REL.search(z.read(info))):
                        return False
        except Exception:
            return False
        return True
    if ext == ".pdf":
        return not _attaches_files(p)
    return True


def _attaches_files(p: Path) -> bool:
    """Whether a PDF has files attached (or can't be looked into: it counts as having some)."""
    import pymupdf

    try:
        with pymupdf.open(p) as doc:
            return doc.needs_pass or bool(_attached_files(doc))
    except Exception:
        return True


def same_as_schema_5(p: Path) -> bool:
    """Whether ``p`` yields the same text under schema 6 as under schema 5: anything but an email
    whose body shows a picture (OCR'd now) or a PDF with files attached (one may be such an
    email). Whether a picture holds text isn't looked into: any picture counts. A file that
    can't be looked into counts as changed."""
    ext = p.suffix.lower()
    if ext == ".eml":
        try:
            return not _email_parts(email.message_from_bytes(p.read_bytes(), policy=policy.default))[1]
        except Exception:
            return False
    if ext == ".pdf":
        return not _attaches_files(p)
    return True


def same_as_schema_6(p: Path) -> bool:
    """Whether ``p`` yields the same text under schema 7 as under schema 6: anything but a PDF
    with a page whose text layer can't be turned into letters (``unreadable_layer_page``, OCR'd
    now) or with files attached (one may be such a PDF). A file that can't be looked into counts
    as changed."""
    if p.suffix.lower() != ".pdf":
        return True
    if _attaches_files(p):
        return False
    import pymupdf

    try:
        with pymupdf.open(p) as doc:
            return not any(unreadable_layer_page(page, page.get_text("text") or "") for page in doc)
    except Exception:
        return False


def same_as_schema(p: Path, schema: int) -> bool:
    """Whether ``p`` yields today's text under ``schema`` (1 to 6): no step since changed it. A
    cached extraction made under ``schema`` is taken over only then (pipeline._extract_cached).
    Steps 1 to 3 read PDF pages differently (``_pdf_pages_same``), step 4 Word files with
    pictures (``same_as_schema_4``), step 5 emails whose body shows a picture
    (``same_as_schema_5``) and step 6 PDFs with an unreadable text layer
    (``same_as_schema_6``); 4 to 6 also a PDF with files attached."""
    if schema < 4 and not _pdf_pages_same(p, schema):
        return False
    steps = {4: same_as_schema_4, 5: same_as_schema_5, 6: same_as_schema_6}   # step n: from schema n to n + 1
    return all(steps[n](p) for n in range(max(schema, 4), EXTRACT_SCHEMA))


def _pdf(src: Path | bytes, depth: int = 0, budget: list[int] | None = None) -> Extracted:
    """``budget`` holds how many more attached files may be read, shared by every level."""
    import pymupdf

    budget = [MAX_ATTACHMENTS] if budget is None else budget
    try:
        doc = pymupdf.open(src) if isinstance(src, Path) else pymupdf.open(stream=src, filetype="pdf")
    except Exception:
        raise SafeError("A PDF could not be opened.") from None
    # Expand ligatures ("ﬃ" -> "ffi") so names typeset with them still match.
    flags = pymupdf.TEXTFLAGS_TEXT & ~pymupdf.TEXT_PRESERVE_LIGATURES
    with doc:
        if doc.needs_pass:
            raise SafeError("A PDF is password-protected.")
        ex = Extracted(text="", kind="pdf", pages=doc.page_count)
        parts = []
        split = spelled = hidden = kept = unreadable = unread_kept = 0
        for i, page in enumerate(doc, 1):
            text = page.get_text("text", flags=flags) or ""
            chunk = [f"--- page {i} ---"]
            whole = None
            # A layer with no letters behind its glyphs: OCR'd whole at the scan DPI. OCR that
            # reads clearly less than the part of the layer that can be read doesn't replace it.
            if unreadable_layer_page(page, text):
                rgb = _pixmap_to_rgb(page.get_pixmap(dpi=_ocr_dpi(page.rect, PAGE_DPI), alpha=False))
                layout = ocr_layout(rgb)
                if _letters(layout.text) >= UNREADABLE_OCR_LETTERS * _letters(_known_text(page)):
                    whole = (rgb, layout)
                    unreadable += 1
                else:
                    unread_kept += 1
            # A searchable scan: OCR'd whole at the scan DPI, as the same scan without its layer
            # would be, and read as a scanned page unless OCR reads clearly less than the layer.
            if whole is None and hidden_layer_page(page, text):
                rgb = _pixmap_to_rgb(page.get_pixmap(dpi=_ocr_dpi(page.rect, PAGE_DPI), alpha=False))
                layout = ocr_layout(rgb)
                if _letters(layout.text) >= HIDDEN_OCR_LETTERS * _letters(text):
                    whole = (rgb, layout)
                    hidden += 1
                else:
                    kept += 1
            # A split layer over a full-page picture: the page is OCR'd whole, and read as a
            # scanned page when that reads it normally. Otherwise it is read as before. At the
            # picture's DPI, not a scan's: schema 1 OCR'd the picture (with the text drawn on
            # it) at REGION_DPI, so the page loses nothing that reading had.
            if whole is None and len(text.strip()) >= MIN_TEXT_CHARS and split_layer_page(page, text):
                rgb = _pixmap_to_rgb(page.get_pixmap(dpi=_ocr_dpi(page.rect, REGION_DPI), alpha=False))
                layout = ocr_layout(rgb)
                if _reads_better(text, layout.text):
                    whole = (rgb, layout)
                    split += 1
            if whole is None and len(text.strip()) >= MIN_TEXT_CHARS:
                ex.text_pages += 1
                # Decided on MuPDF's reading above, so the same pages are OCR'd as before.
                words = spelled_text(page, flags, text)
                spelled += words != text
                chunk.append(words.strip())
                # A picture's rectangle is in the page's unturned coordinates; the render's
                # clip, and so the region's, is where the page shows it (turned by its /Rotate).
                full = _unrotated_rect(page)
                page_area = abs(full.width * full.height) or 1.0
                for img in page.get_images(full=True):
                    try:
                        rects = page.get_image_rects(img[0])
                    except Exception:
                        continue
                    for rect in rects:
                        rect = rect & full
                        if rect.is_empty or abs(rect.width * rect.height) / page_area < REGION_MIN_SHARE:
                            continue
                        shown = rect * page.rotation_matrix
                        rgb = _pixmap_to_rgb(page.get_pixmap(dpi=_ocr_dpi(shown, REGION_DPI), clip=shown, alpha=False))
                        layout = ocr_layout(rgb)
                        found = layout.text
                        if depth == 0:
                            ex.regions.append(OcrRegion("pdf-image", layout, page=i - 1, clip=tuple(shown),
                                                        size=(rgb.shape[1], rgb.shape[0])))
                        if found.strip():
                            ex.ocr_regions += 1
                            chunk.append(f"{PICTURE_HEAD}\n{found}")
            else:
                ex.ocr_pages += 1
                if whole is None:
                    rgb = _pixmap_to_rgb(page.get_pixmap(dpi=_ocr_dpi(page.rect, PAGE_DPI), alpha=False))
                    layout = ocr_layout(rgb)
                else:
                    rgb, layout = whole
                found = layout.text
                if depth == 0:
                    ex.regions.append(OcrRegion("pdf-page", layout, page=i - 1, size=(rgb.shape[1], rgb.shape[0])))
                chunk.append("[OCR]\n" + found if found.strip() else "[OCR found no text on this page]")
            parts.append("\n".join(chunk))
        if unreadable:
            ex.notes.append(f"{unreadable} page(s) have a text layer that can't be read (the PDF's fonts don't say which "
                            "letters they show, as when a program saves a PDF again and drops that). They were read by "
                            "OCR, like scanned pages, and the redacted copy shows them as pictures.")
        if unread_kept:
            ex.notes.append(f"{unread_kept} page(s) have a text layer that is partly unreadable, and OCR of the page reads "
                            "much less than the rest of it. They were read from the layer: look at these pages "
                            "yourself, since a name in the unreadable part can't be found.")
        if hidden:
            ex.notes.append(f"{hidden} page(s) are scans with a hidden text layer (the scanner's own OCR, which the "
                            "page doesn't show). They were read once, by OCR, like scanned pages, without that layer, "
                            "and the redacted copy shows them as pictures.")
        if kept:
            ex.notes.append(f"{kept} page(s) have a hidden text layer that OCR of the page reads much less of (a faint "
                            "or blank picture, or text the page hides). They were read as before: the layer, and OCR "
                            "of the pictures on them.")
        if split:
            ex.notes.append(f"{split} page(s) have a text layer split into scraps (words broken by spaces the page "
                            "doesn't show) over a full-page picture. They were read by OCR, like scanned pages, and "
                            "the redacted copy shows them as pictures.")
        if spelled:
            ex.notes.append(f"{spelled} page(s) spell words out one letter at a time in the text layer (letters in a "
                            "form's boxes, or drawn with wide gaps). They were read back into words from where the "
                            "letters sit: check that names on them came out whole.")
        try:
            attached = _attached_files(doc)
        except Exception:
            log.exception("could not list a PDF's attached files")
            attached = []
            ex.attachments_failed += 1
            ex.notes.append("The PDF's attached files could not be listed (details in run.log).")
        for n, (names, xref) in enumerate(attached, 1):
            parts.append(_pdf_attachment(doc, n, names, xref, ex, depth, budget))
        ex.text = "\n\n".join(parts)
        return ex


def _attached_files(doc) -> list[tuple[list[str], int]]:
    """Each file attached to a PDF, once: (the names it's filed under, the xref of its data).

    Covers the EmbeddedFiles name tree (a portfolio's documents) and paperclip
    annotations on pages. MuPDF's own tree loader is used because PyMuPDF's
    embfile_* calls miss a tree split into /Kids, and rescan the tree on every call.
    """
    from pymupdf import mupdf

    if not doc.is_pdf:  # MuPDF opens an image or HTML file named .pdf as what it really is
        return []
    pdf = doc.this if isinstance(doc.this, mupdf.PdfDocument) else mupdf.PdfDocument(doc.this)
    name = mupdf.pdf_new_name
    tree = mupdf.pdf_load_name_tree(pdf, name("EmbeddedFiles"))
    specs = []
    for i in range(mupdf.pdf_dict_len(tree)):
        key = mupdf.pdf_dict_get_key(tree, i)
        specs.append((mupdf.pdf_to_name(key) or mupdf.pdf_to_text_string(key), mupdf.pdf_dict_get_val(tree, i)))
    for p in range(mupdf.pdf_count_pages(pdf)):
        annots = mupdf.pdf_dict_get(mupdf.pdf_lookup_page_obj(pdf, p), name("Annots"))
        for j in range(mupdf.pdf_array_len(annots)):
            annot = mupdf.pdf_array_get(annots, j)
            if mupdf.pdf_name_eq(mupdf.pdf_dict_get(annot, name("Subtype")), name("FileAttachment")):
                specs.append(("", mupdf.pdf_dict_get(annot, name("FS"))))
    files, seen = [], set()
    for key, fs in specs:
        ef = mupdf.pdf_dict_get(fs, name("EF"))
        stream = mupdf.pdf_dict_get(ef, name("F"))
        if not mupdf.pdf_is_stream(stream):
            stream = mupdf.pdf_dict_get(ef, name("UF"))
        xref = mupdf.pdf_to_num(stream) if mupdf.pdf_is_stream(stream) else 0
        if xref in seen:  # one file listed twice (or a tree that repeats itself) is read once
            continue
        if xref:
            seen.add(xref)
        files.append(([mupdf.pdf_dict_get_text_string(fs, name(k)) for k in ("UF", "F")] + [key], xref))
    return files


_MAGIC = [(b"\x89PNG", ".png"), (b"\xff\xd8\xff", ".jpg"), (b"GIF8", ".gif"), (b"II*\x00", ".tif"), (b"MM\x00*", ".tif")]


def _sniff(data: bytes) -> str:
    """A supported extension for an attached file whose names don't give one, or ""."""
    if b"%PDF-" in data[:1024]:  # readers allow junk before the header
        return ".pdf"
    return next((ext for magic, ext in _MAGIC if data.startswith(magic)), "")


def _pdf_attachment(doc, n: int, names: list[str], xref: int, ex: Extracted, depth: int, budget: list[int]) -> str:
    """Read one file attached to a PDF and fold its counts into ``ex``.

    The attached file's names never reach the output: they may contain a name, and
    only an extension is needed. A file that can't be read is counted as failed
    rather than failing the whole PDF. Notes (private: review sheet only) name the
    file and say why.
    """
    head = f"--- attached file {n} ---"
    label = f"Attached file {n}" + next((f" ({nm})" for nm in names if nm), "")

    def skip(why: str, failed: bool = True) -> str:
        if failed:
            ex.attachments_failed += 1
        else:
            ex.attachments_skipped += 1
        ex.notes.append(f"{label} not processed: {why}")
        return head + "\n[not processed]"

    if not xref:
        return skip("it's a link to a file outside the PDF.", failed=False)
    if depth >= MAX_ATTACHMENT_DEPTH:
        return skip("nested too deep.")
    if budget[0] <= 0:
        return skip(f"more than {MAX_ATTACHMENTS} attached files in one document.")
    budget[0] -= 1
    try:
        ext = next((s for s in (Path(nm).suffix.lower() for nm in names if nm) if s in SUPPORTED), "")
        if not ext:
            kind, size = doc.xref_get_key(xref, "Params/Size")
            if kind == "int" and int(size) > SNIFF_MAX_BYTES:
                return skip("unsupported type.", failed=False)
        data = doc.xref_stream(xref) or b""
        ext = ext or _sniff(data)
        if not ext:
            return skip("unsupported type.", failed=False)
        sub = _extract(data, ext, depth + 1, budget)
    except SafeError as e:
        return skip(str(e))
    except Exception:  # details (which may quote the file) go to the private run.log only
        log.exception("attached file %d could not be read", n)
        return skip("it could not be read (details in run.log).")
    ex.attachments += 1 + sub.attachments
    ex.attachments_skipped += sub.attachments_skipped
    ex.attachments_failed += sub.attachments_failed
    ex.images_unread += sub.images_unread
    ex.ocr_regions += sub.ocr_regions
    text = sub.text
    if sub.kind == "image":
        # OCR'd like an image on a page: it isn't an image file in the matter.
        ex.ocr_regions += 1
        text = "[OCR]\n" + text if text.strip() else "[OCR found no text]"
    elif sub.kind == "pdf":
        ex.pages += sub.pages
        ex.text_pages += sub.text_pages
        ex.ocr_pages += sub.ocr_pages
    ex.notes.extend(f"{label}: {note}" for note in sub.notes)
    return f"{head}\n{text}"


_BOMS = [
    (b"\xff\xfe\x00\x00", "utf-32-le"), (b"\x00\x00\xfe\xff", "utf-32-be"),
    (b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be"),
]


def _decode(data: bytes) -> str:
    """Decode a text file. Handles BOMs and BOM-less UTF-16 (PowerShell 5's ``>``)."""
    for bom, enc in _BOMS:
        if data.startswith(bom):
            return data.decode(enc, errors="replace")
    sample = data[:4096]
    if sample and sample.count(0) > len(sample) // 4:
        # Mostly-NUL text is UTF-16 without a BOM: NULs sit in the odd or even bytes.
        enc = "utf-16-le" if sample[1::2].count(0) > sample[0::2].count(0) else "utf-16-be"
        text = data.decode(enc, errors="replace")
        if "\x00" not in text:
            return text
        raise SafeError("A text file's encoding wasn't recognized.")
    for enc in ("utf-8", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


_BLOCK_TAGS = {"br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table",
               "ul", "ol", "blockquote", "pre", "section", "article", "header", "footer", "hr"}


class _HTMLText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self._skip += 1
        elif tag in _BLOCK_TAGS:
            self.out.append("\n")
        elif tag in ("td", "th"):
            self.out.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head") and self._skip:
            self._skip -= 1
        elif tag in _BLOCK_TAGS:
            self.out.append("\n")
        elif tag in ("td", "th"):
            # Adjacent cells must not fuse ("Account" + "jexample"). Inline tags get
            # no space, as in a browser, so a name split across two <span>s stays whole.
            self.out.append(" ")

    def handle_data(self, data):
        if not self._skip:
            self.out.append(data)


def html_to_text(html: str) -> str:
    p = _HTMLText()
    p.feed(html)
    lines = (re.sub(r"[ \t\xa0]+", " ", line).strip() for line in "".join(p.out).split("\n"))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# The line _eml writes for each attachment. The pipeline analyzes the name in it the
# way it analyzes a file name, so "RobertFakename2024.docx" doesn't pass as one token.
ATTACHMENT_NAME_LINE = re.compile(r"^\[attachment not processed: (.+)\]$", re.M)
# A picture an HTML body carries in itself rather than in a part of its own: its parameters
# ("png;base64") and its data, in double quotes, single quotes or none.
_DATA_URL_IMG = re.compile(r"""<img\b[^>]*?\bsrc\s*=\s*(?:"\s*data:image/([^,"]*),([^"]*)"|"""
                           r"""'\s*data:image/([^,']*),([^']*)'|data:image/([^,\s>]*),([^\s>]*))""", re.I)


def _data_url_pictures(html: str) -> list[bytes]:
    """The pictures an HTML part holds as data: URLs, in order. One that can't be decoded comes
    out as no bytes, so it counts as a picture that couldn't be read."""
    import base64
    import binascii
    from urllib.parse import unquote_to_bytes

    out = []
    for m in _DATA_URL_IMG.finditer(html):
        params, data = next((m.group(i), m.group(i + 1)) for i in (1, 3, 5) if m.group(i) is not None)
        try:
            if "base64" in params.lower():
                data = re.sub(r"\s+", "", data)
                out.append(base64.b64decode(data + "=" * (-len(data) % 4)))
            else:
                out.append(unquote_to_bytes(data))
        except (binascii.Error, ValueError):
            out.append(b"")
    return out


def _email_parts(msg) -> tuple[list, list[bytes]]:
    """(attachments, pictures) of an email: the parts ``_eml`` names but doesn't open, and the
    pictures its body shows, in order: picture parts outside the attachments (what the body
    shows inline, as Outlook writes a pasted screenshot) and pictures an HTML part holds as
    data: URLs. An email attached to it counts as one attachment, pictures and all."""
    attached = list(msg.iter_attachments())
    if msg.get_content_type() == "multipart/related":
        # With no file attached Outlook puts the body's pictures beside it at the top:
        # iter_attachments takes them for attachments.
        attached = [p for p in attached
                    if p.get_content_maintype() != "image" or p.get_content_disposition() == "attachment"]
    skip = {id(p) for p in attached}
    pictures: list[bytes] = []

    def walk(part) -> None:
        if id(part) in skip or part.get_content_type() == "message/rfc822":
            return
        if part.is_multipart():
            for sub in part.iter_parts():
                walk(sub)
        elif part.get_content_maintype() == "image":
            pictures.append(part.get_payload(decode=True) or b"")
        elif part.get_content_type() == "text/html":
            try:
                html = part.get_content()
            except Exception:
                html = _decode(part.get_payload(decode=True) or b"")
            pictures.extend(_data_url_pictures(html))

    walk(msg)
    return attached, pictures


def _eml(src: Path | bytes) -> Extracted:
    msg = email.message_from_bytes(_read(src), policy=policy.default)
    lines = []
    for h in ("From", "To", "Cc", "Bcc", "Reply-To", "Date", "Subject"):
        if msg[h]:
            lines.append(f"{h}: {msg[h]}")
    body = msg.get_body(preferencelist=("plain", "html"))
    text = ""
    if body is not None:
        try:
            content = body.get_content()
        except Exception:
            content = _decode(body.get_payload(decode=True) or b"")
        text = html_to_text(content) if body.get_content_type() == "text/html" else content
    ex = Extracted(text="", kind="email")
    attached, shown = _email_parts(msg)
    # The body's pictures go after its text, each distinct one once. There is no copy of an
    # email to box them in, so where OCR read them isn't kept.
    pictures = _Pictures(ex, keep_regions=False)
    placed: set[bytes] = set()
    for blob in shown:
        key, found = pictures.text(blob)
        if found and key not in placed:
            placed.add(key)
            text = text.rstrip() + "\n\n" + _marked(found)
    for part in attached:
        ex.attachments_skipped += 1
        # Underscores become spaces, as in file names, and the name stays on one line.
        lines_name = " ".join(re.sub(r"_+", " ", part.get_filename() or "").split()) or "(unnamed)"
        text += f"\n[attachment not processed: {lines_name}]"
    ex.text = "\n".join(lines) + "\n\n" + text.strip()
    if ex.attachments_skipped:
        ex.notes.append(f"{ex.attachments_skipped} attachment(s) not processed. Save them into the matter folder to include them.")
    if ex.images_unread:
        ex.notes.append(
            f"{ex.images_unread} picture(s) in the email's body could not be read (a format OCR can't open, such as "
            "SVG, a damaged picture, or one too large). Any text in them is not in the output: check this file by hand.")
    if pictures.over_limit:
        ex.notes.append(f"{pictures.over_limit} picture(s) past the first {MAX_DOCX_PICTURES} were not read.")
    return ex


_DML_BLIP = "{http://schemas.openxmlformats.org/drawingml/2006/main}blip"
_VML_IMAGEDATA = "{urn:schemas-microsoft-com:vml}imagedata"
_REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def _marked(text: str) -> str:
    """A picture's text (in a Word file or an email), between its PICTURE_HEAD and PICTURE_END lines."""
    return f"{PICTURE_HEAD}\n{text}\n{PICTURE_END}"


class _Pictures:
    """OCR for the pictures inside a file: a Word file's, or those an email's body shows. Each
    distinct picture is read once; one smaller than a line of text isn't read. One that can't
    be opened is counted in ``ex.images_unread``."""

    def __init__(self, ex: Extracted, keep_regions: bool = True):
        self.ex = ex
        self.regions = ex.regions if keep_regions else None   # where OCR read each, for a redacted copy
        self.cache: dict[bytes, str] = {}          # picture bytes (hashed) -> its text
        self.over_limit = 0
        self.read_count = 0

    def text(self, blob: bytes) -> tuple[bytes, str]:
        """(key, text): the picture's hash and what OCR read in it."""
        key = hashlib.sha256(blob).digest()
        if key not in self.cache:
            self.cache[key] = self._ocr(blob, key)
        return key, self.cache[key]

    def _ocr(self, blob: bytes, key: bytes = b"") -> str:
        from PIL import Image

        try:
            with Image.open(io.BytesIO(blob)) as img:
                dpi = img.info.get("dpi")
                if img.format == "WMF" and isinstance(dpi, (int, float)) and dpi < VECTOR_PICTURE_DPI:
                    img.load(dpi=VECTOR_PICTURE_DPI)
                width, height = img.size
                if min(width, height) < DOCX_PICTURE_MIN_SIDE or width * height < DOCX_PICTURE_MIN_AREA:
                    return ""
                if self.read_count >= MAX_DOCX_PICTURES:
                    self.over_limit += 1
                    return ""
                self.read_count += 1
                text, _frames = _ocr_frames(img, self.regions, "picture", key)
        except (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError):
            # An old vector picture with no renderer here (EMF and WMF outside Windows), a damaged
            # picture, or one too large to open. OCR engine errors are not caught: the file fails.
            log.exception("a picture could not be opened (in a file read as %s)", self.ex.kind)
            self.ex.images_unread += 1
            return ""
        text = text.strip()
        if text:
            self.ex.ocr_regions += 1
        return text


class _DocxPictures(_Pictures):
    """OCR for the pictures placed in a Word file, where they sit."""

    def __init__(self, ex: Extracted):
        super().__init__(ex)
        self.placed: set[tuple[int, str]] = set()  # (part, relationship id) already put in the text
        self.linked = 0                            # linked to a file elsewhere, not stored in this one

    def under(self, element, part) -> list[str]:
        """Marked text of the pictures under an XML element, in document order."""
        out = []
        from redact_local.docxml import TXBX, iter_skip

        here: set[bytes] = set()   # a drawing and its fallback copy are one picture
        # Pictures inside a text box belong to the text box's own paragraphs.
        for el in iter_skip(element, {_DML_BLIP, _VML_IMAGEDATA}, {TXBX}):
            rid = el.get(_REL_NS + "embed") or el.get(_REL_NS + "id")
            if not rid:
                if el.get(_REL_NS + "link"):
                    self.linked += 1
                continue
            key, text = self.read(part, rid)
            if text and key not in here:
                here.add(key)
                out.append(_marked(text))
        return out

    def read(self, part, rid: str) -> tuple[bytes, str]:
        rel = part.rels.get(rid)
        if rel is None:
            return b"", ""
        first = (id(part), rid) not in self.placed
        self.placed.add((id(part), rid))
        if rel.is_external:
            self.linked += first
            return b"", ""
        return self.text(rel.target_part.blob)


def _docx(src: Path | bytes) -> Extracted:
    try:
        import docx
        from docx.opc.constants import RELATIONSHIP_TYPE as RT
    except ImportError:
        raise SafeError("python-docx is not installed; DOCX files are skipped.") from None
    from redact_local import docxml as dx

    try:
        d = docx.Document(io.BytesIO(_read(src)))
    except Exception:
        raise SafeError("A DOCX file could not be opened.") from None
    ex = Extracted(text="", kind="docx")
    pictures = _DocxPictures(ex)
    out: list[str] = []
    seen_boxes: set[int] = set()

    def stories(reltype: str) -> list:
        found = {}
        for rel in d.part.rels.values():
            if rel.reltype == reltype and not rel.is_external:
                found.setdefault(str(rel.target_part.partname), rel.target_part)
        return [found[k] for k in sorted(found)]

    headers, footers = stories(RT.HEADER), stories(RT.FOOTER)
    notes = [(label, part) for label, reltype in (("footnotes", RT.FOOTNOTES), ("endnotes", RT.ENDNOTES),
                                                  ("comments", RT.COMMENTS)) for part in stories(reltype)]
    every = [d.part, *headers, *footers, *(part for _l, part in notes)]
    roots = {id(part): docx_root(part) for part in every}
    for root in roots.values():
        dx.accept_revisions(root)

    def paragraph(p, part, keep_blank: bool) -> None:
        text = dx.paragraph_text(p)
        if keep_blank or text.strip():
            out.append(text)
        out.extend(pictures.under(p, part))
        boxes(p, part)

    def boxes(el, part) -> None:
        for box in dx.text_boxes(el):
            if id(box) not in seen_boxes:
                seen_boxes.add(id(box))
                out.append("[text box]")
                blocks(box, part, keep_blank=False)

    def table(tbl, part) -> None:
        for tr in dx.iter_skip(tbl, dx.TR, {dx.TXBX, dx.TBL}):
            cells = []
            for tc in dx.iter_skip(tr, dx.TC, {dx.TXBX, dx.TBL}):
                cells.append("\n".join(dx.paragraph_text(p) for p in dx.iter_skip(tc, dx.P, {dx.TXBX, dx.TBL})))
            out.append(" | ".join(cells))
            out.extend(pictures.under(tr, part))
            boxes(tr, part)
            for inner in dx.iter_skip(tr, dx.TBL, {dx.TXBX}):
                table(inner, part)

    def blocks(container, part, keep_blank: bool) -> None:
        for child in container:
            tag = child.tag
            if tag == dx.P:
                paragraph(child, part, keep_blank)
            elif tag == dx.TBL:
                table(child, part)
            elif tag in (dx.SDT, dx.SDT_CONTENT, dx.CUSTOM_XML):
                blocks(child, part, keep_blank)

    for part in headers:
        blocks(roots[id(part)], part, keep_blank=False)
    body = roots[id(d.part)].find(dx.w("body"))
    if body is not None:
        blocks(body, d.part, keep_blank=True)
    for part in footers:
        blocks(roots[id(part)], part, keep_blank=False)
    for label, part in notes:
        start = len(out)
        for note in roots[id(part)]:
            if note.get(dx.w("type")) in ("separator", "continuationSeparator", "continuationNotice"):
                continue
            blocks(note, part, keep_blank=False)
        if len(out) > start:
            out.insert(start, f"[{label}]")
    # Pictures the passes above don't reach go at the end.
    for part in every:
        for rid, rel in part.rels.items():
            if rel.reltype == RT.IMAGE and (id(part), rid) not in pictures.placed:
                _key, text = pictures.read(part, rid)
                if text:
                    out.append(_marked(text))
    ex.text = "\n".join(out)
    if ex.images_unread:
        ex.notes.append(
            f"{ex.images_unread} picture(s) in this file could not be read (an old vector format such as EMF or "
            "WMF, a damaged picture, or one too large). Any text in them is not in the output: check this file by hand.")
    if pictures.linked:
        ex.notes.append(f"{pictures.linked} picture(s) are linked, not stored in the file, and were not read.")
    if pictures.over_limit:
        ex.notes.append(f"{pictures.over_limit} picture(s) past the first {MAX_DOCX_PICTURES} were not read.")
    return ex


def docx_root(part):
    """The XML of a part of a Word file. python-docx parses the parts it knows; others
    (footnotes, endnotes) are parsed here once and kept on the part, so changes to the
    tree can be saved back with ``store_root``."""
    el = getattr(part, "_element", None)
    if el is not None:
        return el
    cached = getattr(part, "_redact_local_root", None)
    if cached is None:
        from lxml import etree

        cached = etree.fromstring(part.blob, etree.XMLParser(resolve_entities=False, huge_tree=True))
        part._redact_local_root = cached
    return cached


def store_root(part) -> None:
    """Write a tree from ``docx_root`` back into a part python-docx keeps as bytes."""
    root = getattr(part, "_redact_local_root", None)
    if root is not None and getattr(part, "_element", None) is None:
        from lxml import etree

        part._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _extract(src: Path | bytes, ext: str, depth: int = 0, budget: list[int] | None = None) -> Extracted:
    """``src`` is a file on disk or the bytes of a file attached to a PDF; ``ext`` picks the reader."""
    if ext == ".pdf":
        return _pdf(src, depth, budget)
    if ext in IMAGE_EXT:
        return _image(src)
    if ext in TEXT_EXT:
        return Extracted(text=_decode(_read(src)), kind="text")
    if ext == ".eml":
        return _eml(src)
    if ext == ".docx":
        return _docx(src)
    raise SafeError("Unsupported file type.")


def extract(path: Path) -> Extracted:
    before = dict(_STATS)
    ex = _extract(path, path.suffix.lower())
    ex.text = normalize_text(ex.text)
    ex.cyrillic_lines = _STATS["cyrillic"] - before["cyrillic"]
    ex.cyrillic_unread = _STATS["unread"] - before["unread"]
    if ex.cyrillic_lines:
        ex.notes.append(f"{ex.cyrillic_lines} OCR line(s) re-read with the Cyrillic model.")
    if ex.cyrillic_unread:
        ex.notes.append(
            f"{ex.cyrillic_unread} OCR line(s) look like Cyrillic misread as Latin letters or left out. The "
            "Cyrillic OCR model isn't installed, so names in them may not be caught: check this file by hand, "
            "or run scripts/fetch_ocr_models.py and rerun.")
    return ex
