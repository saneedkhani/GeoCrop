"""Load AOI 1 into PostGIS + object storage and run the current models on it.

Real data only: the 77-band monthly Sentinel-2 composite (April-October 2022), the USDA CDL reference, and the
cropland (LSTM) and crop-type (InceptionTime) results computed here by the same pipeline as an upload.

    python -m app.cli.seed_demo            # skip if already seeded
    python -m app.cli.seed_demo --reset    # remove AOI 1 and seed again
"""
import argparse
import sys
import tempfile
from pathlib import Path

import numpy as np
import rasterio
import shapefile
from geoalchemy2.shape import from_shape
from shapely.geometry import shape
from sqlalchemy import delete, select

from app.core.security import hash_password
from app.db.models import Aoi, Field, Job, Layer, ModelRun, SourceImage, User, ZonalStat
from app.db.session import SessionLocal
from app.services.cdl import CDL_NAMES
from app.services.fields import rebuild_fields
from app.services.layers import publish_raster_layer, publish_source_image
from app.services.models_sync import sync_models
from app.workers.tasks import run_pipeline
from model_registry.colormaps import categorical
from model_registry.raster_io import to_cog

DATA = Path("/data")
AOI_NAME = "AOI 1: Columbia Basin, Washington"
DEMO_USER = {"username": "demo", "email": "demo@geocrop.local", "password": "geocrop-demo"}


def need(path: Path) -> Path:
    if not path.exists():
        sys.exit(f"Missing {path}. See README: copy data/ from a teammate.")
    return path


def reset(db) -> None:
    aoi = db.scalar(select(Aoi).where(Aoi.name == AOI_NAME))
    if not aoi:
        return
    layer_ids = db.scalars(select(Layer.id).where(Layer.aoi_id == aoi.id)).all()
    db.execute(delete(ZonalStat).where(ZonalStat.layer_id.in_(layer_ids)))
    db.execute(delete(Layer).where(Layer.aoi_id == aoi.id))
    db.execute(delete(Field).where(Field.aoi_id == aoi.id))
    db.execute(delete(ModelRun).where(ModelRun.aoi_id == aoi.id))
    db.execute(delete(SourceImage).where(SourceImage.aoi_id == aoi.id))
    db.delete(aoi)
    db.commit()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true")
    args = ap.parse_args()
    db = SessionLocal()

    print("1/7 Registering models from the registry")
    errors = sync_models(db)
    for e in errors:
        print("   registry warning:", e)
    if args.reset:
        reset(db)
    if db.scalar(select(Aoi).where(Aoi.name == AOI_NAME)):
        print("Demo already seeded. Use --reset to seed again.")
        return

    print("2/7 Demo user")
    user = db.scalar(select(User).where(User.username == DEMO_USER["username"]))
    if not user:
        user = User(username=DEMO_USER["username"], email=DEMO_USER["email"], role="admin",
                    password_hash=hash_password(DEMO_USER["password"]))
        db.add(user)
        db.flush()

    print("3/7 AOI 1 boundary from the shapefile")
    shp = shapefile.Reader(str(need(DATA / "raw/Pl_usa_aoi1_wgs84.shp")))
    geom = shape(shp.shape(0).__geo_interface__)
    if geom.geom_type != "Polygon":
        geom = geom.envelope
    aoi = Aoi(owner_id=user.id, name=AOI_NAME, geom=from_shape(geom, srid=4326), is_public=True)
    db.add(aoi)
    db.flush()

    print("4/7 Monthly Sentinel-2 composite (77 bands) and CDL reference")
    with tempfile.TemporaryDirectory() as tmp:
        cog = to_cog(need(DATA / "raw/aoi1_composite_2022.tif"), Path(tmp) / "composite.cog.tif", categorical=False)
        layer, key = publish_source_image(db, cog_path=cog, aoi_id=aoi.id, band_count=77, is_public=True,
                                          name="Sentinel-2 monthly composite 2022 (July shown)")
    src = SourceImage(aoi_id=aoi.id, kind="sentinel2_monthly_2022", storage_key=key, bounds=layer.bounds,
                      crs_original="EPSG:5070", band_count=77, resolution_m=30.0, captured_on="2022 Apr-Oct")
    db.add(src)
    with rasterio.open(need(DATA / "raw/usa_cdl_aoi1.tif")) as d:
        codes = [int(c) for c in np.unique(d.read(1)) if c in CDL_NAMES]
    s, legend = categorical({c: CDL_NAMES[c] for c in codes})
    publish_raster_layer(db, local_path=DATA / "raw/usa_cdl_aoi1.tif", kind="reference_cdl",
                         name="USDA Cropland Data Layer 2022 (reference)", group="Reference", aoi_id=aoi.id,
                         run_id=None, style=s, legend=legend, categorical=True,
                         class_names={c: CDL_NAMES[c] for c in codes}, is_public=True)

    print("5/7 Running cropland and crop type (about a minute)")
    job = Job(kind="model_run", user_id=user.id, steps=[], message="Seeding AOI 1")
    db.add(job)
    db.commit()
    run_pipeline(str(job.id), str(src.id), ["cropland", "croptype"], 0.0)
    db.refresh(job)
    if job.status != "done":
        sys.exit(f"The models did not finish: {job.error}. Check data/models (see README).")

    print("6/7 Field regions (PMTiles) and field polygons in PostGIS")
    crop = db.scalar(select(Layer).where(Layer.aoi_id == aoi.id, Layer.kind == "croptype")
                     .order_by(Layer.created_at.desc()))
    print("   ", rebuild_fields(db, aoi, crop, is_public=True), "field regions")

    print("7/7 Commit")
    db.commit()
    print(f"Seeded. Sign in as '{DEMO_USER['username']}' / '{DEMO_USER['password']}'.")


if __name__ == "__main__":
    main()
