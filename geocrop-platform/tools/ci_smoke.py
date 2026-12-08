"""CI end-to-end check of the running stack (Python standard library only).

1. all services healthy   2. cropland and crop-type models registered   3. web app served
4. a 77-band composite is uploaded and analysed (cropland + crop type) to new map layers
5. a 7-band image is rejected with a readable reason
Usage: python tools/ci_smoke.py <folder with composite77.tif and sevenband.tif>
"""
import json
import secrets
import sys
import time
import urllib.request as u
from pathlib import Path

BASE = "http://localhost:8080"
API = BASE + "/api/v1"


def call(method, url, body=None, data=None, headers=None):
    req = u.Request(url, method=method, headers=headers or {"Content-Type": "application/json"},
                    data=data if data is not None else (json.dumps(body).encode() if body is not None else None))
    with u.urlopen(req, timeout=120) as r:
        raw = r.read()
        return json.loads(raw) if raw and r.headers.get_content_type() == "application/json" else raw


def check(ok, msg):
    print(("PASS  " if ok else "FAIL  ") + msg, flush=True)
    if not ok:
        sys.exit(1)


def wait_healthy(timeout=300):
    t0, last = time.time(), None
    while time.time() - t0 < timeout:
        try:
            last = call("GET", API + "/health")
            if last.get("status") == "ok":
                return last
        except Exception as e:  # services still starting
            last = str(e)
        time.sleep(3)
    print("last health response:", last)
    return None


def analyse(path, models):
    data = Path(path).read_bytes()
    up = call("POST", API + "/uploads", {"filename": Path(path).name, "size_bytes": len(data)})
    call("PUT", up["upload_url"], data=data, headers={"Content-Type": "image/tiff"})
    job = call("POST", API + f"/uploads/{up['id']}/complete", {"model_keys": models, "location": "CI", "capture_date": None})
    t0 = time.time()
    while (s := call("GET", API + f"/jobs/{job['id']}"))["status"] not in ("done", "failed"):
        if time.time() - t0 > 600:
            check(False, f"job {job['id']} did not finish within 10 minutes")
        time.sleep(1)
    return s, time.time() - t0


def main(folder):
    health = wait_healthy()
    check(health is not None, "all services healthy")
    models = {m["key"]: m for m in call("GET", API + "/models")["models"]}
    check(models.get("cropland", {}).get("status") == "ready" and models.get("croptype", {}).get("status") == "ready",
          "cropland (LSTM) and crop-type (InceptionTime) models registered and ready")
    check(b"<div id=\"root\"" in call("GET", BASE + "/", headers={}), "web app served by Nginx")

    # A fresh database has no guest account (normally created by the demo seed); create it like a user would.
    try:
        call("GET", API + "/layers")
    except u.HTTPError as e:
        if e.code != 401:
            raise
        pw = secrets.token_urlsafe(16)
        call("POST", API + "/auth/signup", {"email": "ci-guest@example.invalid", "username": "demo",
                                            "password": pw, "confirm_password": pw})
        print("info  guest account created for the test run")

    before = {l["id"] for l in call("GET", API + "/layers")}
    job, secs = analyse(Path(folder) / "composite77.tif", ["cropland", "croptype"])
    check(job["status"] == "done" and all(st["status"] == "done" for st in job["steps"]),
          f"77-band upload analysed end to end in {secs:.1f} s ({', '.join(st['name'] for st in job['steps'])})")
    new = [l for l in call("GET", API + "/layers") if l["id"] not in before]
    kinds = {l["kind"] for l in new}
    check({"cropland", "croptype"} <= kinds, f"new map layers published: {sorted(kinds)}")

    bad, _ = analyse(Path(folder) / "sevenband.tif", ["cropland", "croptype"])
    check(bad["status"] == "failed" and "77" in (bad.get("error") or ""), f"7-band image rejected: {bad.get('error')}")
    print("smoke test passed")


if __name__ == "__main__":
    main(sys.argv[1])
