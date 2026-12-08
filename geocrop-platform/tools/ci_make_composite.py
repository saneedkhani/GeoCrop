"""CI helper: write small synthetic test images into /data/ci (run inside the api container).

composite77.tif: the real input layout, 7 months x 11 values (reflectance x 10000, NDVI x 10000), int16.
sevenband.tif:   a 7-band image that the platform must reject.
"""
from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import from_origin

OUT = Path("/data/ci")
OUT.mkdir(parents=True, exist_ok=True)
PROFILE = dict(driver="GTiff", width=128, height=128, crs="EPSG:5070",
               transform=from_origin(-1_805_235, 2_920_665, 30, 30))
rng = np.random.default_rng(155)
bands = []
for _ in range(7):
    refl = rng.uniform(0.02, 0.45, size=(10, 128, 128)).astype("float32")
    ndvi = (refl[6] - refl[2]) / (refl[6] + refl[2] + 1e-6)
    bands += [*(refl * 10000), ndvi * 10000]
with rasterio.open(OUT / "composite77.tif", "w", count=77, dtype="int16", nodata=-32768, **PROFILE) as dst:
    dst.write(np.stack(bands).astype("int16"))
with rasterio.open(OUT / "sevenband.tif", "w", count=7, dtype="int16", **PROFILE) as dst:
    dst.write(rng.integers(200, 4000, size=(7, 128, 128)).astype("int16"))
print("written", sorted(p.name for p in OUT.iterdir()))
