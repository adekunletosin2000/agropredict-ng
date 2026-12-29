# AgroPredict-NG — Submission Summary

**Status:** Portfolio / post-deadline prototype. The December 28, 2026 Festivity With Data deadline has passed; no organizer extension is known. No public deployment has been made.

## Architecture

```mermaid
flowchart LR
  FAO[FAOSTAT API] --> YIELD[Verified yield ingestion]
  OWID[OWID public crop-yield CSVs] --> YIELD
  CSV[Optional data/raw/yields.csv] --> YIELD
  YIELD --> CACHE[Provenance-tagged yield cache]
  GB[geoBoundaries ADM1] --> WEATHER[Weather ingestion]
  OM[Open-Meteo Archive] --> WEATHER
  NASA[NASA POWER fallback] --> WEATHER
  WEATHER --> WX[Observed state climate cache]
  CACHE --> CV[Temporal CV / held-out-region CV when labels allow]
  CV --> METRICS[artifacts/metrics.json]
  CV --> SHAP[artifacts/shap_summary.json]
  METRICS --> API[FastAPI + static UI]
  SHAP --> API
  WX --> API
  API --> WEB[Single container · one Render PORT]
```

## Current reproducible run

Yield source: **Our World in Data Grapher, FAO-derived crop-yield datasets, Nigeria (`Alternative Public Data`)**, because the FAOSTAT endpoint returned HTTP 521 and the bulk archive returned HTTP 403. The source returned 64 annual observations per crop for 1961–2024. The run generated 180 out-of-fold predictions (60 per crop, test years 1965–2024) with `artifacts/metrics.json` and `artifacts/shap_summary.json`.

| Crop | Trend R² | Trend MAE (MT/ha) | Trend RMSE (MT/ha) | Training-mean R² | OOF rows |
|---|---:|---:|---:|---:|---:|
| Maize | 0.7042 | 0.1595 | 0.2073 | -0.1543 | 60 |
| Sorghum | 0.1926 | 0.1685 | 0.2173 | -0.1053 | 60 |
| Cassava | 0.0386 | 1.1758 | 1.6452 | -0.0289 | 60 |

These are real temporal holdout metrics for a year-only national baseline; they are not state-level yield estimates or agronomic forecasts. Six-state weather observations do not constitute crop-yield targets. With a local CSV containing multiple admin codes, the evaluator additionally excludes each test region from training in its future-year folds. With the current one-region yield panel, spatial validation is explicitly not applicable.

`shap_summary.json` uses exact closed-form linear SHAP for the single `year` feature. It is an explanation of the baseline trend model, not an explanation of climate impacts.

## Reproduce

From the repository root in PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m agropredict.data.fetch_faostat
python -m agropredict.data.fetch_regions
python -m agropredict.data.fetch_weather
python -m agropredict.ml.train
pytest
Set-Location web
npm ci
npm run build
```

The yield fetcher uses an intentional local CSV if present, otherwise FAOSTAT, Our World in Data fallback, then a validated cache. CSV fields and optional licensing metadata are described in [data/raw/README.md](./data/raw/README.md). Weather tries Open-Meteo then NASA POWER and finally the existing cache. Cache/status, URLs, license notes, and coverage are carried into lineage.

## Limitations and deployment

- Current yield labels are national Nigeria observations; no verified state/LGA yield or harvested-area series was available.
- The year-only linear trend is an intentionally simple benchmark; R² for cassava and sorghum show modest fit. Do not interpret these as prediction promises.
- Weather is observed state-level climate, not calibrated crop-risk or flood forecasts. No weather-conditioned yield model, fertilizer advice, or causal simulator is enabled.
- The attribution artifact covers only calendar year.
- Deployment is **not live**: no hosting account, credentials, or public URL were supplied. The root Dockerfile now builds the Vite app and serves its static files from FastAPI on the same runtime `PORT` (default 8000, one worker). `HEAD /` is covered by a test. Docker CLI was unavailable here, so the image itself was not built or run.
