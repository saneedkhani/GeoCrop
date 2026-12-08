"""Tests of the integrated models and the parallel block processing (run in CI on every push).

- input checks: images that are not the 77-band monthly composite are rejected with a readable reason
- the parallel block runner gives exactly the same result as reading the blocks one after another
- the real cropland (LSTM) and crop-type (InceptionTime) models run end to end on a synthetic composite
  (skipped when the trained model files are not available)
"""
import os
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from model_registry import parallel
from model_registry.base import RunContext
from model_registry.raster_io import windows
from model_registry.registry import Registry

BUILTIN = Path(__file__).resolve().parents[1] / "model_registry" / "builtin"
ARTIFACTS = Path(os.environ.get("MODEL_ARTIFACT_DIR") or Path(__file__).resolve().parents[2] / "data" / "models")
HAVE_MODELS = (ARTIFACTS / "cropland_lstm" / "model.pt").exists() and \
    (ARTIFACTS / "croptype_inceptiontime" / "model_export.pt").exists()
NODATA = -32768


def _write(path: Path, data: np.ndarray, dtype: str, nodata=None) -> None:
    bands, h, w = data.shape
    with rasterio.open(path, "w", driver="GTiff", width=w, height=h, count=bands, dtype=dtype, nodata=nodata,
                       crs="EPSG:5070", transform=from_origin(-1_805_235, 2_920_665, 30, 30)) as dst:
        dst.write(data.astype(dtype))


def _composite(path: Path, size: int = 96, seed: int = 1) -> None:
    """A synthetic 77-band composite in the real layout: 7 months x (10 reflectances x 10000, NDVI x 10000), int16."""
    rng = np.random.default_rng(seed)
    bands = []
    for _ in range(7):
        refl = rng.uniform(0.02, 0.45, size=(10, size, size)).astype("float32")
        red, nir = refl[2], refl[6]
        ndvi = (nir - red) / (nir + red + 1e-6)
        bands += [*(refl * 10000), ndvi * 10000]
    _write(path, np.stack(bands), "int16", NODATA)


def _ctx(reg, key, image, out_dir, upstream=None, artifact_dir=ARTIFACTS):
    out_dir.mkdir(exist_ok=True)
    return RunContext(run_id="test", image_path=str(image), upstream=upstream or {}, out_dir=out_dir,
                      artifact_dir=artifact_dir, manifest=reg.get(key).manifest)


def test_models_reject_images_without_77_bands(tmp_path):
    reg = Registry([BUILTIN])
    img = tmp_path / "seven_bands.tif"
    _write(img, np.ones((7, 32, 32)), "int16")
    for key in ("cropland", "croptype"):
        problems = reg.get(key).create().validate(_ctx(reg, key, img, tmp_path / key, {"cropland": "x"}))
        assert any("77" in p for p in problems), f"{key} accepted a 7-band image: {problems}"


def test_croptype_needs_the_cropland_layer(tmp_path):
    reg = Registry([BUILTIN])
    img = tmp_path / "comp.tif"
    _composite(img, size=16)
    problems = reg.get("croptype").create().validate(_ctx(reg, "croptype", img, tmp_path / "ct"))
    assert any("cropland" in p.lower() for p in problems)


def test_parallel_blocks_match_sequential_reading(tmp_path):
    """The parallel runner (threads + read-ahead) must give the same result, in the same block order."""
    img = tmp_path / "comp.tif"
    _composite(img, size=700, seed=3)            # 700 x 700 -> 4 blocks of up to 512 x 512
    with rasterio.open(img) as src:
        wins = list(windows(src))
        expected = [src.read(window=w).astype("int64").sum(axis=0) for w in wins]
    got = []
    parallel.map_blocks(str(img), wins, lambda w, block: block.astype("int64").sum(axis=0),
                        lambda w, result: got.append(result))
    assert len(got) == len(expected) == 4
    for a, b in zip(got, expected):
        assert np.array_equal(a, b)


@pytest.mark.skipif(not HAVE_MODELS, reason="trained model files not available")
def test_cropland_and_croptype_models_run_end_to_end(tmp_path):
    reg = Registry([BUILTIN])
    img = tmp_path / "comp.tif"
    _composite(img)

    cl_task = reg.get("cropland").create()
    cl_ctx = _ctx(reg, "cropland", img, tmp_path / "cropland")
    assert cl_task.validate(cl_ctx) == []
    cl = cl_task.run(cl_ctx)
    with rasterio.open(cl.files["cropland"]) as ds:
        cl_map = ds.read(1)
    assert cl_map.shape == (96, 96)
    assert set(np.unique(cl_map)) <= {0, 1, 2}               # 1 cropland, 2 non-cropland, 0 no data
    assert (cl_map > 0).all()                                 # every pixel has 7 clean months, so all are classified

    ct_task = reg.get("croptype").create()
    ct_ctx = _ctx(reg, "croptype", img, tmp_path / "croptype", upstream={"cropland": str(cl.files["cropland"])})
    assert ct_task.validate(ct_ctx) == []
    ct = ct_task.run(ct_ctx)
    with rasterio.open(ct.files["croptype"]) as ds:
        ct_map = ds.read(1)
    assert ct_map.max() <= 34                                  # 34 crop classes
    assert ((ct_map > 0) == (cl_map == 1)).all()               # crop type exactly on the cropland pixels
