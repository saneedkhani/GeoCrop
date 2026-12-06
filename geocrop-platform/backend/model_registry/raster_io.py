"""Small helpers shared by model tasks: windowed reading, feature building and COG writing."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import numpy as np
import rasterio
import rasterio.shutil
from rasterio.windows import Window

S2_BANDS = ["B2", "B3", "B4", "B8", "B11", "B12", "NDVI"]


def windows(src: rasterio.io.DatasetReader, size: int = 512) -> Iterator[Window]:
    for row in range(0, src.height, size):
        for col in range(0, src.width, size):
            yield Window(col, row, min(size, src.width - col), min(size, src.height - row))


def s2_features(block: np.ndarray) -> np.ndarray:
    """Return the 7 training features (B2,B3,B4,B8,B11,B12,NDVI) for a (bands,h,w) block.

    Accepts 7-band input as trained, or 6 bands and computes NDVI exactly like the
    training composite: (B8 - B4) / (B8 + B4).
    """
    block = block.astype("float32")
    if block.shape[0] == 77:
        return _features_from_monthly(block)
    if block.shape[0] == 7:
        return block
    if block.shape[0] == 6:
        b4, b8 = block[2], block[3]
        with np.errstate(divide="ignore", invalid="ignore"):
            ndvi = (b8 - b4) / (b8 + b4)
        return np.concatenate([block, ndvi[None]], axis=0)
    raise ValueError(f"Expected 6 or 7 Sentinel-2 bands or the 77-band monthly composite, got {block.shape[0]}")


# 77-band monthly composite = 7 months (Apr..Oct) x [B02 B03 B04 B05 B06 B07 B08 B8A B11 B12 NDVI]
_MONTHLY_LEGACY_BANDS = [0, 1, 2, 6, 8, 9]          # B02 B03 B04 B08 B11 B12
_MAY_TO_SEP = slice(1, 6)                           # same season as the single composite the RF models were trained on


def _features_from_monthly(block: np.ndarray) -> np.ndarray:
    """The 7 single-composite features (B2 B3 B4 B8 B11 B12 NDVI) from a 77-band monthly composite:
    median over May..September per band, NDVI from those medians (as the GEE median composite did)."""
    import warnings
    h, w = block.shape[1:]
    b = np.where(np.isfinite(block) & (block > -32000), block, np.nan).reshape(7, 11, h, w)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        med = np.nanmedian(b[_MAY_TO_SEP][:, _MONTHLY_LEGACY_BANDS], axis=0)
        b4, b8 = med[2], med[3]
        ndvi = (b8 - b4) / (b8 + b4)
    return np.concatenate([med, ndvi[None]], axis=0).astype("float32")


def output_profile(src: rasterio.io.DatasetReader, dtype: str, nodata) -> dict:
    prof = src.profile.copy()
    prof.update(driver="GTiff", count=1, dtype=dtype, nodata=nodata, tiled=True,
                blockxsize=512, blockysize=512, compress="deflate")
    return prof


# ZSTD (level 3) compresses faster than DEFLATE; the horizontal predictor shrinks integer imagery further.
# Class maps keep no predictor (their values are labels, not smooth signals).
def cog_options(categorical: bool, dtype: str) -> dict:
    predictor = "2" if not categorical and dtype.startswith(("int", "uint")) else "NO"
    return dict(driver="COG", COMPRESS="ZSTD", LEVEL=3, PREDICTOR=predictor, BLOCKSIZE=512,
                OVERVIEW_RESAMPLING="NEAREST" if categorical else "AVERAGE", NUM_THREADS="ALL_CPUS")


def to_cog(src_path, dst_path: Path, categorical: bool) -> Path:
    """Write a Cloud-Optimized GeoTIFF from a file path or an open dataset (e.g. a WarpedVRT)."""
    if isinstance(src_path, (str, Path)):
        with rasterio.open(src_path) as src:
            dtype = src.dtypes[0]
    else:
        dtype = src_path.dtypes[0]
    rasterio.shutil.copy(src_path if not isinstance(src_path, Path) else str(src_path), str(dst_path),
                         **cog_options(categorical, dtype))
    return dst_path
