"""Score OCR results (JSONL from bench.py) against the synthetic pages' known text.

    python -I score.py <truth.json> <results.jsonl> [more.jsonl ...]

Per page: reference words read exactly (multiset match, order-free), OCR words that match no
reference word ("wrong"), wrong words that are two or more reference words run together
(exactly or within a small edit distance), wrong words that look like a capitalized name, OCR
lines under 0.80 confidence (they withhold a redacted copy), and seconds.
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from rapidfuzz.distance import Levenshtein

STRIP = ".,;:!?()[]{}\"'$%*_-|`~\u2018\u2019\u201c\u201d"


def norm(tok: str) -> str:
    return tok.replace("\u2019", "'").strip(STRIP)


def key(tok: str) -> str:
    return re.sub(r"[^a-z0-9]", "", tok.lower())


def layout_text(items) -> str:
    """The pipeline's ocr_layout line grouping (extract.py), on (box, text, score) items."""
    boxes = []
    for box, text, _s in items:
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        boxes.append((min(xs), min(ys), max(xs), max(ys), text))
    order = sorted(range(len(boxes)), key=lambda k: ((boxes[k][1] + boxes[k][3]) / 2, boxes[k][0]))
    lines = []
    for k in order:
        _x0, top, _x1, bottom, _t = boxes[k]
        mid, height = (top + bottom) / 2, max(1.0, bottom - top)
        if lines and abs(mid - lines[-1]["mid"]) <= max(4.0, 0.45 * height):
            lines[-1]["items"].append(k)
        else:
            lines.append({"mid": mid, "items": [k]})
    return "\n".join(" ".join(boxes[k][4] for k in sorted(l["items"], key=lambda k: boxes[k][0])) for l in lines)


def concat_keys(lines: list[str]) -> set[str]:
    out = set()
    for line in lines:
        toks = [key(t) for t in line.split()]
        toks = [t for t in toks if t]
        for i in range(len(toks)):
            acc = toks[i]
            for j in range(i + 1, min(i + 8, len(toks))):
                acc += toks[j]
                out.add(acc)
    return out


CAP = re.compile(r"^[A-Z][A-Za-z']{2,}$")


def score_page(truth_lines: list[str], items) -> dict:
    ref = Counter(t for t in (norm(x) for l in truth_lines for x in l.split()) if t)
    text = layout_text(items)
    ocr = [t for t in (norm(x) for x in text.split()) if t]
    got = Counter(ocr)
    matched = sum((ref & got).values())
    wrong = list((got - ref).elements())
    concats = concat_keys(truth_lines)
    by_len = defaultdict(list)
    for c in concats:
        by_len[len(c)].append(c)
    run_together = 0
    for w in wrong:
        k = key(w)
        if len(k) < 5:
            continue
        if k in concats:
            run_together += 1
            continue
        if len(k) >= 8:
            d = 1 if len(k) < 16 else 2
            if any(Levenshtein.distance(k, c, score_cutoff=d) <= d
                   for n in range(len(k) - d, len(k) + d + 1) for c in by_len.get(n, ())):
                run_together += 1
    return {
        "ref": sum(ref.values()), "ocr": len(ocr), "matched": matched, "wrong": len(wrong),
        "run_together": run_together, "cap_wrong": sum(1 for w in wrong if CAP.match(w)),
        "low_conf": sum(1 for _b, _t, s in items if s < 0.80),
    }


def main():
    truth = json.load(open(sys.argv[1], encoding="utf-8"))
    rows = []
    for path in sys.argv[2:]:
        for line in open(path, encoding="utf-8"):
            r = json.loads(line)
            page, cond = r["file"].split("__")
            s = score_page(truth[page], r["items"])
            s.update(config=r["config"], device=r["device"], page=page, cond=cond, seconds=r["seconds"])
            rows.append(s)
    json.dump(rows, open(Path(sys.argv[2]).with_name("scores.json"), "w"), indent=0)   # beside the results

    def table(group_key, title):
        agg = defaultdict(lambda: Counter())
        secs = defaultdict(list)
        for s in rows:
            g = group_key(s)
            for k in ("ref", "ocr", "matched", "wrong", "run_together", "cap_wrong", "low_conf"):
                agg[g][k] += s[k]
            agg[g]["pages"] += 1
            agg[g]["pages_lowconf"] += s["low_conf"] > 0
            secs[g].append(s["seconds"])
        print(f"\n## {title}")
        print(f"{'group':42} {'pages':>5} {'missed%':>8} {'wrong':>6} {'runtog':>6} {'capwrong':>8} {'lowconf':>7} {'pg<.8':>5} {'s/page':>7}")
        for g in sorted(agg):
            a = agg[g]
            missed = 100 * (1 - a["matched"] / a["ref"])
            print(f"{' / '.join(g):42} {a['pages']:5d} {missed:8.2f} {a['wrong']:6d} {a['run_together']:6d} "
                  f"{a['cap_wrong']:8d} {a['low_conf']:7d} {a['pages_lowconf']:5d} {sum(secs[g]) / len(secs[g]):7.2f}")

    table(lambda s: (s["config"], s["device"]), "By configuration (all pages)")
    table(lambda s: (s["cond"], s["config"], s["device"]), "By condition")
    table(lambda s: (s["page"], s["config"], s["device"]), "By page layout")


if __name__ == "__main__":
    main()
