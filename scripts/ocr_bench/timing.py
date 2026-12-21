"""Seconds per page, round-robin: every configuration reads page 1, then every one reads
page 2, and so on, so load from other programs falls on all of them alike.

    python -I timing.py <pages dir> <models dir> <out.json> <device> <config> [<config> ...]
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image

pages_dir, models_dir, out_path, device = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]
configs = sys.argv[5:]
PAGES = os.environ.get("TIMING_PAGES", "form1__clean300,form2__scan150,form3__phone,letter__clean300,"
                       "table__scan200,fine1__clean300,fine2__faint").split(",")
ROUNDS = int(os.environ.get("TIMING_ROUNDS", "2"))

sys.argv = [sys.argv[0], str(pages_dir), str(models_dir), "unused", "v3-current", device]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench  # noqa: E402

engines = {}
for c in configs:
    bench.config = c
    engines[c] = bench.make_engine()

imgs = {p: np.ascontiguousarray(np.array(Image.open(pages_dir / f"{p}.png").convert("RGB"))[:, :, ::-1]) for p in PAGES}
for c, run in engines.items():   # warm up: first-run allocation and graph optimisation
    run(imgs[PAGES[0]])

times = {c: {p: [] for p in PAGES} for c in configs}
for _ in range(ROUNDS):
    for p in PAGES:
        for c, run in engines.items():
            t0 = time.perf_counter()
            run(imgs[p])
            times[c][p].append(time.perf_counter() - t0)

out = {c: {p: min(v) for p, v in d.items()} for c, d in times.items()}
json.dump({"device": device, "rounds": ROUNDS, "min_seconds": out}, open(out_path, "w"), indent=1)
print(f"{'config':24} " + " ".join(f"{p[:14]:>14}" for p in PAGES) + f" {'mean':>7}")
for c, d in out.items():
    print(f"{c:24} " + " ".join(f"{d[p]:14.2f}" for p in PAGES) + f" {sum(d.values()) / len(d):7.2f}")
