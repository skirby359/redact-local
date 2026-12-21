"""The OCR model sets a profile can choose (``ocr_models`` in profiles.toml), and the
optional model files scripts/fetch_ocr_models.py downloads.

"pp-ocrv3" is what redact-local has always used: the detection and recognition models
inside the rapidocr-onnxruntime package. The others run on RapidOCR 3 (the ``ocr-v6``
extra) with model files from RapidOCR's official model repository on ModelScope, each
checked against the SHA256 below when it is downloaded and again when it is loaded.
Nothing is ever downloaded during a run: a missing file stops the run with a message
that says what to fetch.

What a set reads differently (on synthetic test pages: car-deal forms, 6-point fine
print, a letter, an itemization table, each scanned nine ways) is in README.md, "OCR
models".
"""

from __future__ import annotations

from dataclasses import dataclass

# An immutable tag of RapidOCR's model repository: the files RapidOCR 3.10 registers.
BASE_URL = "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/"


@dataclass(frozen=True)
class ModelFile:
    remote: str   # path in the model repository, under BASE_URL
    name: str     # file name in the models folder
    size: int     # bytes
    sha256: str


@dataclass(frozen=True)
class ModelSet:
    name: str
    description: str
    det: ModelFile | None = None   # None: the models inside rapidocr-onnxruntime
    rec: ModelFile | None = None
    cls: ModelFile | None = None
    ocr_version: str = ""          # RapidOCR 3's name for the model generation

    @property
    def files(self) -> tuple[ModelFile, ...]:
        return tuple(f for f in (self.det, self.rec, self.cls) if f is not None)

    @property
    def bundled(self) -> bool:
        return not self.files


# The angle classifier both generations use (the same network rapidocr-onnxruntime ships).
_CLS = ModelFile("onnx/PP-OCRv4/cls/ch_ppocr_mobile_v2.0_cls_mobile.onnx", "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
                 585532, "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c")

SETS: dict[str, ModelSet] = {s.name: s for s in (
    ModelSet("pp-ocrv3", "PP-OCRv3, inside rapidocr-onnxruntime (what 0.4.0 reads with)"),
    ModelSet(
        "pp-ocrv6-small", "PP-OCRv6 small, on RapidOCR 3",
        det=ModelFile("onnx/PP-OCRv6/det/PP-OCRv6_det_small.onnx", "PP-OCRv6_det_small.onnx", 9929594,
                      "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f"),
        rec=ModelFile("onnx/PP-OCRv6/rec/PP-OCRv6_rec_small.onnx", "PP-OCRv6_rec_small.onnx", 21234383,
                      "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884"),
        cls=_CLS, ocr_version="PP-OCRv6"),
    # PP-OCRv6 medium and tiny were measured too and are not offered: medium missed far more
    # words than small on blurred, faint and phone-photo forms and was about four times
    # slower; tiny misread more (README.md, "OCR models").
)}

DEFAULT = "pp-ocrv3"
