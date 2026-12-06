"""Time every stage of the GeoCrop pipeline on the AOI 1 composite (runs inside the worker image).

    docker compose run --rm --no-deps -v "$PWD/backend:/app" -v "$PWD/tools:/tools" worker \
        python /tools/benchmark_pipeline.py --label baseline --repeat 2

Prints one JSON line per run; median of the repeats is reported. Nothing is written to the database.
"""
import argparse
import json
import os
import resource
import statistics
import tempfile
import time
from pathlib import Path

import sys
sys.path.insert(0, "/app")
SRC = "/data/raw/aoi1_composite_2022.tif"


def one_run() -> dict:
    from model_registry.base import RunContext
    from model_registry.raster_io import to_cog
    from model_registry.registry import Registry
    from app.services import rasters
    reg = Registry(["/app/model_registry/builtin"])
    tmp = Path(tempfile.mkdtemp())
    t = {}

    def tm(k, f):
        s = time.perf_counter()
        r = f()
        t[k] = time.perf_counter() - s
        return r

    if hasattr(rasters, "ingest_to_cog"):          # one-pass ingest (after step 2)
        cog = tm("ingest", lambda: rasters.ingest_to_cog(SRC, tmp / "img.cog.tif", keep_integer=True))
    else:
        def ingest():
            p = rasters.preprocess_to_model_grid(SRC, tmp / "pre.tif", keep_integer=True)
            return to_cog(p, tmp / "img.cog.tif", categorical=False)
        cog = tm("ingest", ingest)
    def display():
        d = rasters.extract_bands(cog, tmp / "d.tif", (36, 35, 34))
        return to_cog(d, tmp / "d.cog.tif", categorical=False)
    tm("display", display)
    up = {}
    for k in ("cropland", "croptype", "example_ndvi"):
        m = reg.get(k)
        o = tmp / k
        o.mkdir()
        ctx = RunContext("bench", str(cog), dict(up), o, Path("/data/models"), m.manifest)
        task = m.create()
        r = tm(k, lambda: task.run(ctx))
        up.update({a: str(b) for a, b in r.files.items()})
    t["total"] = sum(t.values())
    t["cog_mb"] = (tmp / "img.cog.tif").stat().st_size / 1e6
    t["peak_mb"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    return {k: round(v, 2) for k, v in t.items()}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="run")
    ap.add_argument("--repeat", type=int, default=2)
    a = ap.parse_args()
    runs = [one_run() for _ in range(a.repeat)]
    med = {k: round(statistics.median(r[k] for r in runs), 2) for k in runs[0]}
    print(json.dumps({"label": a.label, "median": med, "runs": runs}))
