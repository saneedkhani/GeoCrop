"""Background jobs: ingest an upload, then run the requested models through the registry.

Every model output becomes a COG layer with statistics as soon as that model
finishes, so the map fills in progressively.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from geoalchemy2.shape import from_shape
from sqlalchemy import select

from app.db.models import Aoi, Job, Layer, Model, ModelRun, SourceImage, Upload
from app.db.session import SessionLocal
from app.services import rasters
from app.services.layers import MONTHLY_COMPOSITE_BANDS, publish_raster_layer, publish_source_image
from app.services.models_sync import artifact_dir, get_registry
from app.services.storage import get_storage
from app.workers.celery_app import celery_app
from model_registry.base import RunContext
from model_registry.parallel import FEATURES
from model_registry.colormaps import style_for_output
from model_registry.raster_io import to_cog
from model_registry.graph import PlanError


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _now():
    return datetime.now(timezone.utc)


def _set(db, job: Job, progress: float | None = None, message: str | None = None, step: str | None = None,
         step_status: str = "running", status: str | None = None, error: str | None = None) -> None:
    if progress is not None:
        job.progress = round(min(max(progress, 0.0), 1.0), 3)
    if message:
        job.message = message
    if step:
        steps = [dict(s) for s in (job.steps or [])]
        target = next((s for s in steps if s["name"] == step), None)
        if target is None:
            target = {"name": step}
            steps.append(target)
        target["status"] = step_status
        # Step timestamps (ISO, UTC) so the web app can show how long each step took.
        now = _now().isoformat()
        if step_status == "running":
            target.setdefault("started_at", now)
        elif step_status in ("done", "failed", "skipped"):
            target.setdefault("started_at", now)
            target["finished_at"] = now
        job.steps = steps
    if status:
        job.status = status
        if status in ("done", "failed"):
            job.finished_at = _now()
        if status == "failed":  # the step that was running when the job stopped has failed too
            now = _now().isoformat()
            job.steps = [{**st, "status": "failed", "finished_at": now} if st.get("status") == "running" else st
                         for st in (job.steps or [])]
    if error:
        job.error = error
    db.commit()


@celery_app.task(name="geocrop.ingest")
def ingest_upload(job_id: str, upload_id: str, model_keys: list[str], location: str | None = None,
                  capture_date: str | None = None) -> None:
    db = SessionLocal()
    job = db.get(Job, uuid.UUID(job_id))
    upload = db.get(Upload, uuid.UUID(upload_id))
    storage = get_storage()
    try:
        _set(db, job, 0.05, "Checking the image", "Validate image", status="running")
        with tempfile.TemporaryDirectory() as tmp:
            raw = storage.download(upload.storage_key, Path(tmp) / "original.tif")
            try:
                info = rasters.describe(str(raw))
            except Exception:
                raise ValueError("The file could not be read as a GeoTIFF. Upload a georeferenced .tif image.")
            if not info["crs"]:
                raise ValueError("The image has no coordinate reference system, so it cannot be placed on the map.")
            if info["band_count"] != MONTHLY_COMPOSITE_BANDS:
                raise ValueError(f"The image has {info['band_count']} bands. GeoCrop needs the 77-band monthly Sentinel-2 "
                                 "composite (April-October x 11 values). Build it with tools/build_composite_stac.py.")
            _set(db, job, 0.12, "Image is valid", "Validate image", "done")

            _set(db, job, 0.15, "Aligning to the model grid (EPSG:5070, 30 m)", "Convert to cloud-optimized GeoTIFF")
            cog = rasters.ingest_to_cog(str(raw), Path(tmp) / "image.cog.tif",
                                        keep_integer=info["band_count"] == MONTHLY_COMPOSITE_BANDS)
            footprint = rasters.footprint_wgs84(str(cog))
            aoi = Aoi(owner_id=upload.user_id, name=(location or "").strip() or f"Upload: {upload.filename}",
                      geom=from_shape(footprint, srid=4326))
            db.add(aoi)
            db.flush()
            _, source_key = publish_source_image(db, cog_path=cog, aoi_id=aoi.id, name=f"Image: {upload.filename}",
                                                 band_count=info["band_count"])
            src = SourceImage(aoi_id=aoi.id, upload_id=upload.id, kind="sentinel2_upload", captured_on=capture_date or None,
                              storage_key=source_key, bounds=from_shape(footprint, srid=4326),
                              crs_original=info["crs"], band_count=info["band_count"], resolution_m=30.0)
            db.add(src)
            upload.aoi_id, upload.status = aoi.id, "ingested"
            db.commit()
            _set(db, job, 0.25, "Image ready", "Convert to cloud-optimized GeoTIFF", "done")
        run_pipeline.delay(job_id, str(src.id), model_keys)
    except Exception as e:
        upload.status = "failed"
        _set(db, job, message="Ingest failed", status="failed", error=str(e) or traceback.format_exc(limit=1))
    finally:
        db.close()


@celery_app.task(name="geocrop.run_pipeline")
def run_pipeline(job_id: str, source_image_id: str, model_keys: list[str], start: float = 0.25) -> None:
    db = SessionLocal()
    job = db.get(Job, uuid.UUID(job_id))
    src = db.get(SourceImage, uuid.UUID(source_image_id))
    registry, storage = get_registry(), get_storage()
    try:
        try:
            order = registry.plan(model_keys)
        except PlanError as e:
            raise ValueError(str(e))
        _set(db, job, start, f"Running {len(order)} model(s): {', '.join(order)}", status="running")
        span = (1.0 - start) / max(len(order), 1)
        lock = threading.Lock()                      # one DB session: every DB write goes through this lock
        with tempfile.TemporaryDirectory() as tmp:
            image = storage.download(src.storage_key, Path(tmp) / "image.tif")
            upstream: dict[str, str] = {}

            def run_one(i: int, key: str, inputs: dict[str, str]) -> dict[str, str]:
                reg = registry.get(key)
                step = f"Run {reg.manifest['name']}"
                base = start + i * span
                with lock:
                    model_row = db.scalar(select(Model).where(Model.key == key))
                    run = ModelRun(aoi_id=src.aoi_id, model_id=model_row.id, source_image_id=src.id,
                                   status="running", started_at=_now(), params={"requested": model_keys})
                    db.add(run)
                    db.commit()
                    _set(db, job, base, f"Starting {reg.manifest['name']}", step)
                out_dir = Path(tmp) / key
                out_dir.mkdir()

                def progress(fraction: float, message: str, _base=base, _step=step):
                    with lock:
                        _set(db, job, _base + fraction * span * 0.8, message, _step)

                ctx = RunContext(run_id=str(run.id), image_path=str(image), upstream=dict(inputs),
                                 out_dir=out_dir, artifact_dir=artifact_dir(), manifest=reg.manifest,
                                 progress=progress)
                task = reg.create()
                problems = task.validate(ctx)
                if problems:
                    with lock:
                        run.status, run.error, run.finished_at = "failed", " ".join(problems), _now()
                        db.commit()
                    raise ValueError(f"{reg.manifest['name']}: {' '.join(problems)}")
                result = task.run(ctx)                 # the heavy part runs outside the lock
                with lock:
                    if result.status == "not_available":
                        run.status, run.error, run.finished_at = "not_available", result.message, _now()
                        _set(db, job, base + span, result.message, step, "skipped")
                        return {}
                    outputs = {o["kind"]: o for o in reg.manifest.get("outputs", [])}
                    for kind, path in result.files.items():
                        spec = outputs.get(kind, {"kind": kind})
                        style, legend = style_for_output(spec, result.class_names)
                        publish_raster_layer(db, local_path=path, kind=kind, group=spec.get("group", "Results"),
                                             name=f"{reg.manifest['name']}", aoi_id=src.aoi_id, run_id=run.id,
                                             style=style, legend=legend, categorical=bool(result.class_names),
                                             class_names=result.class_names)
                    run.metrics = {"run": result.metrics, "training": _training_metrics(reg.manifest)}
                    run.status, run.finished_at = "done", _now()
                    db.commit()
                    _set(db, job, base + span, f"{reg.manifest['name']} finished", step, "done")
                return {kind: str(path) for kind, path in result.files.items()}

            # Task parallelism (step 6): models whose inputs are ready run at the same time, in waves
            # (e.g. cropland and NDVI together, then crop type).
            remaining = list(order)
            with ThreadPoolExecutor(max(1, _env_int("GEOCROP_PARALLEL_MODELS", 2))) as pool:
                while remaining:
                    ready = [k for k in remaining
                             if all(r in upstream or r == "imagery" for r in registry.get(k).manifest.get("requires", []))
                             ] or remaining[:1]
                    futures = {pool.submit(run_one, order.index(k), k, dict(upstream)): k for k in ready}
                    for fut in futures:
                        upstream.update(fut.result())
                    remaining = [k for k in remaining if k not in ready]
        _set(db, job, 1.0, "All results are on the map", "Publish layers", "done", status="done")
        new_layers = [str(i) for i in db.scalars(select(Layer.id).where(Layer.run_id.in_(
            select(ModelRun.id).where(ModelRun.source_image_id == src.id, ModelRun.started_at >= job.created_at))))]
        if new_layers and _env_int("GEOCROP_PREWARM_TILES", 1):
            prewarm_tiles.delay(new_layers)
    except Exception as e:
        _set(db, job, message="Model run failed", status="failed", error=str(e))
    finally:
        FEATURES.clear()          # features shared between the models of this run
        db.close()


@celery_app.task(name="geocrop.prewarm_tiles")
def prewarm_tiles(layer_ids: list[str], zooms: tuple[int, int] = (8, 13), max_tiles: int = 2000) -> dict:
    """Request the common tiles of new layers in parallel through Nginx (step 9), so the first person who opens
    the map gets cached tiles (about 1 ms) instead of tiles rendered on demand (about 40-50 ms)."""
    import math
    import urllib.request
    from app.services.layers import layer_to_dict
    db = SessionLocal()
    urls = []
    try:
        for lid in layer_ids:
            layer = db.get(Layer, uuid.UUID(lid))
            if layer is None or layer.format != "cog":
                continue
            d = layer_to_dict(layer)
            w, s_, e, n = d["bounds"]
            for z in range(max(zooms[0], layer.min_zoom), min(zooms[1], 14) + 1):
                x0, x1 = (int((lon + 180) / 360 * 2 ** z) for lon in (w, e))
                y0, y1 = (int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * 2 ** z) for lat in (n, s_))
                urls += [d["tile_url"].replace("{z}", str(z)).replace("{x}", str(x)).replace("{y}", str(y))
                         for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]
    finally:
        db.close()
    # Tile URLs carry the public address (e.g. http://localhost:8080/tiles); inside Docker, Nginx is "web".
    from urllib.parse import urlsplit
    base = os.environ.get("PREWARM_BASE_URL", "http://web")
    urls = [base + urlsplit(u).path if u.startswith("http") else base + u for u in urls][:max_tiles]

    def fetch(url: str) -> int:
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                r.read()
                return r.status
        except Exception:
            return 0
    with ThreadPoolExecutor(_env_int("GEOCROP_PREWARM_THREADS", 8)) as pool:
        codes = list(pool.map(fetch, urls))
    return {"tiles": len(urls), "ok": sum(1 for c in codes if 200 <= c < 300)}


def _training_metrics(manifest: dict) -> dict:
    """Summary of stored held-out metrics for this model, if the training run saved them."""
    name = (manifest.get("training") or {}).get("metrics_file")
    if not name:
        return {}
    path = artifact_dir() / name
    if not path.exists():
        return {}
    m = json.loads(path.read_text())
    rep = m.get("report", {})
    out = {"accuracy": rep.get("accuracy"), "macro_f1": (rep.get("macro avg") or {}).get("f1-score"),
           "split": m.get("split"), "note": m.get("note")}
    return {k: v for k, v in out.items() if v is not None}
