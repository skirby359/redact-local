"""Redacted copies of documents in their own format: Word, PDF and images.

A run writes ``<matter>\\redacted\\<name>.<ext>`` beside ``<name>.<ext>.txt`` for each Word
file, PDF and image it read. The copy is made from the same decisions as the text: every
value the run redacted in that file is replaced (text) or blacked out (pictures, scanned
pages) wherever it appears in the copy.

How values are found: detection ran on normalized extracted text, whose offsets don't map
onto Word runs or PDF characters. So each value is searched for again in the document's
own text, through the same normalization with an offset map (textnorm.normalize_with_map),
and the hits are mapped back. Every occurrence is redacted, which can redact a little more
than the text output did (a word that is a name in one place and a word in another).

- Word: values in every story part (body, headers, footers, footnotes, endnotes, comments,
  text boxes, content controls) are replaced by their placeholder in the first run they
  touch, keeping its formatting; a value split across runs is handled. Tracked changes are
  accepted. Pictures get black boxes where OCR read a redacted value.
- PDF: pages with a text layer get true redaction (PyMuPDF redaction annotations, applied:
  the text under the box is removed and picture pixels are blacked out), each box labelled
  with its placeholder. Scanned pages get black boxes from the OCR (and from their own text
  layer, if they have one: a searchable scan's) and are flattened to an image, so no hidden
  text survives. Then the document is scrubbed: metadata, XMP,
  attachments, JavaScript, links, form fields, thumbnails and bookmarks are removed.
- Images: black boxes from the OCR, saved without metadata.

Metadata is cleared in every copy (see the scrub functions) and counted.

Copies are written to ``<matter>\\_redact\\copies\\`` (private), never to the output folder
Claude reads: their pictures show what OCR didn't read. They leave the matter only through
``publish``.

A scanned page or image is trusted only as far as OCR read it. Its copy is withheld when an
OCR line was read with low confidence (a misread name can't be matched, so it isn't boxed),
or when the page has ink OCR didn't read as text (handwriting, a signature, a photo). See
``Trust``.

Each copy is read back (text layer and OCR, as a run reads an original) and searched for
the values it should no longer hold. If any can still be read, the copy is withheld:
deleted, and counted.

What a copy can still show that the text output never had: anything in a picture that OCR
did not read as text (handwriting, a signature, a photo, a logo), and pictures too small to
OCR. The run counts the pictures left in copies.
"""

from __future__ import annotations

from redact_local import netguard

netguard.install()

import hashlib  # noqa: E402
import io  # noqa: E402
import logging  # noqa: E402
import re  # noqa: E402
from dataclasses import dataclass  # noqa: E402
from pathlib import Path  # noqa: E402
from urllib.parse import unquote  # noqa: E402

from redact_local.errors import SafeError  # noqa: E402
from redact_local.textnorm import normalize_with_map  # noqa: E402

log = logging.getLogger("redact_local.copies")

IMAGE_COPY_EXT = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".gif", ".webp"}
FORMATS = {".docx": "docx", ".pdf": "pdf", **{e: "image" for e in IMAGE_COPY_EXT}}
_DIGIT_CATEGORIES = {"PHONE", "SSN", "CARD"}
_PLACEHOLDER = re.compile(r"\[[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*\]")

# A run keeps the copy the last run made of a file when it would make it from the same things
# (``pipeline._copy_basis``: the file, the decisions, the settings and this number), instead
# of making it and reading it back again.
#
# BUMP IT ON PURPOSE, in the same commit, whenever a change here (or in docxml.py or
# textnorm.py) makes ``make_copy`` produce another copy, or another verdict (written,
# withheld, not made), from the same file and the same decisions: what is replaced or boxed,
# what is scrubbed, when a page is trusted. Every matter then makes its copies again, once.
# Left alone after such a change, a matter keeps the copies the older code made until their
# files or decisions change (or ``run --no-cache``). Nothing checks that this number was
# raised. ``check`` still searches every copy's text, kept or not.
#
# 1: the copies 0.4.0 makes.
# 2: a page flattened as a scanned page also gets boxes where its own text layer holds a
#    value (a searchable scan's hidden layer, a split layer), not only where OCR read one.
#    And a page turned by its /Rotate with a value in a picture gets its copy (boxes turned
#    back to where the page stores the picture), where it got none.
COPY_SCHEMA = 2


class NotMade(Exception):
    """The copy can't be made safely for this file. The message is fixed wording (no document text)."""


class Withheld(Exception):
    """A scanned page or image OCR can't vouch for. ``kind``: low-confidence | unread-ink."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


@dataclass
class Trust:
    """How far a scanned page or an image must have been read for its copy to be kept."""
    min_ocr_confidence: float = 0.80   # every OCR line at least this confident
    max_unread_ink: float = 0.0002     # share of the page's area in ink OCR didn't read

    @classmethod
    def from_profile(cls, profile) -> Trust:
        return cls(getattr(profile, "copy_min_ocr_confidence", 0.80), getattr(profile, "copy_max_unread_ink", 0.0002))


INK_WORK_SIDE = 1600     # the ink test runs on the page scaled to this longest side
INK_LEVEL = 140          # grey levels below this are ink
INK_MIN_AREA = 30        # pixels (at INK_WORK_SIDE): smaller marks are specks
INK_MIN_SIDE = 8


def unread_ink(img, layout, scale: float = 1.0) -> float:
    """Share of the picture's area that is ink OCR didn't read: dark marks outside every OCR
    box (padded), after ruled lines (form boxes, underlines) and specks are taken out."""
    import cv2
    import numpy as np

    if "A" in img.getbands():       # transparent areas are background, as OCR saw them
        from PIL import Image

        rgba = img.convert("RGBA")
        img = Image.alpha_composite(Image.new("RGBA", rgba.size, (255, 255, 255, 255)), rgba)
    gray = np.array(img.convert("L"))
    h, w = gray.shape
    f = min(1.0, INK_WORK_SIDE / max(h, w))
    if f < 1.0:
        gray = cv2.resize(gray, (max(1, round(w * f)), max(1, round(h * f))), interpolation=cv2.INTER_AREA)
    H, W = gray.shape
    ink = np.where(gray < INK_LEVEL, 255, 0).astype(np.uint8)
    lines = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(10, W // 30), 1)))
    lines |= cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(10, H // 30))))
    ink[lines > 0] = 0
    k = scale * f
    for x0, y0, x1, y1, _text in (layout.items if layout is not None else []):
        bh = (y1 - y0) * k
        ink[max(0, int(y0 * k - 0.3 * bh)):min(H, int(y1 * k + 0.3 * bh) + 1),
            max(0, int(x0 * k - 0.6 * bh)):min(W, int(x1 * k + 0.6 * bh) + 1)] = 0
    n, _labels, stats, _c = cv2.connectedComponentsWithStats(ink, connectivity=8)
    area = sum(int(stats[i, cv2.CC_STAT_AREA]) for i in range(1, n)
               if stats[i, cv2.CC_STAT_AREA] >= INK_MIN_AREA
               and max(stats[i, cv2.CC_STAT_WIDTH], stats[i, cv2.CC_STAT_HEIGHT]) >= INK_MIN_SIDE)
    return area / float(H * W)


def _vouch(img, layout, trust: Trust, scale: float = 1.0) -> None:
    """Raise Withheld unless OCR read this scanned page or image well enough to trust its boxes."""
    # Unread ink first: a signature or scribble also drags down OCR's confidence nearby, and
    # the ink is the reason worth reporting.
    if unread_ink(img, layout, scale) > trust.max_unread_ink:
        raise Withheld("unread-ink", "A scanned page or image has ink OCR didn't read as text (handwriting, a "
                                     "signature, a photo, a stamp), which can't be checked.")
    scores = layout.scores if layout is not None else []
    if scores and min(scores) < trust.min_ocr_confidence:
        raise Withheld("low-confidence", "OCR read part of a scanned page or image with low confidence, so a "
                                         "misread value might not be blacked out.")


@dataclass
class CopyResult:
    path: Path | None = None
    status: str = "written"        # written | withheld | not made | failed
    reason: str = ""               # private: review.html only
    replaced: int = 0              # values replaced in text
    boxes: int = 0                 # black boxes drawn on pictures and scanned pages
    pictures: int = 0              # pictures shown in the copy (scanned pages included)
    pictures_boxed: int = 0
    metadata: int = 0              # metadata fields cleared
    residue: int = 0               # redacted values the read-back could still find
    withheld_kind: str = ""        # low-confidence | unread-ink | readable


# ── Finding the redacted values again ──────────────────────────────────────

class Matcher:
    """Finds the values a run redacted in one file, in any text."""

    def __init__(self, values, ordinary: set[str] = frozenset()):
        """``values``: (value, placeholder, category). ``ordinary``: lowercase English and
        common words; a one-word value that is one only matches when capitalized."""
        self.rules: list[tuple[re.Pattern, str, str, bool]] = []   # regex, placeholder, prefilter, capitals only
        seen = set()
        for value, ph, cat in sorted(values, key=lambda v: -len(v[0])):
            key = (value.casefold(), ph)
            if key in seen or not value.strip():
                continue
            seen.add(key)
            rule = self._rule(value.strip(), cat, ordinary)
            if rule is not None:
                rx, pre, caps = rule
                self.rules.append((rx, ph, pre, caps))

    @staticmethod
    def _rule(value: str, category: str, ordinary: set[str]):
        if category in _DIGIT_CATEGORIES:
            digits = re.sub(r"\D", "", value)
            if len(digits) >= 4:
                return re.compile(r"(?<!\d)" + r"[\s().-]{0,3}".join(digits) + r"(?!\d)"), digits[-4:], False
        tokens = re.findall(r"[^\W_]+", value)
        if not tokens or sum(len(t) for t in tokens) < 2:
            return None
        body = r"[\W_]{0,3}".join(re.escape(t) for t in tokens)
        caps = len(tokens) == 1 and tokens[0].lower() in ordinary
        return re.compile(rf"(?<![^\W_]){body}(?![^\W_])", re.I), max(tokens, key=len).casefold(), caps

    def __bool__(self) -> bool:
        return bool(self.rules)

    def find(self, text: str) -> list[tuple[int, int, str]]:
        """(start, end, placeholder) of every value in ``text``, longest first where two overlap."""
        if not text or not self.rules:
            return []
        low = text.casefold()
        digits = re.sub(r"\D", "", text)
        found = []
        for rx, ph, pre, caps in self.rules:
            if pre not in (digits if pre.isdigit() else low):
                continue
            for m in rx.finditer(text):
                if caps and not m.group(0)[:1].isupper():
                    continue
                found.append((m.start(), m.end(), ph))
        found.sort(key=lambda t: (t[0], -(t[1] - t[0])))
        out: list[tuple[int, int, str]] = []
        for a, b, ph in found:
            if out and a < out[-1][1]:
                continue
            out.append((a, b, ph))
        return out

    def find_raw(self, raw: str) -> list[tuple[int, int, str]]:
        """``find`` on a document's own text: normalized for matching, positions mapped back."""
        if not raw or not self.rules:
            return []
        norm, starts, ends = normalize_with_map(raw)
        return [(starts[a], ends[b - 1], ph) for a, b, ph in self.find(norm) if b > a]

    def residue(self, text: str) -> int:
        """How many values can still be found in extracted text (placeholders blanked)."""
        return len(self.find(_PLACEHOLDER.sub(lambda m: " " * len(m.group(0)), text)))


def matcher_for(analysis, ordinary: set[str] = frozenset()) -> Matcher:
    return Matcher([(analysis.text[s.start:s.end], s.placeholder, s.category) for s in analysis.spans
                    if s.placeholder], ordinary)


# ── Drawing on pictures ────────────────────────────────────────────────────

def layout_hits(layout, matcher: Matcher) -> list[tuple[list[tuple[float, float, float, float]], str]]:
    """For each value OCR read in a region: its pixel boxes (in the OCR'd array) and placeholder."""
    out = []
    for a, b, ph in matcher.find_raw(layout.text):
        boxes = layout.boxes(a, b)
        if boxes:
            out.append((boxes, ph))
    return out


def draw_boxes(img, hits, scale: float = 1.0) -> int:
    """Black boxes on a PIL image, the first box of each value labelled with its placeholder
    in white. ``scale``: image pixels per OCR'd pixel. Returns the number of boxes."""
    from PIL import ImageDraw, ImageFont

    draw = ImageDraw.Draw(img)     # img is RGB, RGBA or L (callers convert)
    black = 0 if img.mode == "L" else (0, 0, 0, 255)[:len(img.getbands())]
    white = 255 if img.mode == "L" else (255, 255, 255, 255)[:len(img.getbands())]
    n = 0
    for boxes, ph in hits:
        for k, (x0, y0, x1, y1) in enumerate(boxes):
            box = [max(0, x0 * scale), max(0, y0 * scale), min(img.width, x1 * scale), min(img.height, y1 * scale)]
            if box[2] <= box[0] or box[3] <= box[1]:
                continue
            draw.rectangle(box, fill=black)
            n += 1
            if k:
                continue
            label = f"[{ph}]"
            size = int((box[3] - box[1]) * 0.6)
            while size >= 8:
                font = ImageFont.load_default(size=size)
                if draw.textlength(label, font=font) <= box[2] - box[0] - 2:
                    draw.text((box[0] + 1, box[1] + (box[3] - box[1] - size) / 2), label, fill=white, font=font)
                    break
                size -= 2
    return n


_KEEP_INFO = {"dpi", "gamma", "transparency", "duration", "loop", "background", "icc_profile", "interlace",
              "aspect", "jfif", "jfif_version", "jfif_unit", "jfif_density", "progressive", "progression",
              "compression", "version", "extension", "disposal", "frame", "chromaticity", "srgb", "adobe",
              "adobe_transform", "palette", "optimize", "subsampling", "quality", "bbox", "lossless"}
_SAVE_FORMATS = {"PNG", "JPEG", "GIF", "BMP", "TIFF", "WEBP"}


def image_metadata(img) -> list[str]:
    """Names of the metadata an image carries (EXIF, XMP, text chunks, comments)."""
    keys = [k for k in img.info if str(k).lower() not in _KEEP_INFO]
    try:
        if img.getexif() and "exif" not in keys:
            keys.append("exif")
    except Exception:
        pass
    return keys


def _save_image(frames, fmt: str) -> bytes:
    """Frames saved without metadata, in ``fmt``."""
    buf = io.BytesIO()
    opts: dict = {}
    if fmt == "JPEG":
        opts["quality"] = 95
        frames = [f.convert("RGB") if f.mode not in ("RGB", "L", "CMYK") else f for f in frames]
    if len(frames) > 1:
        frames[0].save(buf, format=fmt, save_all=True, append_images=frames[1:], **opts)
    else:
        frames[0].save(buf, format=fmt, **opts)
    return buf.getvalue()


def _redact_picture(blob: bytes, regions, matcher: Matcher, result: CopyResult) -> tuple[bytes, str] | None:
    """A picture with redacted values boxed and metadata dropped: (bytes, format), or None
    if nothing needs changing."""
    from PIL import Image, ImageSequence

    from redact_local.extract import MAX_FRAMES, VECTOR_PICTURE_DPI

    with Image.open(io.BytesIO(blob)) as img:
        fmt = img.format or "PNG"
        dpi = img.info.get("dpi")
        if fmt == "WMF" and isinstance(dpi, (int, float)) and dpi < VECTOR_PICTURE_DPI:
            img.load(dpi=VECTOR_PICTURE_DPI)
        meta = image_metadata(img)
        by_frame = {r.page: r for r in regions}
        frames, boxed = [], 0
        for idx, frame in enumerate(ImageSequence.Iterator(img)):
            if idx >= MAX_FRAMES:
                break
            f = frame.copy()
            reg = by_frame.get(idx)
            hits = layout_hits(reg.layout, matcher) if reg is not None else []
            if hits:
                if f.mode not in ("RGB", "RGBA", "L"):
                    f = f.convert("RGBA" if "A" in f.getbands() or "transparency" in f.info else "RGB")
                n = draw_boxes(f, hits, reg.scale)
                result.boxes += n
                boxed += n
            frames.append(f)
        many = getattr(img, "n_frames", 1) > len(frames)
    if not boxed and not meta and not many:
        return None
    result.metadata += len(meta)
    if boxed:
        result.pictures_boxed += 1
    out_fmt = fmt if fmt in _SAVE_FORMATS else "PNG"
    return _save_image(frames, out_fmt), out_fmt


# ── Word ───────────────────────────────────────────────────────────────────

def _rel_kind(reltype: str) -> str:
    return reltype.rsplit("/", 1)[-1]


def _docx_copy(src: Path, dst: Path, matcher: Matcher, regions, result: CopyResult, trust: Trust) -> None:
    import docx
    from docx.opc.packuri import PackURI

    from redact_local import docxml as dx
    from redact_local.extract import docx_root, store_root

    try:
        d = docx.Document(str(src))
    except Exception:
        raise NotMade("The Word file could not be opened.") from None
    pkg = d.part.package
    parts = list(pkg.iter_parts())
    for part in parts:
        for rel in part.rels.values():
            if _rel_kind(rel.reltype) in ("oleObject", "package", "chart", "diagramData", "control", "aFChunk"):
                raise NotMade("It contains an embedded object (an OLE object, chart, diagram, control or "
                              "embedded file), which can't be redacted.")
    stories = [p for p in parts if dx.is_story(p.content_type)]
    authors: dict[str, int] = {}
    for part in stories:
        root = docx_root(part)
        dx.accept_revisions(root)
        for el in list(root.iter(dx.w("dataBinding"))):   # else Word refills the control from customXml
            el.getparent().remove(el)
        for p in list(root.iter(dx.P)):
            result.replaced += _redact_paragraph(p, matcher)
        for el in root.iter(dx.w("instrText")):
            el.text, n = _replace(el.text or "", matcher)
            result.replaced += n
        for el in root.iter(dx.w("fldSimple")):
            instr, n = _replace(el.get(dx.w("instr")) or "", matcher)
            if n:
                el.set(dx.w("instr"), instr)
                result.replaced += n
        result.metadata += _scrub_authors(root, authors) + _scrub_alt_text(root)
        store_root(part)
        for rel in part.rels.values():
            if rel.is_external and _rel_kind(rel.reltype) == "hyperlink":
                if matcher.find_raw(unquote(rel.target_ref)):
                    rel._target = "#"
                    result.replaced += 1
    # Pictures: boxed where OCR read a redacted value; metadata dropped from all.
    by_key: dict[bytes, list] = {}
    for r in regions:
        if r.kind == "picture":
            by_key.setdefault(r.key, []).append(r)
    taken = {str(p.partname).lower() for p in parts}
    for part in parts:
        if not part.content_type.startswith("image/"):
            continue
        result.pictures += 1
        blob = part.blob
        try:
            new = _redact_picture(blob, by_key.get(hashlib.sha256(blob).digest(), []), matcher, result)
        except Exception:
            log.exception("a picture in a Word copy could not be processed")
            raise NotMade("A picture in it could not be processed (details in run.log).") from None
        if new is None:
            continue
        data, fmt = new
        part._blob = data
        want = {"PNG": "png", "JPEG": "jpeg", "GIF": "gif", "BMP": "bmp", "TIFF": "tiff", "WEBP": "webp"}[fmt]
        if not part.content_type.endswith("/" + want):
            stem = str(part.partname).rsplit(".", 1)[0]
            name, n = f"{stem}.{want}", 2
            while name.lower() in taken:
                name, n = f"{stem}-{n}.{want}", n + 1
            taken.add(name.lower())
            part.partname = PackURI(name)
            part._content_type = f"image/{want}"
    result.metadata += _scrub_docx_properties(d, pkg, parts)
    d.save(str(dst))


def _replace(text: str, matcher: Matcher) -> tuple[str, int]:
    hits = matcher.find_raw(text)
    for a, b, ph in reversed(hits):
        text = text[:a] + f"[{ph}]" + text[b:]
    return text, len(hits)


_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def _redact_paragraph(p, matcher: Matcher) -> int:
    """Replace values in one paragraph. A value split across runs goes, as its placeholder,
    into the run it starts in (keeping that run's formatting); its other characters are
    taken out of the runs after."""
    from redact_local.docxml import paragraph_pieces

    pieces = paragraph_pieces(p)
    raw = "".join(t for t, _el in pieces)
    hits = matcher.find_raw(raw)
    if not hits:
        return 0
    drop = [False] * len(raw)
    insert: dict[int, str] = {}
    for a, b, ph in hits:
        for k in range(a, b):
            drop[k] = True
        insert[a] = f"[{ph}]"
    # Where each character sits; a placeholder that would start on a tab or break (values
    # are trimmed, so it doesn't happen in practice) moves to the next text element.
    owner: list[object] = []
    for text, el in pieces:
        owner.extend([el] * len(text))
    for k in sorted(insert):
        if owner[k] is None:
            nxt = next((j for j in range(k, len(raw)) if owner[j] is not None), None)
            if nxt is None or nxt in insert:
                nxt = next((j for j in range(k, -1, -1) if owner[j] is not None and j not in insert), None)
            if nxt is not None:
                insert[nxt] = insert.pop(k) + insert.get(nxt, "")
    pos = 0
    for text, el in pieces:
        end = pos + len(text)
        if el is not None:
            new = []
            for k in range(pos, end):
                if k in insert:
                    new.append(insert[k])
                if not drop[k]:
                    new.append(raw[k])
            joined = "".join(new)
            if joined != text:
                el.text = joined
                el.set(_XML_SPACE, "preserve")
        pos = end
    return len(hits)


def _scrub_authors(root, authors: dict[str, int]) -> int:
    """Comment and revision authors become "Reviewer 1", "Reviewer 2"...; initials "R1"... Returns
    how many attributes held something."""
    from redact_local.docxml import w

    a_attr, i_attr = w("author"), w("initials")
    n = 0
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        name = el.get(a_attr)
        if name is not None:
            if name.strip():
                n += 1
            k = authors.setdefault(name.strip().casefold(), len(authors) + 1)
            el.set(a_attr, f"Reviewer {k}")
            if el.get(i_attr) is not None:
                el.set(i_attr, f"R{k}")
        elif el.get(i_attr) is not None:
            el.set(i_attr, "R")
    return n


_WP_DOCPR = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}docPr"
_PIC_CNVPR = "{http://schemas.openxmlformats.org/drawingml/2006/picture}cNvPr"


def _scrub_alt_text(root) -> int:
    """Picture names and alt text (a file name like "IMG_jane.jpg", a description) cleared."""
    n = 0
    for k, el in enumerate(root.iter(_WP_DOCPR, _PIC_CNVPR), 1):
        for attr in ("descr", "title"):
            if (el.get(attr) or "").strip():
                n += 1
                el.set(attr, "")
        name = el.get("name")
        if name and not re.fullmatch(r"(Picture|Image|Text Box|Shape|Drawing|Graphic) \d+", name):
            n += 1
            el.set("name", f"Picture {k}")
    return n


_CORE_KEEP = {"created", "modified"}
_APP_DROP = {"Company", "Manager", "HyperlinkBase", "Template", "TitlesOfParts", "HeadingPairs", "HLinks"}


def _scrub_docx_properties(d, pkg, parts) -> int:
    """Clear the document properties a Word file carries. Returns how many held something."""
    from lxml import etree

    from redact_local.docxml import w
    from redact_local.extract import docx_root, store_root

    n = 0
    core = d.core_properties._element
    for child in list(core):
        if etree.QName(child).localname in _CORE_KEEP:
            continue
        if (child.text or "").strip():
            n += 1
        core.remove(child)
    for part in parts:
        ct = part.content_type
        if ct.endswith("extended-properties+xml"):
            root = docx_root(part)
            for child in list(root):
                if etree.QName(child).localname in _APP_DROP:
                    if "".join(child.itertext()).strip():
                        n += 1
                    root.remove(child)
            store_root(part)
        elif ct.endswith("wordprocessingml.settings+xml"):
            root = docx_root(part)
            for tag in ("attachedTemplate", "docVars", "mailMerge"):
                for el in list(root.iter(w(tag))):
                    n += max(1, len(el)) if tag == "docVars" else 1
                    el.getparent().remove(el)
            store_root(part)
            for rid, rel in list(part.rels.items()):
                if _rel_kind(rel.reltype) in ("attachedTemplate", "mailMergeSource", "mailMergeHeaderSource",
                                              "recipientData"):
                    del part.rels[rid]
    # Whole parts that only hold metadata: custom properties, the thumbnail (a picture of the
    # first page, not redacted), the list of people who edited it, customXml data (cover-page
    # and SharePoint properties), the glossary (building blocks).
    for owner in (pkg, *parts):
        for rid, rel in list(owner.rels.items()):
            kind = _rel_kind(rel.reltype)
            if kind in ("custom-properties", "thumbnail", "people", "customXml", "glossaryDocument"):
                if kind == "custom-properties" and not rel.is_external:
                    n += max(1, len(docx_root(rel.target_part)))
                else:
                    n += 1
                del owner.rels[rid]
    return n


# ── PDF ────────────────────────────────────────────────────────────────────

def _pdf_copy(src: Path, dst: Path, matcher: Matcher, regions, result: CopyResult, trust: Trust) -> None:
    import pymupdf
    from PIL import Image

    from redact_local.extract import MIN_TEXT_CHARS, PAGE_DPI, _ocr_dpi

    try:
        doc = pymupdf.open(src)
    except Exception:
        raise NotMade("The PDF could not be opened.") from None
    with doc:
        if not doc.is_pdf or doc.needs_pass:
            raise NotMade("It isn't a readable PDF (password-protected, or another format named .pdf).")
        meta = doc.metadata or {}
        result.metadata += sum(1 for k, v in meta.items() if v and k not in ("format", "encryption"))
        try:
            result.metadata += 1 if (doc.get_xml_metadata() or "").strip() else 0
        except Exception:
            pass
        result.metadata += len(doc.get_toc(simple=True) or [])
        flags = pymupdf.TEXTFLAGS_TEXT & ~pymupdf.TEXT_PRESERVE_LIGATURES
        scanned = {r.page: r for r in regions if r.kind == "pdf-page"}
        pictures: dict[int, list] = {}
        for r in regions:
            if r.kind == "pdf-image":
                pictures.setdefault(r.page, []).append(r)
        flat: dict[int, tuple[bytes, object]] = {}
        for i, page in enumerate(doc):
            text = page.get_text("text", flags=flags) or ""
            if len(text.strip()) < MIN_TEXT_CHARS or i in scanned:
                # A scanned page, or one extraction read as one (a split text layer over a
                # full-page picture): box what OCR read, then keep only the picture.
                pix = page.get_pixmap(dpi=_ocr_dpi(page.rect, PAGE_DPI), alpha=False)
                img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                reg = scanned.get(i)
                # Picture pixels per OCR'd pixel: 1 for a scan, more for a page OCR'd at a
                # lower DPI (a split text layer, extract.split_layer_page).
                scale = pix.width / reg.size[0] if reg is not None and reg.size[0] else 1.0
                _vouch(img, reg.layout if reg is not None else None, trust, scale)
                hits = layout_hits(reg.layout, matcher) if reg is not None else []
                boxed = draw_boxes(img, hits, scale) if hits else 0
                # The page's own text layer, where it has one (a scanner's hidden OCR, a split
                # layer): a value found in it is boxed too, from its character boxes, so a name
                # the layer read where OCR misread it is still covered, as it was when such a
                # page was redacted through its layer. The layer itself goes with the flattening.
                if text.strip():
                    boxed += draw_boxes(img, _layer_hits(page, matcher, flags, img.size))
                if boxed:
                    result.boxes += boxed
                    result.pictures_boxed += 1
                result.pictures += 1
                buf = io.BytesIO()
                img.save(buf, format="PNG", optimize=True)
                flat[i] = (buf.getvalue(), pymupdf.Rect(page.rect))
                continue
            rotation = page.rotation
            # A picture's OCR boxes are on the page as shown (turned by its /Rotate); the
            # redactions go in the unturned coordinates set_rotation(0) leaves.
            unturn = page.derotation_matrix
            hits_here = 0
            if rotation:
                page.set_rotation(0)
            page_text, rects = _page_chars(page, flags)
            for a, b, ph in matcher.find_raw(page_text):
                for box in _line_boxes(rects[a:b]):
                    page.add_redact_annot(box, text=f"[{ph}]", fill=(0, 0, 0), text_color=(1, 1, 1),
                                          fontsize=_fit(box, f"[{ph}]"), cross_out=False)
                    hits_here += 1
                result.replaced += 1
            for reg in pictures.get(i, []):
                hits = layout_hits(reg.layout, matcher)
                if not hits:
                    continue
                clip = pymupdf.Rect(reg.clip)
                sx, sy = clip.width / max(reg.size[0], 1), clip.height / max(reg.size[1], 1)
                for boxes, ph in hits:
                    for k, (x0, y0, x1, y1) in enumerate(boxes):
                        box = (pymupdf.Rect(clip.x0 + x0 * sx, clip.y0 + y0 * sy, clip.x0 + x1 * sx,
                                            clip.y0 + y1 * sy) & clip) * unturn
                        label = None if k else f"[{ph}]"
                        page.add_redact_annot(box, text=label, fill=(0, 0, 0), text_color=(1, 1, 1),
                                              fontsize=_fit(box, label or ""), cross_out=False)
                        result.boxes += 1
                        hits_here += 1
                result.pictures_boxed += 1
            result.pictures += len(page.get_images(full=True))
            if hits_here:
                page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
                                      graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                                      text=pymupdf.PDF_REDACT_TEXT_REMOVE)
            if rotation:
                page.set_rotation(rotation)
        out = pymupdf.open()
        with out:
            for i in range(doc.page_count):
                if i in flat:
                    png, rect = flat[i]
                    new = out.new_page(width=rect.width, height=rect.height)
                    new.insert_image(new.rect, stream=png)
                else:
                    out.insert_pdf(doc, from_page=i, to_page=i, links=0, annots=0, widgets=0)
            # Annotations, links and form fields are not read by a run, so none are kept.
            out.scrub(hidden_text=False, redact_images=0)
            for page in out:
                for annot in list(page.annots() or []):
                    page.delete_annot(annot)
            out.set_metadata({})
            out.del_xml_metadata()
            out.save(str(dst), garbage=4, deflate=True, clean=True)


def _page_chars(page, flags) -> tuple[str, list]:
    """The page's text as one string (lines joined by newlines), and each character's box
    with its line number (None for the joins)."""
    chars: list[str] = []
    rects: list = []
    line_no = 0
    raw = page.get_text("rawdict", flags=flags)
    for block in raw.get("blocks", []):
        for line in block.get("lines", []):
            got = False
            for span in line.get("spans", []):
                for ch in span.get("chars", []):
                    chars.append(ch["c"])
                    rects.append((line_no, ch["bbox"]))
                    got = True
            if got:
                chars.append("\n")
                rects.append(None)
                line_no += 1
    return "".join(chars), rects


def _layer_hits(page, matcher: Matcher, flags, size: tuple[int, int]) -> list:
    """Each value in a page's text layer, as boxes on a picture of the page ``size`` pixels
    big (as ``layout_hits`` gives them): a box per line it is on, turned with the page's
    /Rotate (character boxes ignore it, the picture doesn't) and padded like an OCR box."""
    import pymupdf

    page_text, rects = _page_chars(page, flags)
    found = matcher.find_raw(page_text)
    if not found:
        return []
    to_px = page.rotation_matrix * pymupdf.Matrix(size[0] / max(page.rect.width, 1e-6),
                                                  size[1] / max(page.rect.height, 1e-6))
    out = []
    for a, b, ph in found:
        boxes = []
        for r in _line_boxes(rects[a:b]):
            r = r * to_px
            h = r.height
            boxes.append((r.x0 - 0.25 * h, r.y0 - 0.15 * h, r.x1 + 0.25 * h, r.y1 + 0.15 * h))
        if boxes:
            out.append((boxes, ph))
    return out


def _line_boxes(rects) -> list:
    """One rectangle per text line the characters are on."""
    import pymupdf

    by_line: dict[int, object] = {}
    for item in rects:
        if item is None:
            continue
        line, bbox = item
        r = pymupdf.Rect(bbox)
        if r.is_empty:
            continue
        by_line[line] = by_line[line] | r if line in by_line else r
    return list(by_line.values())


def _fit(box, label: str) -> float:
    return max(1.0, min(box.height * 0.8, box.width / (0.6 * max(len(label), 1))))


# ── Images ─────────────────────────────────────────────────────────────────

def _image_copy(src: Path, dst: Path, matcher: Matcher, regions, result: CopyResult, trust: Trust) -> None:
    from PIL import Image, ImageSequence, UnidentifiedImageError

    from redact_local.extract import MAX_FRAMES

    try:
        img = Image.open(src)
    except (UnidentifiedImageError, OSError):
        raise NotMade("The image could not be opened.") from None
    with img:
        fmt = img.format or "PNG"
        result.metadata += len(image_metadata(img))
        by_frame = {r.page: r for r in regions if r.kind == "image"}
        frames = []
        for idx, frame in enumerate(ImageSequence.Iterator(img)):
            if idx >= MAX_FRAMES:
                break      # not read by OCR, so not checked: left out of the copy
            f = frame.copy()
            if f.mode not in ("RGB", "RGBA", "L"):
                f = f.convert("RGBA" if "A" in f.getbands() or "transparency" in f.info else "RGB")
            reg = by_frame.get(idx)
            _vouch(f, reg.layout if reg is not None else None, trust, reg.scale if reg is not None else 1.0)
            hits = layout_hits(reg.layout, matcher) if reg is not None else []
            if hits:
                result.boxes += draw_boxes(f, hits, reg.scale)
                result.pictures_boxed += 1
            result.pictures += 1
            frames.append(f)
    dst.write_bytes(_save_image(frames, fmt if fmt in _SAVE_FORMATS else "PNG"))


# ── Entry point ────────────────────────────────────────────────────────────

def make_copy(src: Path, dst: Path, extracted, analysis, ordinary: set[str] = frozenset(),
              trust: Trust | None = None, read_back=None) -> CopyResult:
    """Write a redacted copy of ``src`` to ``dst``, read it back, and withhold it if a
    redacted value can still be found in it.

    ``read_back``: what reads the copy back (a path in, what ``extract`` returns out). A run
    passes one that caches the reading, so ``check`` doesn't OCR the same copy again."""
    if read_back is None:
        from redact_local.extract import extract as read_back

    kind = FORMATS.get(src.suffix.lower())
    result = CopyResult(path=dst)
    if kind is None:
        return CopyResult(None, "not made", "No copy for this file type.")
    matcher = matcher_for(analysis, ordinary)
    regions = getattr(extracted, "regions", []) or []
    try:
        {"docx": _docx_copy, "pdf": _pdf_copy, "image": _image_copy}[kind](src, dst, matcher, regions, result,
                                                                           trust or Trust())
    except Withheld as exc:
        _remove(dst)
        return CopyResult(None, "withheld", str(exc), withheld_kind=exc.kind)
    except NotMade as exc:
        _remove(dst)
        return CopyResult(None, "not made", str(exc))
    except SafeError as exc:
        _remove(dst)
        return CopyResult(None, "not made", str(exc))
    except Exception:
        log.exception("a redacted copy could not be made")
        _remove(dst)
        return CopyResult(None, "failed", "The copy could not be made (details in run.log).")
    try:
        back = read_back(dst)
    except Exception:
        log.exception("a redacted copy could not be read back")
        _remove(dst)
        return CopyResult(None, "withheld", "The copy could not be read back to check it (details in run.log).",
                          withheld_kind="readable")
    result.residue = matcher.residue(back.text)
    if result.residue:
        _remove(dst)
        result.path, result.status, result.withheld_kind = None, "withheld", "readable"
        result.reason = (f"{result.residue} redacted value(s) could still be read in the copy (a picture or scanned "
                         "page where the boxes missed). The text output is unaffected.")
    return result


def _remove(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        log.exception("could not remove a copy that failed")


# ── Metadata, for check ────────────────────────────────────────────────────

def metadata_text(path: Path) -> str:
    """Every metadata value a copy carries, one per line: what ``check`` searches for known
    values. Never printed."""
    ext = path.suffix.lower()
    out: list[str] = []
    try:
        if ext == ".docx":
            out = _docx_metadata(path)
        elif ext == ".pdf":
            import pymupdf

            with pymupdf.open(path) as doc:
                out = [str(v) for k, v in (doc.metadata or {}).items() if v and k not in ("format", "encryption")]
                out.append(doc.get_xml_metadata() or "")
                out += [str(t[1]) for t in doc.get_toc(simple=True) or []]
        elif ext in IMAGE_COPY_EXT:
            from PIL import Image

            with Image.open(path) as img:
                out = [f"{k} {v}" for k, v in img.info.items() if str(k).lower() not in _KEEP_INFO
                       and isinstance(v, (str, bytes))]
                try:
                    out += [str(v) for v in img.getexif().values()]
                except Exception:
                    pass
    except Exception:
        log.exception("could not read a copy's metadata")
        out = []
    return "\n".join(s.decode("utf-8", "replace") if isinstance(s, bytes) else s for s in out if s)


def _docx_metadata(path: Path) -> list[str]:
    import zipfile

    from lxml import etree

    out: list[str] = []
    with zipfile.ZipFile(path) as z:
        for name in z.namelist():
            low = name.lower()
            if not low.endswith(".xml"):
                continue
            meta_part = low.startswith(("docprops/", "customxml/")) or low.endswith(("people.xml", "settings.xml"))
            try:
                root = etree.fromstring(z.read(name), etree.XMLParser(resolve_entities=False, huge_tree=True))
            except etree.XMLSyntaxError:
                continue
            if meta_part:
                out += [t for t in root.itertext() if t.strip()]
            for el in root.iter():
                if not isinstance(el.tag, str):
                    continue
                for attr, value in el.attrib.items():
                    if meta_part or etree.QName(attr).localname in ("author", "initials", "descr", "title"):
                        out.append(value)
    return out
