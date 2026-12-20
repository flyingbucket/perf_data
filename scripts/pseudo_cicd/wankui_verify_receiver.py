"""Check Wankui's transferred bundle with the receiver's installed perf_pred decoder."""

import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import polars as pl
from perf_pred.data.decoder import ShortSeries, decode_frame
from perf_pred.data.index import scan

root = Path(sys.argv[1])
manifest = json.loads((root / "manifest.json").read_text())
counts = Counter()
eligible = set()
for name in manifest["coverage"]:
    case = json.loads((root / name).read_text())
    for output in case["outputs"]:
        path = root / output["path"]
        try:
            series = decode_frame(
                pl.read_csv(path), manifest["mapping"], output["bins"]
            )
        except ShortSeries:
            if output["decodable"]:
                raise
            counts[(case["size"], "short")] += 1
            continue
        if (
            not output["decodable"]
            or series.rates.shape != (12, output["bins"])
            or not np.isfinite(series.rates).all()
        ):
            raise ValueError(f"decoder mismatch in {path}")
        eligible.add(path)
        counts[(case["size"], "decoded")] += 1
if eligible != {r.path for r in scan(root / "curves")}:
    raise ValueError("perf_pred index differs from declared eligible curves")
if counts["probe", "decoded"] != 45:
    raise ValueError(f"expected 45 usable probe curves: {counts}")
for key, value in sorted(counts.items()):
    print(*key, value)
