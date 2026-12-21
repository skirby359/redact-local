"""Run one OCR configuration over the synthetic pages; append raw results to a JSONL file.

    python -I bench.py <pages dir> <models dir> <out.jsonl> <config> [cpu|cuda|dml] [threads]
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image

pages_dir, models_dir, out_path, config = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]
device = sys.argv[5] if len(sys.argv) > 5 else "cpu"
threads = int(sys.argv[6]) if len(sys.argv) > 6 else -1

IMAGENET = {"mean": [0.485, 0.456, 0.406], "std": [0.229, 0.224, 0.225]}
HALF = {"mean": [0.5, 0.5, 0.5], "std": [0.5, 0.5, 0.5]}

CONFIGS = {
    # name: (det file, rec file, det normalization, rec version)
    "v5-mobile": ("ch_PP-OCRv5_det_mobile.onnx", "ch_PP-OCRv5_rec_mobile.onnx", IMAGENET, "PP-OCRv5"),
    "v5-mobile-en": ("ch_PP-OCRv5_det_mobile.onnx", "en_PP-OCRv5_rec_mobile.onnx", IMAGENET, "PP-OCRv5"),
    "v5-mobile-latin": ("ch_PP-OCRv5_det_mobile.onnx", "latin_PP-OCRv5_rec_mobile.onnx", IMAGENET, "PP-OCRv5"),
    "v5-server": ("ch_PP-OCRv5_det_server.onnx", "ch_PP-OCRv5_rec_server.onnx", IMAGENET, "PP-OCRv5"),
    "v5-server-half": ("ch_PP-OCRv5_det_server.onnx", "ch_PP-OCRv5_rec_server.onnx", HALF, "PP-OCRv5"),
    "v5-serverdet-en": ("ch_PP-OCRv5_det_server.onnx", "en_PP-OCRv5_rec_mobile.onnx", IMAGENET, "PP-OCRv5"),
    "v6-tiny": ("PP-OCRv6_det_tiny.onnx", "PP-OCRv6_rec_tiny.onnx", HALF, "PP-OCRv6"),
    "v6-small": ("PP-OCRv6_det_small.onnx", "PP-OCRv6_rec_small.onnx", HALF, "PP-OCRv6"),
    "v6-small-imnet": ("PP-OCRv6_det_small.onnx", "PP-OCRv6_rec_small.onnx", IMAGENET, "PP-OCRv6"),
    "v6-medium": ("PP-OCRv6_det_medium.onnx", "PP-OCRv6_rec_medium.onnx", HALF, "PP-OCRv6"),
    "v6-smalldet-medrec": ("PP-OCRv6_det_small.onnx", "PP-OCRv6_rec_medium.onnx", HALF, "PP-OCRv6"),
}


def make_engine():
    if device == "cuda":
        import onnxruntime

        onnxruntime.preload_dlls()   # the CUDA and cuDNN DLLs from the nvidia-* wheels
        # Both packages ask cuDNN for an EXHAUSTIVE algorithm search, which reruns for every
        # new input shape: every page and every batch of line crops. Use the heuristic.
        real = onnxruntime.InferenceSession

        def session(path, sess_options=None, providers=None, **kw):
            fixed = []
            for p in providers or []:
                if isinstance(p, tuple) and p[0] == "CUDAExecutionProvider":
                    p = (p[0], {**p[1], "cudnn_conv_algo_search": "HEURISTIC"})
                fixed.append(p)
            return real(path, sess_options=sess_options, providers=fixed or providers, **kw)
        onnxruntime.InferenceSession = session
    if config == "v3-current" or config.endswith("-via123"):
        # rapidocr-onnxruntime 1.2.3, the package redact-local uses now; "-via123" runs
        # newer model files through it.
        import rapidocr_onnxruntime as pkg
        from rapidocr_onnxruntime import RapidOCR

        m = Path(pkg.__file__).parent / "models"
        det, rec = m / "ch_PP-OCRv3_det_infer.onnx", m / "ch_PP-OCRv3_rec_infer.onnx"
        if config.endswith("-via123"):
            d, r, _n, _v = CONFIGS[config.removesuffix("-via123")]
            det, rec = models_dir / d, models_dir / r
        kw = {}
        if device == "cuda" or det.parent != m:
            # 1.2.3 needs every group's model_path once any of its options is passed.
            kw = {"det_model_path": str(det), "rec_model_path": str(rec),
                  "cls_model_path": str(m / "ch_ppocr_mobile_v2.0_cls_infer.onnx")}
        if device == "cuda":
            kw.update(det_use_cuda=True, rec_use_cuda=True, cls_use_cuda=True)
        eng = RapidOCR(**kw)

        def run(bgr):
            res, _ = eng(bgr)
            return [(np.asarray(b).tolist(), t, float(s)) for b, t, s in (res or [])]
        run.engine = eng
        return run

    from rapidocr import OCRVersion, RapidOCR

    det, rec, norm, ver = CONFIGS[config]
    params = {
        "Global.max_side_len": 4200,     # the pipeline renders pages up to 4200 px: don't shrink them
        "Global.log_level": "error",
        "Det.model_path": str(models_dir / det),
        "Det.ocr_version": OCRVersion(ver),
        "Det.mean": norm["mean"],
        "Det.std": norm["std"],
        "Rec.model_path": str(models_dir / rec),
        "Rec.ocr_version": OCRVersion(ver),
        "EngineConfig.onnxruntime.intra_op_num_threads": threads,
    }
    if device == "cuda":
        params["EngineConfig.onnxruntime.use_cuda"] = True
    elif device == "dml":
        params["EngineConfig.onnxruntime.use_dml"] = True
    eng = RapidOCR(params=params)

    def run(bgr):
        r = eng(bgr)
        if r.txts is None:
            return []
        return [(np.asarray(b).tolist(), t, float(s)) for b, t, s in zip(r.boxes, r.txts, r.scores)]
    run.engine = eng
    return run


def main():
    run = make_engine()
    files = sorted(p for p in pages_dir.glob("*.png") if "__" in p.name)
    only = os.environ.get("BENCH_ONLY")
    if only:
        files = [f for f in files if any(s in f.name for s in only.split(","))]
    if out_path.exists():   # resume: skip pages this configuration already read
        done = set()
        for line in out_path.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            if r["config"] == config and r["device"] == device:
                done.add(r["file"])
        files = [f for f in files if f.stem not in done]
    if not files:
        print(f"{config} {device}: nothing left")
        return
    # Small, quick pages first; the dense fine-print pages last.
    files.sort(key=lambda f: (f.stem.startswith("fine"), f.stem))
    warm = np.ascontiguousarray(np.array(Image.open(files[0]).convert("RGB"))[:, :, ::-1])
    run(warm)
    with out_path.open("a", encoding="utf-8") as fh:
        for f in files:
            bgr = np.ascontiguousarray(np.array(Image.open(f).convert("RGB"))[:, :, ::-1])
            t0 = time.perf_counter()
            items = run(bgr)
            dt = time.perf_counter() - t0
            fh.write(json.dumps({"config": config, "device": device, "threads": threads, "file": f.stem,
                                 "seconds": dt, "items": items}) + "\n")
            fh.flush()
    print(f"{config} {device}: {len(files)} pages")


if __name__ == "__main__":
    main()
