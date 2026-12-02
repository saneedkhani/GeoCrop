"""predict_croptype.py - crop-type map from a 77-band monthly composite GeoTIFF (same input as the cropland package).

    python predict_croptype.py --composite aoi_composite.tif --cropland cropland.tif --out crop_type.tif [--cropland-threshold 0.35]
INPUT  composite: 77 bands = 7 months (Apr..Oct) x 11 (B02 B03 B04 B05 B06 B07 B08 B8A B11 B12 NDVI), int16 = value x 10000,
       nodata -32768. --cropland: output of predict_cropland.py (band 1 = cropland probability, nodata -1).
OUTPUT GeoTIFF: band 1 CDL crop code (0 = ignored / no data, 9999 = other crops), band 2 confidence (-1 none),
       band 3 cropland probability used for the gate (-1 none).
"""
import argparse
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))          # croptype_model.py next to this file
from croptype_model import load_model  # noqa: E402

def fill_months(f, ok):
    """f: (N, T, B) values, ok: (N, T) valid months. Missing months are filled by linear interpolation between the
    nearest valid months (or copied from the nearest one at the ends)."""
    t_ = f.shape[1]
    idx = ok.astype(np.int64) @ (1 << np.arange(t_))
    for pat in np.unique(idx):
        v = [m for m in range(t_) if (pat >> m) & 1]
        if len(v) == t_ or not v:
            continue
        rows = np.where(idx == pat)[0]
        for m in range(t_):
            if m in v:
                continue
            left = [x for x in v if x < m]
            right = [x for x in v if x > m]
            if not left:
                f[rows, m] = f[rows, right[0]]
            elif not right:
                f[rows, m] = f[rows, left[-1]]
            else:
                lo, hi = left[-1], right[0]
                w = (m - lo) / (hi - lo)
                f[rows, m] = (1 - w) * f[rows, lo] + w * f[rows, hi]
    return f


def predict_raster(predict_fn, composite, out, cropland=None, cropland_threshold=0.35, rows=256, min_valid_months=6,
                   n_months=7, n_values=11, nodata=-32768):
    """predict_fn(X (N, 77) float32) -> (codes (N,), confidence (N,)). Writes a 3-band float32 GeoTIFF."""
    import rasterio
    from rasterio.windows import Window

    t0, n, n_ignored = time.time(), 0, 0
    if cropland is None:
        print("WARNING: no cropland map given -> every valid pixel gets a crop type")
    with rasterio.open(composite) as src:
        if src.count != n_months * n_values:
            raise ValueError(f"expected {n_months * n_values} bands, found {src.count}")
        crop = rasterio.open(cropland) if cropland else None
        if crop is not None and (crop.width, crop.height, crop.transform) != (src.width, src.height, src.transform):
            raise ValueError("cropland map and composite must be on the same grid (size and transform)")
        prof = src.profile.copy()
        prof.update(count=3, dtype="float32", nodata=-1, compress="deflate", tiled=True, blockxsize=256, blockysize=256)
        prof.pop("predictor", None)
        with rasterio.open(out, "w", **prof) as dst:
            for b, d in enumerate(["cdl_crop_code_0_ignored", "croptype_confidence", "cropland_probability"], 1):
                dst.set_band_description(b, d)
            for r0 in range(0, src.height, rows):
                h = min(rows, src.height - r0)
                win = Window(0, r0, src.width, h)
                X = src.read(window=win).reshape(n_months, n_values, h * src.width)
                ok = (X != nodata).all(1)                                       # (months, pixels)
                use = ok.sum(0) >= min_valid_months
                cp = crop.read(1, window=win).reshape(-1).astype(np.float32) if crop is not None else np.full(h * src.width, -1, np.float32)
                if crop is not None:
                    gate = np.isfinite(cp) & (cp >= cropland_threshold)
                    n_ignored += int((use & ~gate & (cp >= 0)).sum())
                    use &= gate
                code = np.zeros(h * src.width, np.float32)
                conf = np.full(h * src.width, -1, np.float32)
                if use.any():
                    f = np.transpose(X[:, :, use], (2, 0, 1)).astype(np.float32) / 10000.0
                    f = fill_months(f, ok[:, use].T).reshape(-1, n_months * n_values)
                    c, p = predict_fn(f)
                    code[use], conf[use] = c, np.nan_to_num(p, nan=-1)
                    n += len(c)
                dst.write(code.reshape(h, src.width), 1, window=win)
                dst.write(conf.reshape(h, src.width), 2, window=win)
                dst.write(cp.reshape(h, src.width), 3, window=win)
        if crop is not None:
            crop.close()
    print(f"crop type for {n:,} pixels, {n_ignored:,} ignored (cropland probability < {cropland_threshold}) "
          f"in {time.time() - t0:.0f} s -> {out}")
    return dict(predicted=n, ignored=n_ignored)

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--composite", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--cropland", help="output of predict_cropland.py (band 1 = cropland probability)")
    ap.add_argument("--cropland-threshold", type=float, default=0.35, help="ignore pixels with cropland probability below this")
    ap.add_argument("--device", default="cpu")
    a = ap.parse_args()
    m = load_model(a.device)
    predict_raster(lambda X: m.predict(X), a.composite, a.out, a.cropland, a.cropland_threshold)
