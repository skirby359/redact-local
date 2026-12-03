"""Text normalization shared by extraction, names.txt and the keep lists.

Applied to document text before detection and to list entries when they're
read, so the two sides compare in the same form.
"""

from __future__ import annotations

import re
import unicodedata

_ZERO_WIDTH = dict.fromkeys(map(ord, "­​‌‍⁠﻿"), None)
_QUOTES = str.maketrans({"‘": "'", "’": "'", "ʼ": "'", "“": '"', "”": '"'})
_HYPHEN_BREAK = re.compile(r"(?<=[^\W\d_])-[ \t]*\n[ \t]*(?=[^\W\d_])")


def normalize_entry(text: str) -> str:
    """For a list entry: NFKC, no zero-width characters, straight quotes."""
    return unicodedata.normalize("NFKC", text).translate(_ZERO_WIDTH).translate(_QUOTES)


def normalize_text(text: str) -> str:
    """Fold the variants that let a name slip past matching.

    NFKC (ligatures, fullwidth letters), soft hyphens and zero-width characters
    removed, curly apostrophes and quotes made straight, line endings made \\n,
    and words hyphenated across a line break rejoined ("Faker-\\nton").
    """
    text = normalize_entry(text).replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    return _HYPHEN_BREAK.sub("", text)


def normalize_with_map(text: str) -> tuple[str, list[int], list[int]]:
    """``normalize_text`` that also says where each output character came from.

    Returns (normalized, starts, ends): output character ``i`` came from
    ``text[starts[i]:ends[i]]``. Used to find a value detected in normalized text back in a
    document's own characters (Word runs, PDF glyphs, OCR lines). NFKC is applied per
    character cluster (a base character and the combining marks after it), which matches
    whole-string NFKC for text in any one script.
    """
    out: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    i, n = 0, len(text)
    while i < n:
        j = i + 1
        while j < n and unicodedata.combining(text[j]):
            j += 1
        cluster = text[i:j]
        if cluster == "\r" and j < n and text[j] == "\n":
            i = j
            continue
        if cluster == "\r":
            cluster = "\n"
        folded = normalize_entry(cluster).replace("\x00", "").replace("\r", "\n")
        for ch in folded:
            out.append(ch)
            starts.append(i)
            ends.append(j)
        i = j
    norm = "".join(out)
    cuts = [m.span() for m in _HYPHEN_BREAK.finditer(norm)]
    if cuts:
        keep = [True] * len(norm)
        for a, b in cuts:
            for k in range(a, b):
                keep[k] = False
        norm = "".join(c for c, k in zip(norm, keep) if k)
        starts = [s for s, k in zip(starts, keep) if k]
        ends = [e for e, k in zip(ends, keep) if k]
    return norm, starts, ends
