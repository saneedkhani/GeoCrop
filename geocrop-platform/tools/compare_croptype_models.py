"""Compare the previous crop-type model (Random Forest) with InceptionTime on AOI 1, against CDL 2022.

    docker compose run --rm --no-deps -v "$PWD/tools:/tools" -v "$OUT:/out" worker python /tools/compare_croptype_models.py

All models are scored on the same CDL cropland pixels. Scores use the previous model's 14 classes (13 AOI 1 crops +
Other) so both can be compared; InceptionTime is also scored on its own classes.
Reads: raw/usa_cdl_aoi1.tif, raw/aoi1_sentinel2.tif, raw/aoi1_composite_2022.tif and the trained models on /data.
"""
import json
import os
import resource
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import rasterio

sys.path[:0] = ["/app", "/tools"]
from compare_cropland_models import DATA, NON_CROP_CODES, S2_MONTHLY, cdl_grid, stage_croptype, stage_lstm  # noqa: E402

OUT = Path("/out")


def inception():
    from model_registry.registry import Registry
    Registry(["/app/model_registry/builtin"])
    task = sys.modules["geocrop_models.croptype.task"]
    net, names = task.load_model_safely(DATA / "models/croptype_inceptiontime/model_export.pt")
    cdl, _ = cdl_grid()
    keep = (cdl != 0) & ~np.isin(cdl, NON_CROP_CODES)
    pred, conf = np.full(cdl.shape, -1, np.int16), np.full(cdl.shape, np.nan, np.float32)
    with rasterio.open(S2_MONTHLY) as s:
        t0 = time.perf_counter()
        for r in range(0, s.height, 256):
            h = min(256, s.height - r)
            f, use = task.block_features(s.read(window=rasterio.windows.Window(0, r, s.width, h)).astype("float32"), keep[r:r + h])
            if len(f):
                i, c = task.predict_classes(net, f)
                p, q = pred[r:r + h].reshape(-1), conf[r:r + h].reshape(-1)
                p[use], q[use] = i, c
                pred[r:r + h], conf[r:r + h] = p.reshape(h, -1), q.reshape(h, -1)
    return pred, conf, time.perf_counter() - t0


STAGES = {"rf_own_image": lambda: stage_croptype(OUT, "single"), "rf_2022": lambda: stage_croptype(OUT, "derived"),
          "inception_2022": inception, "lstm": lambda: stage_lstm(OUT)}


def scores(truth, pred, classes):
    per = {}
    for k, n in enumerate(classes):
        tp = int(((pred == k) & (truth == k)).sum()); p = int((pred == k).sum()); t = int((truth == k).sum())
        if t:
            pr, rc = tp / p if p else 0.0, tp / t
            per[n] = {"pixels": t, "precision": round(pr, 3), "recall": round(rc, 3), "f1": round(2 * pr * rc / (pr + rc), 3) if pr + rc else 0.0}
    return {"accuracy": round(float((truth == pred).mean()), 4), "macro_f1": round(float(np.mean([v["f1"] for v in per.values()])), 4), "per_class": per}


def evaluate():
    from app.services.cdl import CDL_NAMES
    cdl, _ = cdl_grid()
    old = json.loads((DATA / "models/aoi1_croptype.metrics.json").read_text())["class_names"]
    cj = json.loads((DATA / "models/croptype_inceptiontime/classes.json").read_text())
    codes, names = np.array(cj["index_to_cdl_code"]), cj["index_to_name"]
    P = {k: np.load(OUT / f"{k}.npy") for k in ("rf_own_image", "rf_2022", "inception_2022")}
    m = np.all([p >= 0 for p in P.values()], axis=0)
    c = cdl[m]
    to_old = {n: i for i, n in enumerate(old)}
    other = to_old["Other crop"]
    truth14 = np.array([to_old.get(CDL_NAMES.get(v, ""), other) for v in range(256)])[c]
    new_to_14 = np.array([to_old.get(n, other) for n in names])
    res = {"pixels": int(m.sum()), "classes14": old}
    for k, p in P.items():
        res[k] = scores(truth14, new_to_14[p[m]] if k.startswith("inc") else p[m], old)
        res[k].update(json.loads((OUT / f"{k}.json").read_text()))
    pos = {int(v): i for i, v in enumerate(codes)}
    truth34 = np.array([pos.get(v, pos[9999]) for v in range(256)])[c]
    res["inception_own_34_classes"] = scores(truth34, P["inception_2022"][m], names)
    # End to end, as the platform runs it: crop type only where the LSTM says cropland (class 1)
    crop = np.load(OUT / "lstm.npy")
    g = m & (crop == 1)
    res["end_to_end"] = {"cdl_cropland_pixels": int(m.sum()), "kept_by_lstm": int(g.sum()),
                         "accuracy_on_kept": round(float((np.where(True, new_to_14[P["inception_2022"][g]], 0) == truth14[(crop == 1)[m]]).mean()), 4)}
    conf = np.load(OUT / "inception_2022_conf.npy")[m]
    ok = new_to_14[P["inception_2022"][m]] == truth14
    res["confidence"] = {"mean": round(float(conf.mean()), 3), "accuracy_if_conf_ge_0.8": round(float(ok[conf >= .8].mean()), 4),
                         "share_conf_ge_0.8": round(float((conf >= .8).mean()), 4)}
    # most common mistakes of the new model
    t, p = truth14[~ok], new_to_14[P["inception_2022"][m]][~ok]
    pair, n = np.unique(t * 100 + p, return_counts=True)
    res["top_confusions"] = [[old[v // 100], old[v % 100], int(x)] for v, x in sorted(zip(pair, n), key=lambda z: -z[1])[:8]]
    (OUT / "comparison.json").write_text(json.dumps(res, indent=1))
    print(json.dumps(res))


if __name__ == "__main__":
    if len(sys.argv) > 1:
        a, b, sec = STAGES[sys.argv[1]]()
        np.save(OUT / f"{sys.argv[1]}.npy", a)
        if b is not None:
            np.save(OUT / f"{sys.argv[1]}_conf.npy", b)
        (OUT / f"{sys.argv[1]}.json").write_text(json.dumps({"predict_seconds": round(sec, 1), "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)}))
    else:
        for s in STAGES:
            subprocess.run([sys.executable, __file__, s], check=True, env=os.environ)
        evaluate()
