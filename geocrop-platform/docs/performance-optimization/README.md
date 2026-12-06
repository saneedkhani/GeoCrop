# Parallel computing and efficiency: before and after

Machine: Intel Core i5-1135G7 (4 cores, 8 threads), 15 GB RAM, on battery in performance mode. Input: AOI 1,
77-band monthly composite (1,331 x 1,238 pixels). Because laptop speed varied over time, model steps were measured
as A/B runs (old and new alternating, fresh process each, 2 repeats). Raw numbers: the `*.jsonl` files here.

## Per step

| # | Technique | Kind | Measure | Before | After | Change |
|---|---|---|---|---|---|---|
| 2 | Reproject and write the COG in one pass; ZSTD + predictor | Efficiency, multi-threaded compression | Image preparation | 20.1 s, 282 MB | **7.1 s, 230 MB** | **2.8x faster, 18% smaller** |
| 3 | Inference batches of 2,000 pixels (was 20,000-50,000) | Cache efficiency | Cropland / crop type | 12.0 s / 41.9 s | 7.1 s / 35.1 s | 1.7x / 1.2x |
| 4 | 4 parallel workers x 1 PyTorch thread over image blocks | Data parallelism (shared memory) | Cropland / crop type | 7.1 s / 35.1 s | 7.8 s / 27.5 s | crop type 1.3x; cropland no gain |
| 5 | Reader thread loads the next blocks while workers compute | Pipeline parallelism | Cropland / crop type | 7.8 s / 27.5 s | 7.8 s / 27.7 s | no measurable gain (reading takes about 2 s) |
| 7 | Crop type reuses the features prepared for cropland | Avoid duplicate work | Crop type | 27.7 s | 27.0 s | -0.7 s |
| 3-7 | All model steps together | | **Cropland / crop type** | **12.0 s / 41.9 s** | **7.9 s / 27.0 s** | **1.5x / 1.55x** |
| 6 | Independent models run at the same time (NDVI next to cropland) | Task parallelism | Extra time for NDVI in a job | about 4.7 s (in sequence) | **2.3 s** | about half hidden |
| 8 | PyTorch threads x workers matched to the cores; 2 jobs share them | Thread budgeting | **2 jobs at once** (wall time) | 101.0 s | **74.5 s** | **1.36x** |
| 9 | After each run, the worker requests zoom 8-13 tiles in parallel through Nginx | Embarrassingly parallel prefetch | **First view of a new result** (24 tiles) | 484 ms (all rendered) | **7 ms** (all cached) | **69x**; costs about 16 s of background work (948 tiles) |
| 10 | Tile server: 4 processes (was 2), 512 MB GDAL cache, HTTP/2 multiplexing, merged range reads | Multi-process | Uncached tiles, 16 users | 80.9 tiles/s, p95 574 ms | 90.5 tiles/s, p95 372 ms | +12%, p95 -35% |
| | | | Uncached tiles, 32 users | 73.6 tiles/s, p95 820 ms | 103.4 tiles/s, p95 535 ms | **+40%**, p95 -35% |
| 11 | Second worker container (`docker compose up --scale worker=2`) | Distributed workers via the Celery queue | 4 jobs at once | 166 s | 158 s | about equal on one 4-core laptop; gains need more machines |

Cached tiles (Nginx) stay at about 3 ms each (over 4,000 tiles/s with 16 users).

## New file upload (live system, what the demo does)

AOI 1 77-band composite (180 MB) uploaded through the API used by the Analyze pop-up, cropland + crop type selected.
Three runs per version, old (commit `aa98cd9` with its tile settings) and new alternating, laptop on the charger,
Performance power profile. Range, median in brackets. Raw data: `upload_e2e.jsonl`; script: `tools/benchmark_upload.py`.

| Step | Before | After | Change |
|---|---|---|---|
| Upload the file to storage | 0.4-0.6 s | 0.4 s | same |
| Validate, convert to COG, start models | 21.4-25.3 (23.0) s | 8.9-10.5 (9.4) s | 2.4x |
| Cropland (LSTM) | 12.1-13.3 (12.2) s | 7.9-10.1 (8.2) s | 1.5x |
| Crop type (InceptionTime) | 41.0-46.2 (43.2) s | 26.6-31.4 (26.6) s | 1.6x |
| **Upload to results on the map** | **77.5-83.3 (79.3) s** | **44.4-52.9 (44.6) s** | **1.8x faster** |
| Two uploads at once | 117.2 s | 88.8 s | 1.32x |
| First view of the new result (24 tiles, 25 s after the job) | 580-708 (629) ms | 7 ms | about 90x |
| Stored image | 282 MB | 230 MB | -18% |

On battery the firmware holds the CPU at about 2.0 GHz and the same upload took 81-87 s on the new version.

Re-analysing an image already in GeoCrop (no conversion step; cropland + crop type + NDVI): 57.4-62.6 s before,
37.5-38.0 s after; two at once 101.0 s before, 74.5 s after (`e2e.jsonl`).

## Why not more?

Thread scaling for crop type: 1 thread 23.8 s, 2 threads 14.8 s (1.6x), 4 threads 10.6 s (2.2x), 8 threads 11.9 s.
The laptop has 4 physical cores, so speed-up stops near 4 (Amdahl's law: the rest is serial reading, writing and
publishing). On a server with more cores, `GEOCROP_INFER_WORKERS` and extra worker machines (step 11) scale further.

## Settings

| Variable | Default | Step |
|---|---|---|
| `GEOCROP_INFER_BATCH` | 2000 | 3 |
| `GEOCROP_INFER_WORKERS` | physical cores | 4 |
| `GEOCROP_PIPELINE` | 1 | 5 |
| `GEOCROP_SHARE_FEATURES` | 1 | 7 |
| `GEOCROP_PARALLEL_MODELS` | 2 | 6 |
| `GEOCROP_CONCURRENT_JOBS` / `WORKER_CONCURRENCY` | 2 | 8 |
| `GEOCROP_PREWARM_TILES`, `GEOCROP_PREWARM_THREADS` | 1, 8 | 9 |
| `TILES_WORKERS`, `TILES_GDAL_CACHEMAX` | 4, 512 | 10 |

Reproduce: `tools/benchmark_pipeline.py` (stages), `tools/benchmark_upload.py` (new file upload), `tools/load_test_tiles.py` (tiles).
