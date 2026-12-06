"""New file upload benchmark: one real upload like the Analyze pop-up (cropland + crop type), then the first view
of the new crop-type layer. Usage: python tools/benchmark_upload.py data/raw/aoi1_composite_2022.tif <label> <n_at_once>"""
import json, math, subprocess, sys, time, urllib.request as u
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
B = "http://localhost:8080"; A = B + "/api/v1"
def c(m, url, b=None, d=None, h=None):
    r = u.Request(url, method=m, data=d if d is not None else (json.dumps(b).encode() if b is not None else None),
                  headers=h or {"Content-Type": "application/json"})
    t = u.urlopen(r, timeout=600).read(); return json.loads(t) if t else None
def psql(q):
    return subprocess.run(["docker", "compose", "exec", "-T", "postgres", "psql", "-U", "geocrop", "-d", "geocrop", "-At", "-F", "|", "-c", q],
                          capture_output=True, text=True, cwd="/home/huzaifa/Downloads/geocrop-platform").stdout.strip()
def one(path, label, tag):
    data = open(path, "rb").read()
    t0 = time.time()
    up = c("POST", A + "/uploads", {"filename": "aoi1_composite_2022.tif", "size_bytes": len(data)})
    c("PUT", up["upload_url"], d=data, h={"Content-Type": "image/tiff"})
    upload_s = time.time() - t0
    j = c("POST", A + f"/uploads/{up['id']}/complete", {"model_keys": ["cropland", "croptype"], "location": f"Benchmark {tag}", "capture_date": None})
    while (s := c("GET", A + "/jobs/" + j["id"]))["status"] not in ("done", "failed"): time.sleep(0.25)
    seen_done = time.time()
    rows = psql(f"""select extract(epoch from j.finished_at-j.created_at),
      (select string_agg(m.key||'='||round(extract(epoch from r.finished_at-r.started_at)::numeric,2),',') from model_run r join model m on m.id=r.model_id
        where r.source_image_id=(select id from source_image where upload_id=j.upload_id limit 1)),
      (select extract(epoch from min(r.started_at)-j.created_at) from model_run r where r.source_image_id=(select id from source_image where upload_id=j.upload_id limit 1))
      from job j where j.id='{j['id']}'""")
    total, models, to_models = rows.split("|")
    return {"label": label, "status": s["status"], "error": s["error"], "job": j["id"], "upload_s": round(upload_s, 1),
            "processing_s": round(float(total), 1), "before_models_s": round(float(to_models), 1),
            "models": {k: float(v) for k, v in (x.split("=") for x in models.split(","))}, "aoi": None, "done_at": seen_done}
def first_view(job_id, wait):
    time.sleep(wait)
    aoi = psql(f"select aoi_id from source_image where upload_id=(select upload_id from job where id='{job_id}')")
    L = [x for x in c("GET", A + "/layers") if x["aoi_id"] == aoi and x["kind"] == "croptype"]
    l = L[-1]; w, s, e, n = l["bounds"]; z = 13
    cx = int(((w + e) / 2 + 180) / 360 * 2**z); cy = int((1 - math.asinh(math.tan(math.radians((s + n) / 2))) / math.pi) / 2 * 2**z)
    tiles = [(x, y) for x in range(cx - 3, cx + 3) for y in range(cy - 2, cy + 2)]
    url = lambda t: (l["tile_url"] if l["tile_url"].startswith("http") else B + l["tile_url"]).replace("{z}", str(z)).replace("{x}", str(t[0])).replace("{y}", str(t[1]))
    def get(t):
        r = u.urlopen(url(t)); r.read(); return r.headers.get("X-Cache-Status", "?")
    t0 = time.perf_counter()
    with ThreadPoolExecutor(8) as p: st = list(p.map(get, tiles))
    return round((time.perf_counter() - t0) * 1000), {k: st.count(k) for k in set(st)}
if __name__ == "__main__":
    path, label, n = sys.argv[1], sys.argv[2], int(sys.argv[3])
    t0 = time.time()
    with ThreadPoolExecutor(n) as p: res = list(p.map(lambda i: one(path, label, f"{label} #{i}"), range(n)))
    wall = round(time.time() - t0, 1)
    out = {"label": label, "n": n, "wall_s": wall, "runs": res, "ts": datetime.now().isoformat(timespec="seconds")}
    if n == 1 and res[0]["status"] == "done":
        out["first_view_ms"], out["first_view_cache"] = first_view(res[0]["job"], 25)
    print(json.dumps(out), flush=True)
