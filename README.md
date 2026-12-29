# AgroPredict-NG

An evidence-first portfolio prototype for Nigeria crop-yield evaluation and regional climate observations. The **Festivity With Data deadline of December 28, 2026 has passed**; unless organizers announce an extension, this is a post-deadline portfolio submission, not an on-time entry.

## What is and is not implemented

- The yield pipeline tries FAOSTAT first, then Our World in Data Grapher's FAO-derived Nigeria maize, sorghum, and cassava yield CSVs. An intentional local CSV drop at `data/raw/yields.csv` takes precedence. Existing validated data is used only after live sources fail and is tagged `Cached Data`.
- The alternative Grapher series were verified live: 64 annual Nigeria rows per crop (1961–2024) at the time this run was prepared. They are national yield labels, not six-state yields.
- Model evaluation uses expanding year holdouts. If input labels include multiple regions, folds hold out a region as well as future year(s); with national-only data spatial holdout is explicitly unavailable. A year-only LinearRegression is compared with a training-mean baseline. Errors are reported per crop and per region; unlike-unit crop errors are not pooled.
- The six-state weather layer uses Open-Meteo ERA5 observations, with NASA POWER monthly data as a public-source fallback and the validated cache last. It displays observed precipitation/temperature—not crop yield.
- `artifacts/shap_summary.json` contains exact closed-form linear SHAP contributions for the one-feature year-only model; these are not weather-driver explanations.
- State yield forecasts, crop-risk alerts, fertilizer advice, and causal what-if estimates remain unavailable without verified subnational yield/area labels.

## Requirements

- Python 3.11+ (the Docker image uses Python 3.12)
- Node.js 22+ and npm (frontend development/build)
- Docker Desktop for the containerized run
- Internet access for the initial public-data fetch; no API key is required

## Reproduce from a clean checkout

PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m agropredict.data.fetch_faostat
python -m agropredict.data.fetch_regions
python -m agropredict.data.fetch_weather
python -m agropredict.ml.train
pytest
```

Yield source priority is: a present `data/raw/yields.csv`; live FAOSTAT API; live Our World in Data Grapher CSVs; then a validated JSON cache. The local CSV schema and optional provenance sidecar are documented in [data/raw/README.md](./data/raw/README.md). Local files without a sidecar are explicitly labeled with undeclared licensing. Each metrics artifact retains source, source URLs, license note, date coverage, fetch time, and source status.

Weather source priority is Open-Meteo Archive, NASA POWER monthly point data, then the existing validated cache. NASA POWER `PRECTOTCORR` monthly mean mm/day is multiplied by calendar days to report mm/month before annual aggregation.

This checkout currently uses the live OWID alternative because the FAOSTAT API returned 521 and its bulk archive returned 403. The training artifact is reproducible with the commands above; no manually-created sample labels are included. `make fetch` fetches yield data, `make train` writes both metric/attribution artifacts, and `make test` runs tests.

In a local run after generating the artifacts, `GET /metrics` returns HTTP 200; the artifact contains 180 out-of-fold rows (60 per crop, test years 1965–2024). Maize: R² 0.7042, MAE 0.1595, RMSE 0.2073 MT/ha; sorghum: R² 0.1926, MAE 0.1685, RMSE 0.2173 MT/ha; cassava: R² 0.0386, MAE 1.1758, RMSE 1.6452 MT/ha. Scores describe a national year-only trend model and are not state-level forecasts.

The current fetch run returned an HTTP 521 error from the FAOSTAT QCL API, then successfully fetched all three verified OWID Grapher series. The exact upstream failure is retained in the yield lineage's `source_details.fallback_errors`. The geoBoundaries ADM1 fetch and Open-Meteo archive fetch both succeeded live for the six configured states; weather coverage is 2015–2025. No sample observations or geometry were used.

## Run locally

API:

```powershell
uvicorn agropredict.api.main:app --reload
```

Frontend in another terminal:

```powershell
cd web
npm ci
npm run dev
```

Open `http://localhost:5173`; API docs: `http://localhost:8000/docs`.

## API

- `GET /health` — service and artifact availability
- `GET /regions` — cached six-state GeoJSON (503 if unavailable)
- `GET /weather` — observed annual weather summaries and rule-derived rainfall tier (503 if unavailable)
- `GET /metrics` — actual cross-validation metrics and OOF predictions (503 until trained)
- `GET /shap` — exact one-feature linear SHAP summary from the same CV folds
- `GET /predictions?crop=maize&year=2020&risk=all&region_id=NGA` — an existing out-of-fold prediction only; use `region_id` when the selected crop/year has multiple regions
- `POST /simulate` — returns 501 because the current national trend model cannot estimate causal weather shocks

`risk` is accepted for API compatibility; no calibrated crop risk score is currently available. Rainfall tiers are observation-based thresholds, where annual precipitation z-score `<= -1` is “Drought Watch” and `>= +1` is “Wet Watch”; they are not flood forecasts.

## Single-container Docker / Render

```powershell
docker build -t agropredict-ng .
docker run --rm -e PORT=8000 -p 8000:8000 agropredict-ng
```

The same container serves the Vite build and FastAPI on one port. The production frontend is built with `VITE_API_BASE_URL=""`, so requests use same-origin relative URLs; no reverse proxy or production CORS setup is required. `HEAD /` and `GET /` serve the built `index.html`; existing API routes and `/docs` are registered before the static catch-all.

Open `http://localhost:8000`. To verify the Render-style dynamic port locally:

```powershell
docker run --rm -e PORT=9000 -p 9000:9000 agropredict-ng
Invoke-WebRequest -Method Head http://localhost:9000/
Invoke-RestMethod http://localhost:9000/health
```

The image defaults to `PORT=8000` and `WEB_CONCURRENCY=1`; Render's runtime `PORT` overrides the default. Uvicorn runs as PID 1 via `exec`, so bind/startup failures are visible in container logs. The image explicitly requires and bundles the verified `data/cache/faostat_nigeria_yields.json`, `data/cache/nigeria_adm1.geojson`, its metadata sidecar, `data/cache/nigeria_weather.json`, `artifacts/metrics.json`, and `artifacts/shap_summary.json`. `.dockerignore` excludes local `data/raw/` drops and allowlists only these runtime cache/artifact files. These generated public-source outputs are allowlisted in `.gitignore` so they can be included in the Render build's source revision. Compose runs the same single service with local port 8000 by default: `docker compose up --build` (set `$env:PORT=9000` first to test a different port).

The Docker CLI is unavailable in the current development environment, so an image build and container-level port probe could not be run here. `npm run build`, API tests for `HEAD /`/`GET /`, and Compose YAML validation are used locally instead.

## Deployment

The public Render URL is [https://agropredict-ng.onrender.com](https://agropredict-ng.onrender.com). On December 29, 2026, the live frontend and `/health` returned HTTP 200, but `/metrics`, `/shap`, `/regions`, and `/weather` returned HTTP 503 because the deployed image did not contain those files. This checkout now contains the refreshed, verified build inputs listed above, but it does not itself update Render; redeploy the revision containing these files before claiming the live data endpoints are fixed. After deployment, verify `HEAD /`, `GET /`, `/health`, `/docs`, `/metrics`, `/shap`, `/regions`, and `/weather`. Render's runtime `PORT` is used with one worker. Persist `/app/data` and `/app/artifacts` only if the service will refresh data or train at runtime; the bundled files provide the initial read-only runtime data.

## Limitations

National annual yields are a weak basis for crop forecasting; the year-only trend baseline is intentionally transparent and not agronomically explanatory. With the current national-only labels, validation is temporal and does not establish performance on unseen states. The weather endpoint supplies complete calendar-year state-level observations and a simple rainfall anomaly rule, not calibrated drought/flood impacts. Time-ordered empirical intervals are omitted until sufficient prior out-of-fold errors exist; future coverage is not established. No subnational yield/harvested-area labels have been verified or joined. Exact SHAP is only for the year feature; no climate attribution, recommendation, or what-if claim is presented. Map tiles require an internet connection and are served by OpenStreetMap contributors.

## Licensing

FAOSTAT data is subject to FAOSTAT's terms of use; Our World in Data Grapher exports are CC BY 4.0 while underlying source terms may additionally apply; geoBoundaries gbOpen boundaries are CC BY 4.0; Open-Meteo requires CC BY 4.0 attribution; NASA POWER data should be cited under its provider guidance. Check current provider terms before redistribution or deployment.
