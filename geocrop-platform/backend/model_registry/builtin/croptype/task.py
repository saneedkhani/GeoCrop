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
from model_registry import parallel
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


def predict_classes(net, x: np.ndarray, batch: int | None = None) -> tuple[np.ndarray, np.ndarray]:
    """(class position, confidence) for features (N, 77), reflectance 0-1, month by month."""
    import torch
    batch = batch or parallel.BATCH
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
        parallel.configure_torch()
        net, names = load_model_safely(ctx.artifact_dir / self.manifest["artifact"])
        out_path = ctx.out_dir / "croptype.tif"
        counts = np.zeros(len(names) + 1, dtype="int64")
        conf_sum = 0.0
        shared = parallel.FEATURES.has_image(ctx.image_path)    # features already prepared by cropland
        with rasterio.open(ctx.image_path) as src:
            wins, prof = list(windows(src)), output_profile(src, "uint8", 0)
        with rasterio.open(ctx.upstream["cropland"]) as crop:
            keeps = {parallel.FeatureCache.key(w): crop.read(1, window=w) == 1 for w in wins}

        def compute(w, block):
            keep = keeps[parallel.FeatureCache.key(w)]
            out = np.zeros(int(w.height) * int(w.width), dtype="uint8")
            if not keep.any():
                return out, 0.0
            cached = parallel.FEATURES.get(ctx.image_path, w)
            if cached is not None:
                feat_all, use_all = cached
                sel = keep.reshape(-1)[use_all]                 # cropland pixels among the usable ones
                feat, use = feat_all[sel], use_all & keep.reshape(-1)
            else:
                if block is None:
                    with rasterio.open(ctx.image_path) as src:
                        block = src.read(window=w)
                feat, use = block_features(block.astype("float32"), keep)
            if not len(feat):
                return out, 0.0
            cls, conf = predict_classes(net, feat)
            out[use] = cls + 1
            return out, float(conf.sum())

        with rasterio.open(out_path, "w", **prof) as dst:
            def write(w, result):
                nonlocal counts, conf_sum
                out, s = result
                counts += np.bincount(out, minlength=len(counts))
                conf_sum += s
                dst.write(out.reshape(int(w.height), int(w.width)), 1, window=w)
            parallel.map_blocks(ctx.image_path, wins, compute, write,
                                lambda f, i, n: ctx.progress(f, f"Classifying crops, block {i} of {n}"), read=not shared)
        parallel.FEATURES.clear()
        n = int(counts[1:].sum())
        # Only classes that occur get a legend entry, so a map does not list 34 crops for a small area.
        class_names = {i + 1: nm for i, nm in enumerate(names) if counts[i + 1] > 0} or {1: names[0]}
        return RunResult(files={"croptype": out_path}, class_names=class_names,
                         metrics={"pixels_by_class": {class_names[c]: int(counts[c]) for c in class_names},
                                  "mean_confidence": round(conf_sum / n, 4) if n else None})
