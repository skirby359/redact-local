"""Word file internals shared by extraction and the redacted copies.

Both read a paragraph's text the same way (``paragraph_pieces``), so a value detected
in the extracted text is found again in the same paragraph of the copy. Both accept
tracked changes first (``accept_revisions``), so the text and the copy hold the same
words: deleted text is gone and inserted text is plain text.
"""

from __future__ import annotations

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def w(tag: str) -> str:
    return f"{{{W_NS}}}{tag}"


P, T, TBL, TR, TC, SDT, SDT_CONTENT = w("p"), w("t"), w("tbl"), w("tr"), w("tc"), w("sdt"), w("sdtContent")
TXBX = w("txbxContent")
FALLBACK = f"{{{MC_NS}}}Fallback"
CUSTOM_XML = w("customXml")

# Elements whose subtree is not part of the paragraph's own text.
_SKIP = {TXBX, w("pPr"), w("rPr"), w("del"), w("moveFrom"), w("delText"), w("instrText"), FALLBACK,
         w("sdtPr"), w("sdtEndPr"), w("fldData")}
_SPECIAL = {w("tab"): "\t", w("ptab"): "\t", w("br"): "\n", w("cr"): "\n", w("noBreakHyphen"): "-",
            w("softHyphen"): "­"}

# Part content types that hold document text ("stories").
_STORY_SUFFIXES = (
    ".document.main+xml", ".template.main+xml", ".document.macroEnabled.main+xml",
    ".template.macroEnabledTemplate.main+xml", ".header+xml", ".footer+xml", ".footnotes+xml",
    ".endnotes+xml", ".comments+xml",
)


def is_story(content_type: str) -> bool:
    return content_type.startswith("application/vnd.openxmlformats-officedocument.wordprocessingml") and \
        content_type.endswith(_STORY_SUFFIXES)


def stories(document) -> tuple[list, list, list[tuple[str, object]]]:
    """(headers, footers, [(label, notes part)]) of a python-docx document. Its text is read in
    this order: headers, body, footers, then the notes (footnotes, endnotes, comments). A copy
    goes through the parts in the same order, since a value can run from the end of one into
    the next ("... 2026" at the end of the body, a street address in the footer)."""
    from docx.opc.constants import RELATIONSHIP_TYPE as RT

    def of(reltype: str) -> list:
        found = {}
        for rel in document.part.rels.values():
            if rel.reltype == reltype and not rel.is_external:
                found.setdefault(str(rel.target_part.partname), rel.target_part)
        return [found[k] for k in sorted(found)]

    notes = [(label, part) for label, reltype in (("footnotes", RT.FOOTNOTES), ("endnotes", RT.ENDNOTES),
                                                  ("comments", RT.COMMENTS)) for part in of(reltype)]
    return of(RT.HEADER), of(RT.FOOTER), notes


def iter_skip(el, want: set[str] | str, skip: set[str]):
    """Descendants of ``el`` (not ``el`` itself) whose tag is in ``want``, in document
    order, not entering subtrees whose tag is in ``skip``. A wanted element is not entered."""
    want = {want} if isinstance(want, str) else want
    stack = list(reversed(list(el)))
    while stack:
        node = stack.pop()
        tag = node.tag
        if not isinstance(tag, str):
            continue
        if tag in want:
            yield node
            continue
        if tag in skip:
            continue
        stack.extend(reversed(list(node)))


def paragraph_pieces(p) -> list[tuple[str, object]]:
    """The paragraph's text as (text, element) pieces: a ``w:t`` with its element, or a tab
    or break with None. Text boxes inside the paragraph are their own paragraphs, and
    deleted text, field codes and the Fallback copy of a drawing are skipped."""
    out = []
    stack = list(reversed(list(p)))
    while stack:
        node = stack.pop()
        tag = node.tag
        if not isinstance(tag, str) or tag in _SKIP:
            continue
        if tag == T:
            out.append((node.text or "", node))
        elif tag in _SPECIAL:
            out.append((_SPECIAL[tag], None))
        else:
            stack.extend(reversed(list(node)))
    return out


def paragraph_text(p) -> str:
    return "".join(t for t, _el in paragraph_pieces(p))


def text_boxes(el) -> list:
    """Text boxes inside ``el`` (not nested in another text box, not a Fallback copy)."""
    return list(iter_skip(el, TXBX, {FALLBACK}))


# ── Tracked changes ─────────────────────────────────────────────────────────

_REMOVE = {w(t) for t in ("del", "moveFrom", "rPrChange", "pPrChange", "sectPrChange", "tblPrChange",
                          "trPrChange", "tcPrChange", "tblGridChange", "numberingChange",
                          "moveFromRangeStart", "moveFromRangeEnd", "moveToRangeStart", "moveToRangeEnd",
                          "customXmlDelRangeStart", "customXmlDelRangeEnd", "customXmlInsRangeStart",
                          "customXmlInsRangeEnd", "customXmlMoveFromRangeStart", "customXmlMoveFromRangeEnd",
                          "customXmlMoveToRangeStart", "customXmlMoveToRangeEnd", "cellDel", "cellIns",
                          "cellMerge")}
_UNWRAP = {w("ins"), w("moveTo")}


def accept_revisions(root) -> int:
    """Accept every tracked change under ``root``, in place. Returns how many were changed.

    Deleted text (and deleted table rows) is removed, inserted text kept as plain text, and
    the records of formatting changes dropped. Each of these carries its author's name.
    """
    n = 0
    trpr, del_ = w("trPr"), w("del")
    for tr in list(root.iter(TR)):
        props = tr.find(trpr)
        if props is not None and props.find(del_) is not None and tr.getparent() is not None:
            tr.getparent().remove(tr)
            n += 1
    for el in list(root.iter(*_REMOVE)):
        parent = el.getparent()
        if parent is not None:
            parent.remove(el)
            n += 1
    for el in list(root.iter(*_UNWRAP)):
        parent = el.getparent()
        if parent is None:
            continue
        n += 1
        if parent.tag in (w("rPr"), trpr, w("pPr")) or not len(el):
            parent.remove(el)      # a marker ("this paragraph mark / row was inserted")
            continue
        i = parent.index(el)
        for child in list(el):
            parent.insert(i, child)
            i += 1
        parent.remove(el)
    return n
