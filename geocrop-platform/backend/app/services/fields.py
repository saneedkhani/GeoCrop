"""Field regions: touching pixels of one predicted crop, published as PMTiles and stored in PostGIS.

They are derived from a crop-type layer (regions of one class, minimum size), not from a field-boundary model.
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from geoalchemy2.shape import from_shape, to_shape
from shapely.geometry import shape
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.db.models import Aoi, Field, Layer
from app.services.layers import publish_pmtiles_layer
from app.services.storage import get_storage
from app.services.vector_tiles import polygonize, write_pmtiles

MIN_PIXELS = 25


def rebuild_fields(db: Session, aoi: Aoi, crop: Layer, is_public: bool = False) -> int:
    """Build the field regions of `aoi` from crop-type layer `crop`. Replaces the AOI's earlier fields."""
    names = {int(e["code"]): e["label"] for e in crop.legend}
    with tempfile.TemporaryDirectory() as tmp:
        raster = get_storage().download(crop.storage_key, Path(tmp) / "croptype.tif")
        feats = polygonize(str(raster), names, min_pixels=MIN_PIXELS)
        tiles = Path(tmp) / "fields.pmtiles"
        write_pmtiles(feats, tiles)
        db.execute(delete(Field).where(Field.aoi_id == aoi.id))
        publish_pmtiles_layer(
            db, local_path=tiles, kind="boundary", name="Field regions", group="Boundaries", aoi_id=aoi.id,
            run_id=crop.run_id, bounds_polygon=to_shape(crop.bounds), is_public=is_public,
            style={"type": "vector", "source_layer": "fields", "color_by": "class_name",
                   "colors": {e["label"]: e["color"] for e in crop.legend}, "outline": "#ffffff"},
            legend=[{"label": f"Areas of one predicted crop, at least {MIN_PIXELS} pixels (about 2 ha). "
                              "Derived from the crop-type layer."}])
    n = 0
    for f in feats:
        g = shape(f["geometry"])
        if g.geom_type == "Polygon":
            db.add(Field(aoi_id=aoi.id, run_id=crop.run_id, geom=from_shape(g, srid=4326), attributes=f["properties"]))
            n += 1
    db.flush()
    return n
