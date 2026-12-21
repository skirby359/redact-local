"""Download optional OCR models for redact-local, once.

Run it with the Python that has redact-local installed (your venv's python):

    <venv python> scripts/fetch_ocr_models.py                         # the Cyrillic model
    <venv python> scripts/fetch_ocr_models.py --models pp-ocrv6-small  # a model set

"cyrillic": the default OCR model reads Latin and Chinese script only, so Russian,
Ukrainian or Belarusian text in a screenshot comes out as lookalike Latin letters
("npoeKToB" for "проектов") and names in it are not caught. With this model installed,
redact-local re-reads those lines in Cyrillic.

"pp-ocrv6-small": the model set profiles.toml's ocr_models can name besides the default
(src/redact_local/ocrmodels.py). It also needs RapidOCR 3: pip install -e "<clone>[ocr-v6]".

Every file comes from the RapidOCR project's official model repository on ModelScope
(RapidAI/RapidOCR), is checked against a pinned size and SHA256, and is saved in
<venv>/share/redact-local/models. Runs never download anything: the network guard stays
on, and a missing model either flags lines for a manual check (Cyrillic) or stops the
run with a message saying what to fetch (a model set).
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import tempfile
import urllib.request
from pathlib import Path

from redact_local import ocrmodels

CYRILLIC_BASE = "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/master/"
CYRILLIC = [
    # (path in the repository, saved as, size in bytes, sha256)
    ("onnx/PP-OCRv5/rec/eslav_PP-OCRv5_rec_mobile.onnx", "eslav_PP-OCRv5_rec_mobile.onnx", 7911802,
     "08705d6721849b1347d26187f15a5e362c431963a2a62bfff4feac578c489aab"),
    ("paddle/PP-OCRv5/rec/eslav_PP-OCRv5_rec_mobile/ppocrv5_eslav_dict.txt", "ppocrv5_eslav_dict.txt", 1663,
     "3e95f1581557162870cacdba5af91a4c6be2890710d395b0c3c7578e7ee5e6eb"),
]
CHOICES = ["cyrillic", *(name for name, s in ocrmodels.SETS.items() if not s.bundled)]


def default_dir() -> Path:
    return Path(sys.prefix) / "share" / "redact-local" / "models"


def files_for(name: str) -> list[tuple[str, str, int, str]]:
    """(URL, saved as, size, sha256) for each file of a choice."""
    if name == "cyrillic":
        return [(CYRILLIC_BASE + remote, saved, size, sha) for remote, saved, size, sha in CYRILLIC]
    return [(ocrmodels.BASE_URL + f.remote, f.name, f.size, f.sha256) for f in ocrmodels.SETS[name].files]


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fetch(url: str, dest: Path, size: int, sha256: str) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "redact-local-model-fetch"})
    with urllib.request.urlopen(req, timeout=600) as r:  # a fixed https URL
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
    ap.add_argument("--dir", type=Path, default=default_dir(), help="where to save the models (default: %(default)s)")
    ap.add_argument("--models", nargs="+", choices=CHOICES, default=["cyrillic"],
                    help="what to fetch (default: cyrillic)")
    args = ap.parse_args()
    args.dir.mkdir(parents=True, exist_ok=True)
    seen = set()
    for choice in args.models:
        for url, name, size, sha256 in files_for(choice):
            if name in seen:
                continue
            seen.add(name)
            dest = args.dir / name
            if dest.exists() and sha256_of(dest) == sha256:
                print(f"{name}: already present and verified")
                continue
            fetch(url, dest, size, sha256)
            print(f"{name}: downloaded and verified ({size:,} bytes)")
    print(f"Models folder: {args.dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
