"""GeoCrop crop-type model package: load the model and predict CDL crop codes for pixels.

    from croptype_model import load_model
    m = load_model()                                     # CPU by default; load_model("cuda") on a GPU
    codes, confidence = m.predict(X, cropland_prob=p)    # X (N, 77) = 7 months x 11 values, month-major
Pixels with cropland probability < 0.35 get code 0 (ignored). codes: CDL crop code, 9999 = other crops.
Only numpy and torch are needed (the model is a frozen TorchScript file; model/model_export.pt + croptype_src/ are the
unfrozen fallback).
"""
import json
import os
import sys

import numpy as np
import torch

HERE = os.path.dirname(os.path.abspath(__file__))
FEATURES = ['B02_m04', 'B03_m04', 'B04_m04', 'B05_m04', 'B06_m04', 'B07_m04', 'B08_m04', 'B8A_m04', 'B11_m04', 'B12_m04', 'NDVI_m04', 'B02_m05', 'B03_m05', 'B04_m05', 'B05_m05', 'B06_m05', 'B07_m05', 'B08_m05', 'B8A_m05', 'B11_m05', 'B12_m05', 'NDVI_m05', 'B02_m06', 'B03_m06', 'B04_m06', 'B05_m06', 'B06_m06', 'B07_m06', 'B08_m06', 'B8A_m06', 'B11_m06', 'B12_m06', 'NDVI_m06', 'B02_m07', 'B03_m07', 'B04_m07', 'B05_m07', 'B06_m07', 'B07_m07', 'B08_m07', 'B8A_m07', 'B11_m07', 'B12_m07', 'NDVI_m07', 'B02_m08', 'B03_m08', 'B04_m08', 'B05_m08', 'B06_m08', 'B07_m08', 'B08_m08', 'B8A_m08', 'B11_m08', 'B12_m08', 'NDVI_m08', 'B02_m09', 'B03_m09', 'B04_m09', 'B05_m09', 'B06_m09', 'B07_m09', 'B08_m09', 'B8A_m09', 'B11_m09', 'B12_m09', 'NDVI_m09', 'B02_m10', 'B03_m10', 'B04_m10', 'B05_m10', 'B06_m10', 'B07_m10', 'B08_m10', 'B8A_m10', 'B11_m10', 'B12_m10', 'NDVI_m10']
T, NB = 7, 11
CROPLAND_THRESHOLD = 0.35


class CropTypeModel:
    def __init__(self, device="cpu"):
        self.device = torch.device(device)
        frozen = os.path.join(HERE, "model", "model_frozen.pt")
        if os.path.exists(frozen) and self.device.type == "cpu":    # frozen TorchScript = CPU format; GPU -> unfrozen
            extra = {"croptype_meta.json": ""}
            self.ts = torch.jit.load(frozen, map_location=self.device, _extra_files=extra)
            self.meta = json.loads(extra["croptype_meta.json"])
            self._fwd = self.ts
        else:                                                    # fallback: unfrozen export + bundled architecture code
            sys.path.insert(0, HERE)
            from croptype_src.models import InferenceWrapper, build_model
            rec = torch.load(os.path.join(HERE, "model", "model_export.pt"), map_location="cpu", weights_only=True)
            net = build_model(rec["model_name"], int(rec["num_classes"]), rec["model_params"])
            net.load_state_dict(rec["model_state"])
            self._fwd = InferenceWrapper(net, rec["normaliser"]["mu"], rec["normaliser"]["sd"]).to(self.device).eval()
            self.meta = {k: rec[k] for k in ("model_name", "class_codes", "class_names", "num_classes")}
        self.codes = np.asarray(self.meta["class_codes"], np.int64)
        self.names = list(self.meta["class_names"])

    @torch.no_grad()
    def predict_proba(self, X, batch=20000):
        X = np.asarray(X, np.float32)
        if X.ndim != 2 or X.shape[1] != T * NB:
            raise ValueError(f"expected (N, {T * NB}) features, got {X.shape}")
        if not np.isfinite(X).all():
            raise ValueError("non-finite features")
        out = [self._fwd(torch.from_numpy(X[s:s + batch]).to(self.device)).float().cpu() for s in range(0, len(X), batch)]
        return (torch.cat(out) if out else torch.zeros(0, len(self.names))).numpy()

    def predict(self, X, cropland_prob=None, cropland_threshold=CROPLAND_THRESHOLD, batch=20000):
        X = np.asarray(X, np.float32)
        if cropland_prob is None:
            keep = np.ones(len(X), bool)
        else:
            p = np.asarray(cropland_prob, np.float32)
            keep = np.isfinite(p) & (p >= 0) & (p >= cropland_threshold)
        codes = np.zeros(len(X), np.int64)
        conf = np.full(len(X), np.nan, np.float32)
        if keep.any():
            P = self.predict_proba(X[keep], batch)
            i = P.argmax(1)
            codes[keep], conf[keep] = self.codes[i], P[np.arange(len(P)), i]
        return codes, conf


def load_model(device="cpu"):
    return CropTypeModel(device)
