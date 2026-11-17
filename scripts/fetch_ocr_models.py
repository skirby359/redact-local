"""Download the optional Cyrillic OCR model for redact-local, once.

Run it with the Python that has redact-local installed (your venv's python):

    <venv python> scripts/fetch_ocr_models.py

The default OCR model reads Latin and Chinese script only, so Russian, Ukrainian or
Belarusian text in a screenshot comes out as lookalike Latin letters ("npoeKToB" for
"проектов") and names in it are not caught. With this model installed, redact-local
re-reads those lines in Cyrillic.

It fetches two files from the RapidOCR project's official model repository on
ModelScope (RapidAI/RapidOCR), checks each against a pinned SHA256, and saves them in
<venv>/share/redact-local/models. Runs never download anything: the network guard
stays on, and a missing model only means those lines are flagged for a manual check.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import tempfile
import urllib.request
from pathlib import Path

BASE = "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/master/"
FILES = [
    # (path in the repository, saved as, size in bytes, sha256)
    ("onnx/PP-OCRv5/rec/eslav_PP-OCRv5_rec_mobile.onnx", "eslav_PP-OCRv5_rec_mobile.onnx", 7911802,
     "08705d6721849b1347d26187f15a5e362c431963a2a62bfff4feac578c489aab"),
    ("paddle/PP-OCRv5/rec/eslav_PP-OCRv5_rec_mobile/ppocrv5_eslav_dict.txt", "ppocrv5_eslav_dict.txt", 1663,
     "3e95f1581557162870cacdba5af91a4c6be2890710d395b0c3c7578e7ee5e6eb"),
]


def default_dir() -> Path:
    return Path(sys.prefix) / "share" / "redact-local" / "models"


def fetch(remote: str, dest: Path, size: int, sha256: str) -> None:
    req = urllib.request.Request(BASE + remote, headers={"User-Agent": "redact-local-model-fetch"})
    with urllib.request.urlopen(req, timeout=120) as r:  # a fixed https URL
        data = r.read(size + 1)
    if len(data) != size:
        raise SystemExit(f"{dest.name}: expected {size} bytes, got {len(data)}. Nothing saved.")
    got = hashlib.sha256(data).hexdigest()
    if got != sha256:
        raise SystemExit(f"{dest.name}: SHA256 mismatch (got {got}). Nothing saved.")
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
        tmp.write(data)
    Path(tmp.name).replace(dest)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dir", type=Path, default=default_dir(), help="where to save the model (default: %(default)s)")
    args = ap.parse_args()
    args.dir.mkdir(parents=True, exist_ok=True)
    for remote, name, size, sha256 in FILES:
        dest = args.dir / name
        if dest.exists() and hashlib.sha256(dest.read_bytes()).hexdigest() == sha256:
            print(f"{name}: already present and verified")
            continue
        fetch(remote, dest, size, sha256)
        print(f"{name}: downloaded and verified ({size:,} bytes)")
    print(f"Models folder: {args.dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
