# GeoCrop

[![CI/CD](https://github.com/saneedkhani/GeoCrop/actions/workflows/ci-cd.yml/badge.svg)](https://github.com/saneedkhani/GeoCrop/actions/workflows/ci-cd.yml)

**GeoCrop: Automated Crop Monitoring and Forecasting Toolkit** (FAST-NUCES Islamabad, FYP F26-155)

GeoCrop turns Sentinel-2 satellite imagery into crop intelligence: cropland, crop type, field regions
and (planned) yield, shown as fast, toggleable layers on a live web map.

**Team:** Huzaifa Bin Khalid, Saneed Ullah, Taha Bashir Awan
**Supervisor:** Mr. Muhammad Aadil Ur Rehman | **Co-supervisor:** Mr. Obaid Ur Rehman (Institute of Space Technology)

## What is in this repository

| Folder | What it is | Status |
|---|---|---|
| [`geocrop-platform/`](geocrop-platform/) | **Base architecture with implementation**: React + MapLibre, FastAPI, TiTiler (COG tiles), PMTiles, PostGIS, Celery + Redis, MinIO, Nginx, Docker Compose | Current |
| [`geocrop/`](geocrop/) | Proposal-stage **Django + Leaflet prototype** | Kept for reference |

The platform replaces the prototype. The prototype sent one 43.3 MB GeoJSON file (101,435 polygons)
for a single area; the platform sends only the map tiles in view.

## Why the platform is faster (AOI 1, crop-type layer)

| Measure | Prototype | Platform |
|---|---|---|
| Data for one screen | 43.3 MB | **337 KB** (24 tiles) |
| Cold tile (median / p95) | n/a (JSON parse alone 1,021 ms) | **47 ms / 54 ms** |
| Cached tile | n/a | **1 ms** |
| Upload to map | preview only, no model run | **57 s** |
| Stored result | 43.3 MB GeoJSON | 222 KB GeoTIFF |

## Parallel computing and efficiency

Measured on a 4-core laptop, full AOI 1 run (cropland + crop type + NDVI):

| Measure | Before | After |
|---|---|---|
| One full run | 57-63 s | **37.5-38 s** (1.6x) |
| Two runs at once | 101 s | **74.5 s** |
| First view of a new result | 484 ms | **7 ms** (tiles pre-generated in parallel) |
| Image preparation (one-pass COG, ZSTD) | 20.1 s | **7.1 s** |

Techniques: parallel block inference (worker threads over image blocks), task parallelism between independent models,
parallel tile prewarming, a multi-process tile server and Celery workers that scale out to more machines. Results for
every step: [`docs/performance-optimization/`](geocrop-platform/docs/performance-optimization/).

## Architecture in one picture

```
Browser (React + MapLibre GL)
        |
      Nginx  -- serves the app, proxies /api, caches /tiles
     /     \
FastAPI    TiTiler  (COG -> PNG tiles)
   |  \        |
PostGIS  Redis/Celery workers --> MinIO (COG, PMTiles, uploads)
```

Full description: [`geocrop-platform/docs/ARCHITECTURE.md`](geocrop-platform/docs/ARCHITECTURE.md).

## Quick start

Requirements: Docker with Compose, and the `data/` folder from the team (see below).

```bash
cd geocrop-platform
cp .env.example .env
make data        # check that the inputs and models are in ./data
make up          # build and start all services
make seed        # load AOI 1, run both models, build field regions (~2 min)
```

Open **http://localhost:8080** (API docs at `/api/docs`).

Daily use: `make up` / `make down`. Other targets: `make ps`, `make logs`, `make test`, `make benchmark`.

### Data and model files are not in git

The satellite imagery, CDL labels and trained models are not in git. Get the `geocrop-platform/data/` folder
(about 0.2 GB) from the team; `make data` lists anything missing.

The platform accepts one kind of image: the **77-band monthly Sentinel-2 composite** (April to October x 11 values).

## Plug in a new model

Copy `geocrop-platform/backend/model_registry/builtin/example_ndvi`, edit the manifest, write
`run()`, and restart `api` and `worker`. The API, database and interface need no changes. See
[`docs/ADDING_A_MODEL.md`](geocrop-platform/docs/ADDING_A_MODEL.md).

## Documentation

| Document | Location |
|---|---|
| FYP-1 mid report (LaTeX + PDF) | [`geocrop-platform/docs/fyp1-mid-report/`](geocrop-platform/docs/fyp1-mid-report/) |
| Design artifacts and design evolution | [`geocrop-platform/docs/design-artifacts/`](geocrop-platform/docs/design-artifacts/) |
| Architecture vs. prototype comparison | [`geocrop-platform/docs/architecture-comparison/`](geocrop-platform/docs/architecture-comparison/) |
| Revised evaluation metrics | [`geocrop-platform/docs/evaluation-metrics/`](geocrop-platform/docs/evaluation-metrics/) |
| Benchmark | [`geocrop-platform/docs/benchmark.md`](geocrop-platform/docs/benchmark.md) |
| Status, upgrade path, demo script | [`geocrop-platform/docs/`](geocrop-platform/docs/) |

## Cropland model

The cropland model is a class-weighted **LSTM** (Gajardo 2023 / Kerner 2020), selected from 18 model variants.
It reads a 77-band monthly Sentinel-2 composite (April to October, 10 bands + NDVI per month) and scored a mean
balanced accuracy of **0.865** on US areas it had never seen (leave-one-area-out over 8 areas). The model file is
98 KB and runs on CPU.
Comparison on AOI 1: [`docs/cropland-model-comparison/`](geocrop-platform/docs/cropland-model-comparison/).

Build the 77-band input for any area with `geocrop-platform/tools/build_composite_stac.py` (free Earth Search data), then upload it in
Analyze Imagery.

## Crop-type model

The crop-type model is **InceptionTime** (158,050 parameters, 0.67 MB, CPU), from
[CroptypeModel](https://github.com/saneedkhani/CroptypeModel): the lightest model statistically tied with the best (TempCNN).
It reads the same 77-band composite as the cropland model and predicts 33 crops plus "Other crops", only where the
cropland model says cropland.

| Test | Accuracy | Macro-F1 |
|---|---|---|
| New fields in the 8 training areas (Test A) | 85.2% | 0.691 |
| Areas never seen (Test B, mean) | 60.1% | 0.333 |
| AOI 1 against CDL 2022, 14 classes (AOI 1 is inside the training area) | 81.1% | 0.750 |

The earlier Random Forest (now removed) scored 26.1% on the same 2022 file. Report and maps:
[`docs/croptype-model-comparison/`](geocrop-platform/docs/croptype-model-comparison/).

Before this, eleven crop-type models were compared on two US areas (AOI 1 eastern Washington, AOI 2 North Dakota) with a
spatial block split; a LightGBM pipeline reached 76.1% and 92.2% (see the mid report).

## Roadmap

1. **Iteration 1 (done):** base architecture, benchmark, crop-type model evaluation.
2. **Iteration 2:** integrate the LightGBM pipeline, CDL confidence rule, cross-area test, multi-image upload, usability study.
3. **Iteration 3 (FYP-2):** field-boundary model and yield model.
4. **Iteration 4 (FYP-2):** end-to-end evaluation, hardening, deployment.

## Prototype (`geocrop/`)

```bash
cd geocrop
pip install -r requirements.txt
python manage.py runserver
```

## Data sources

Sentinel-2 (ESA / Copernicus), USDA Cropland Data Layer, USDA NASS statistics.

## CI/CD

Every push and pull request to `Development` or `main` runs [`.github/workflows/ci-cd.yml`](.github/workflows/ci-cd.yml):

| Stage | What runs |
|---|---|
| Web app | `npm ci`, TypeScript type check and production build |
| Backend tests | `pytest` in the backend image: model registry, input checks (77 bands), parallel block processing, and the real LSTM and InceptionTime models end to end |
| End to end | the whole Docker stack is started; health, models and web app are checked, a 77-band test image is uploaded and analysed to new map layers, and a 7-band image must be rejected (`geocrop-platform/tools/ci_smoke.py`) |
| CD (main only) | the tested images (backend, tiles, web) are published to GitHub Container Registry, ready to deploy |
