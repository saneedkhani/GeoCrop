"""build_composite_stac.py - build the monthly Sentinel-2 composite GeoTIFF the GeoCrop model needs, for any area and year.

Free data: Earth Search STAC (https://earth-search.aws.element84.com/v1, collection sentinel-2-l2a), no login.
Steps (identical to the training dataset notebook): scenes with < MAX_CLOUD % cloud per month -> scene classification layer keeps classes
4,5,6,7 -> reflectance = DN x 0.0001 (minus 0.1 only if the scene DN really carries the +1000 processing offset) -> monthly MEDIAN
of the valid observations -> NDVI -> int16 GeoTIFF (reflectance x 10000, nodata -32768), 7 months x 11 bands = 77 bands.

CLI:
  python build_composite_stac.py --bbox WEST SOUTH EAST NORTH --year 2022 --out comp.tif             (metric UTM grid chosen from the bbox, 30 m)
  python build_composite_stac.py --template existing_grid.tif --year 2022 --out comp.tif             (use the grid of another raster)
"""
import argparse
import calendar
import math
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import rasterio
from rasterio.crs import CRS
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds

STAC_URL, COLLECTION = "https://earth-search.aws.element84.com/v1", "sentinel-2-l2a"
BANDS = {"blue": "B02", "green": "B03", "red": "B04", "rededge1": "B05", "rededge2": "B06", "rededge3": "B07", "nir": "B08", "nir08": "B8A", "swir16": "B11", "swir22": "B12"}
SCL_VALID = (4, 5, 6, 7)
MONTHS = [4, 5, 6, 7, 8, 9, 10]
GDAL_ENV = dict(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", AWS_NO_SIGN_REQUEST="YES", GDAL_HTTP_MAX_RETRY="5", GDAL_HTTP_RETRY_DELAY="2", CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif,.TIF", GDAL_HTTP_MULTIPLEX="YES")


def make_grid(bbox, res=30.0):
    """bbox = (west, south, east, north) in WGS84 -> grid dict on the UTM zone of the bbox centre."""
    west, south, east, north = bbox; lon0, lat0 = (west + east) / 2, (south + north) / 2
    crs = CRS.from_epsg((32600 if lat0 >= 0 else 32700) + int((lon0 + 180) // 6) + 1)
    l, b, r, t = transform_bounds("EPSG:4326", crs, west, south, east, north)
    l, t = math.floor(l / res) * res, math.ceil(t / res) * res; width, height = int(math.ceil((r - l) / res)), int(math.ceil((t - b) / res))
    return dict(crs=crs, transform=from_origin(l, t, res, res), width=width, height=height, bounds=(l, t - height * res, l + width * res, t))


def grid_from_raster(path):
    with rasterio.open(path) as s: return dict(crs=s.crs, transform=s.transform, width=s.width, height=s.height, bounds=s.bounds)


def search_items(bbox, start, end, max_cloud):
    import pystac_client
    client = pystac_client.Client.open(STAC_URL)
    for _ in range(3):
        try: return list(client.search(collections=[COLLECTION], bbox=list(bbox), datetime=f"{start}/{end}", query={"eo:cloud_cover": {"lt": max_cloud}}, max_items=2000).items())
        except Exception as e: print("   search failed:", str(e)[:100]); time.sleep(10)
    raise RuntimeError("STAC search failed")


def dn_offset(blue_dn, valid):
    """+1000 DN processing offset present? (the STAC metadata is not reliable, so check the data)"""
    v = blue_dn[valid & (blue_dn > 0)]
    return 0.0 if v.size < 50 else (0.1 if np.percentile(v, 1) > 800 else 0.0)


def read_on_grid(href, grid, resampling):
    with rasterio.open(href) as src:
        with WarpedVRT(src, crs=grid["crs"], transform=grid["transform"], width=grid["width"], height=grid["height"], resampling=resampling, nodata=0) as vrt:
            return vrt.read(1)


def read_scene(item, grid):
    scl = read_on_grid(item.assets["scl"].href, grid, Resampling.nearest); valid = np.isin(scl, SCL_VALID)
    if not valid.any(): return None
    out = np.full((len(BANDS), grid["height"], grid["width"]), np.nan, np.float32); offset = None
    for i, key in enumerate(BANDS):
        dn = read_on_grid(item.assets[key].href, grid, Resampling.average)
        if offset is None: offset = dn_offset(dn, valid)                  # blue is the first band
        refl = dn.astype(np.float32) * 1e-4 - offset; refl[(dn == 0) | ~valid] = np.nan; out[i] = np.clip(refl, 0, 1.5)
    return out


def monthly_composite(items, grid, workers):
    def safe(it):
        for attempt in range(3):
            try: return read_scene(it, grid)
            except Exception as e:
                if attempt == 2: print(f"      skipped {it.id}: {str(e)[:80]}")
                time.sleep(3)
        return None
    with ThreadPoolExecutor(workers) as ex: scenes = [s for s in ex.map(safe, items) if s is not None]
    if not scenes: return None, 0
    stack = np.stack(scenes); comp = np.empty(stack.shape[1:], np.float32)
    for b in range(stack.shape[1]):
        with np.errstate(all="ignore"): comp[b] = np.nanmedian(stack[:, b], axis=0)
    return comp, len(scenes)


def build_composite(grid, year, out, months=MONTHS, max_cloud=30.0, workers=8):
    """Write the 77-band composite GeoTIFF for `grid` and return per-month scene counts."""
    bbox = transform_bounds(grid["crs"], "EPSG:4326", *grid["bounds"]); H, W = grid["height"], grid["width"]
    arr = np.full((len(months) * 11, H, W), -32768, np.int16); names, counts = [], {}
    with rasterio.Env(**GDAL_ENV):
        for mi, m in enumerate(months):
            t0 = time.time(); last = calendar.monthrange(year, m)[1]
            items = search_items(bbox, f"{year}-{m:02d}-01T00:00:00Z", f"{year}-{m:02d}-{last}T23:59:59Z", max_cloud)
            comp, used = monthly_composite(items, grid, workers) if items else (None, 0); counts[m] = used
            print(f"   month {m:02d}: {len(items):>2} scenes found, {used:>2} used | {time.time() - t0:.0f}s", flush=True)
            for bi, bn in enumerate(BANDS.values()):
                names.append(f"m{m:02d}_{bn}")
                if comp is not None: arr[mi * 11 + bi] = np.where(np.isfinite(comp[bi]), np.clip(comp[bi] * 10000, -32000, 32000), -32768).astype(np.int16)
            names.append(f"m{m:02d}_NDVI")
            if comp is not None:
                red, nir = comp[list(BANDS.values()).index("B04")], comp[list(BANDS.values()).index("B08")]; nd = (nir - red) / (nir + red + 1e-6)
                arr[mi * 11 + 10] = np.where(np.isfinite(nd), nd * 10000, -32768).astype(np.int16)
    with rasterio.open(out, "w", driver="GTiff", height=H, width=W, count=arr.shape[0], dtype="int16", crs=grid["crs"], transform=grid["transform"], nodata=-32768, compress="deflate", predictor=2, tiled=True) as dst:
        dst.write(arr)
        for i, n in enumerate(names, 1): dst.set_band_description(i, n)
    print("wrote", out, f"({W}x{H} px, {arr.shape[0]} bands)")
    return counts


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Build the monthly Sentinel-2 composite GeoTIFF (7 months x 11 bands) for the GeoCrop model")
    g = ap.add_mutually_exclusive_group(required=True); g.add_argument("--bbox", nargs=4, type=float, metavar=("W", "S", "E", "N")); g.add_argument("--template")
    ap.add_argument("--year", type=int, required=True); ap.add_argument("--out", required=True); ap.add_argument("--res", type=float, default=30.0)
    ap.add_argument("--max-cloud", type=float, default=30.0); ap.add_argument("--workers", type=int, default=8)
    a = ap.parse_args(); grid = make_grid(a.bbox, a.res) if a.bbox else grid_from_raster(a.template)
    build_composite(grid, a.year, a.out, MONTHS, a.max_cloud, a.workers)
