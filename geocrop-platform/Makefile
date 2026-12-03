SHELL := /bin/bash
PY := .venv/bin/python
COMPOSE := docker compose

.PHONY: help venv data up down logs migrate seed reset test benchmark web-dev ps

help: ## Show targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-11s %s\n", $$1, $$2}'

venv: ## Host Python env for tools/ and tests
	python3 -m venv .venv && $(PY) -m pip install -q numpy rasterio shapely pyproj pyyaml \
	  pyshp mapbox-vector-tile mercantile pmtiles pytest

data: ## Check that the AOI 1 inputs and the trained models are in ./data
	./scripts/check_data.sh

up: ## Build and start the whole stack
	$(COMPOSE) up -d --build

ps: ## Service status
	$(COMPOSE) ps

down: ## Stop the stack (data volumes are kept)
	$(COMPOSE) down

logs: ## Follow logs
	$(COMPOSE) logs -f --tail=100

seed: ## Load AOI 1 and run the models on it
	$(COMPOSE) exec api python -m app.cli.seed_demo

reset: ## Re-seed the demo AOI from scratch
	$(COMPOSE) exec api python -m app.cli.seed_demo --reset

test: ## Backend tests (registry + flexibility test)
	cd backend && ../$(PY) -m pytest tests -q

benchmark: ## Tile latency and size vs the old 43 MB GeoJSON
	$(PY) tools/benchmark_tiles.py

web-dev: ## Frontend dev server on :5173 (talks to the stack on :8080)
	cd web && npm install && npm run dev
