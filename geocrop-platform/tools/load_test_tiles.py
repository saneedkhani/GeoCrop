"""Tile load test: many simultaneous users requesting map tiles.

    python3 tools/load_test_tiles.py --users 1 4 16 32 [--cached]

Each request asks for a real AOI 1 crop-type tile. Without --cached, a unique query string makes Nginx miss its
cache, so TiTiler renders every tile (the worst case). With --cached the same tiles come from the Nginx cache.
Reports tiles per second and median / p95 latency for each number of simultaneous users.
"""
import argparse
import json
import math
import statistics
import time
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor

BASE = "http://localhost:8080"


def tiles_for(layer, z):
    w, s, e, n = layer["bounds"]
    x0, x1 = (int((lon + 180) / 360 * 2 ** z) for lon in (w, e))
    y0, y1 = (int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * 2 ** z) for lat in (n, s))
    return [(z, x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--users", type=int, nargs="+", default=[1, 4, 16, 32])
    ap.add_argument("--requests", type=int, default=160)
    ap.add_argument("--cached", action="store_true")
    ap.add_argument("--label", default="")
    a = ap.parse_args()
    layers = json.load(urllib.request.urlopen(BASE + "/api/v1/layers"))
    aoi = [x["id"] for x in json.load(urllib.request.urlopen(BASE + "/api/v1/aois")) if x["name"].startswith("AOI 1:")][0]
    layer = [l for l in layers if l["aoi_id"] == aoi and l["kind"] == "croptype"][-1]
    tiles = tiles_for(layer, 13) + tiles_for(layer, 12)
    url = lambda t: (layer["tile_url"] if layer["tile_url"].startswith("http") else BASE + layer["tile_url"]) \
        .replace("{z}", str(t[0])).replace("{x}", str(t[1])).replace("{y}", str(t[2]))

    def get(t):
        u = url(t) + ("" if a.cached else f"?nocache={uuid.uuid4().hex}")
        s = time.perf_counter()
        with urllib.request.urlopen(u, timeout=60) as r:
            r.read()
        return (time.perf_counter() - s) * 1000

    out = []
    for users in a.users:
        work = [tiles[i % len(tiles)] for i in range(a.requests)]
        s = time.perf_counter()
        with ThreadPoolExecutor(users) as pool:
            lat = sorted(pool.map(get, work))
        dt = time.perf_counter() - s
        row = {"label": a.label, "users": users, "cached": a.cached, "tiles_per_s": round(len(work) / dt, 1),
               "p50_ms": round(statistics.median(lat), 1), "p95_ms": round(lat[int(0.95 * (len(lat) - 1))], 1)}
        out.append(row)
        print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
