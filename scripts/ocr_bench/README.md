# OCR model comparison

The scripts behind the numbers in README.md, "OCR models". Everything here is synthetic:
the pages are drawn in code with made-up names, addresses and numbers. Never point these
scripts at a matter folder.

Run them in a separate venv, not the one redact-local runs from, with `rapidocr` 3.x,
`rapidocr_onnxruntime` 1.2.3, `onnxruntime` (or `onnxruntime-gpu` for `cuda`), `pillow`,
`numpy` and `rapidfuzz`. Keep the output folder outside any synced folder: the pages are
about 120 MB.

```
python -I gen_pages.py <out>                      # 7 layouts x 9 scan conditions, plus truth.json
python -I bench.py <out> <models> <out>/r.jsonl v6-small cuda    # one configuration; resumable
python -I score.py <out>/truth.json <out>/r.jsonl                # missed, wrong, run-together words...
python -I timing.py <out> <models> <out>/t.json cpu v3-current v6-small   # round-robin seconds per page
```

`<models>` holds the model files bench.py names. `scripts/fetch_ocr_models.py --dir <models>
--models pp-ocrv6-small` fetches the PP-OCRv6 small set. The other files (PP-OCRv6 tiny and
medium, PP-OCRv5) come from the same repository and tag, under `onnx/PP-OCRv6/` and
`onnx/PP-OCRv5/`; check each against the SHA256 in rapidocr 3.10's `default_models.yaml`.
`v3-current` is rapidocr-onnxruntime 1.2.3 as redact-local calls it. A name ending in
`-via123` runs that configuration's files through rapidocr-onnxruntime 1.2.3 instead of
RapidOCR 3.

Scoring is order-free. A reference word counts as read when the OCR output has the same
word, and an OCR word that matches no reference word counts as wrong. A wrong word that
equals two or more neighbouring reference words joined up, give or take one or two
letters, counts as run together.
