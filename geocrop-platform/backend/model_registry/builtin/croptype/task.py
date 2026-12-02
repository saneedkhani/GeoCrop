"""Crop type with InceptionTime (34 classes) from the 77-band monthly composite.

The model team's code (vendor/) is used unchanged: architecture, normalisation wrapper and month filling.
The weights are loaded with weights_only=True. This task adapts them to the platform: block-wise run, progress,
output codes 1..34 (position in classes.json + 1; 0 = not cropland / no data).
"""
import sys
from pathlib import Path

import numpy as np
import rasterio

from model_registry.base import ModelTask, RunContext, RunResult
from model_registry.raster_io import output_profile, windows

VENDOR = str(Path(__file__).parent / "vendor")
T, NB, NODATA, MIN_MONTHS = 7, 11, -32768, 6
_CACHE: dict[str, tuple] = {}


def load_model_safely(path: Path):
    """(network: (N, 77) -> class probabilities, class names)."""
    key = str(path)
    if key not in _CACHE:
        import torch
        if VENDOR not in sys.path:
            sys.path.append(VENDOR)
        from croptype_src.models import InferenceWrapper, build_model
        rec = torch.load(path, map_location="cpu", weights_only=True)
        net = build_model(rec["model_name"], int(rec["num_classes"]), rec["model_params"])
        net.load_state_dict(rec["model_state"])
        net = InferenceWrapper(net, rec["normaliser"]["mu"], rec["normaliser"]["sd"]).eval()
        _CACHE[key] = (net, list(rec["class_names"]))
    return _CACHE[key]


def predict_classes(net, x: np.ndarray, batch: int = 20000) -> tuple[np.ndarray, np.ndarray]:
    """(class position, confidence) for features (N, 77), reflectance 0-1, month by month."""
    import torch
    idx, conf = [], []
    with torch.inference_mode():
        for s in range(0, len(x), batch):
            c, i = net(torch.from_numpy(x[s:s + batch])).max(1)
            idx.append(i.numpy())
            conf.append(c.numpy())
    return np.concatenate(idx), np.concatenate(conf)


def block_features(block: np.ndarray, keep: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """block (77, h, w), keep (h, w) -> (features (n, 77), mask (h*w,) of usable pixels)."""
    if VENDOR not in sys.path:
        sys.path.append(VENDOR)
    from predict_croptype import fill_months
    x = np.where(np.isfinite(block), block, NODATA).reshape(T, NB, -1)
    ok = (x != NODATA).all(1)
    use = (ok.sum(0) >= MIN_MONTHS) & keep.reshape(-1)
    f = np.transpose(x[:, :, use], (2, 0, 1)).astype(np.float32) / 10000.0
    return fill_months(f, ok[:, use].T).reshape(-1, T * NB), use


class CropTypeInceptionTask(ModelTask):
    def validate(self, ctx: RunContext) -> list[str]:
        problems = []
        if not (ctx.artifact_dir / self.manifest["artifact"]).exists():
            problems.append(f"Trained model file {self.manifest['artifact']} is missing from the model folder.")
        if "cropland" not in ctx.upstream:
            problems.append("Crop type needs the cropland layer from the same run.")
        with rasterio.open(ctx.image_path) as src:
            if src.count != T * NB:
                problems.append(f"Image has {src.count} bands; this crop-type model needs the 77-band monthly composite "
                                "(April-October x 11 values).")
        return problems

    def run(self, ctx: RunContext) -> RunResult:
        net, names = load_model_safely(ctx.artifact_dir / self.manifest["artifact"])
        out_path = ctx.out_dir / "croptype.tif"
        counts = np.zeros(len(names) + 1, dtype="int64")
        conf_sum = 0.0
        with rasterio.open(ctx.image_path) as src, rasterio.open(ctx.upstream["cropland"]) as crop:
            wins = list(windows(src))
            with rasterio.open(out_path, "w", **output_profile(src, "uint8", 0)) as dst:
                for i, w in enumerate(wins):
                    out = np.zeros(int(w.height) * int(w.width), dtype="uint8")
                    keep = crop.read(1, window=w) == 1
                    if keep.any():
                        feat, use = block_features(src.read(window=w).astype("float32"), keep)
                        if len(feat):
                            cls, conf = predict_classes(net, feat)
                            out[use] = cls + 1
                            conf_sum += float(conf.sum())
                    counts += np.bincount(out, minlength=len(counts))
                    dst.write(out.reshape(int(w.height), int(w.width)), 1, window=w)
                    ctx.progress((i + 1) / len(wins), f"Classifying crops, block {i + 1} of {len(wins)}")
        n = int(counts[1:].sum())
        # Only classes that occur get a legend entry, so a map does not list 34 crops for a small area.
        class_names = {i + 1: nm for i, nm in enumerate(names) if counts[i + 1] > 0} or {1: names[0]}
        return RunResult(files={"croptype": out_path}, class_names=class_names,
                         metrics={"pixels_by_class": {class_names[c]: int(counts[c]) for c in class_names},
                                  "mean_confidence": round(conf_sum / n, 4) if n else None})
