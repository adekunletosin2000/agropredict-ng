import json
import logging
import os
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

APP_ROOT = Path(os.environ.get("AGROPREDICT_ROOT", "."))
METRICS_PATH = APP_ROOT / os.environ.get("AGROPREDICT_METRICS", "artifacts/metrics.json")
SHAP_PATH = APP_ROOT / os.environ.get("AGROPREDICT_SHAP", "artifacts/shap_summary.json")
REGIONS_PATH = APP_ROOT / os.environ.get("AGROPREDICT_REGIONS", "data/cache/nigeria_adm1.geojson")
WEATHER_PATH = APP_ROOT / os.environ.get("AGROPREDICT_WEATHER", "data/cache/nigeria_weather.json")
WEB_DIST = APP_ROOT / os.environ.get("AGROPREDICT_WEB_DIST", "web/dist")

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
logger = logging.getLogger("agropredict")
app = FastAPI(
    title="AgroPredict-NG API",
    description=(
        "Evidence-backed Nigerian crop-yield evaluation. National FAOSTAT labels do not "
        "support state-level yield predictions."
    ),
    version="0.1.0",
)
origins = [
    origin.strip()
    for origin in os.environ.get(
        "CORS_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173",
    ).split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


class SimulateRequest(BaseModel):
    region_id: str = Field(min_length=2)
    crop: Literal["maize", "sorghum", "cassava"]
    rainfall_change_pct: float | None = Field(default=None, ge=-100, le=500)
    ndvi_change_pct: float | None = Field(default=None, ge=-100, le=500)


@app.get("/health")
def health() -> dict[str, str]:
    ready = METRICS_PATH.exists()
    return {
        "status": "ok",
        "evaluation_artifacts": "available" if ready else "not_created",
    }


@app.get("/regions")
def regions(response: Response) -> dict:
    if not REGIONS_PATH.exists():
        raise HTTPException(
            status_code=503,
            detail=(
                "Boundary cache is unavailable. No region geometries are fabricated; "
                "provide a verified Nigeria ADM1 GeoJSON cache."
            ),
        )
    try:
        payload = json.loads(REGIONS_PATH.read_text(encoding="utf-8"))
        metadata_path = REGIONS_PATH.with_suffix(".metadata.json")
        if metadata_path.exists():
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            response.headers["X-Data-Source"] = metadata.get("source", "unknown")
            response.headers["X-Data-License"] = metadata.get("license", "unknown")
            response.headers["X-Data-Status"] = metadata.get("data_status", "unknown")
            response.headers["X-Last-Fetched"] = metadata.get("last_fetched_at", "unknown")
        return payload
    except (OSError, json.JSONDecodeError) as exc:
        logger.exception("Could not read validated region boundary cache")
        raise HTTPException(status_code=500, detail="Region boundary cache is invalid") from exc


@app.get("/weather")
def weather() -> dict:
    if not WEATHER_PATH.exists():
        raise HTTPException(
            status_code=503,
            detail="No observed weather cache yet. Fetch verified boundaries and Open-Meteo data.",
        )
    try:
        return json.loads(WEATHER_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.exception("Could not read weather cache")
        raise HTTPException(status_code=500, detail="Weather cache is invalid") from exc


def _load_metrics() -> dict:
    if not METRICS_PATH.exists():
        raise HTTPException(
            status_code=503,
            detail="No evaluation artifacts yet. Fetch public data and run temporal CV.",
        )
    try:
        return json.loads(METRICS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.exception("Could not read evaluation artifacts")
        raise HTTPException(status_code=500, detail="Evaluation artifact is invalid") from exc


@app.get("/metrics")
def metrics() -> dict:
    return _load_metrics()


@app.get("/shap")
def shap_summary() -> dict:
    if not SHAP_PATH.exists():
        raise HTTPException(
            status_code=503,
            detail="No feature-attribution artifact yet. Run temporal CV training.",
        )
    try:
        return json.loads(SHAP_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.exception("Could not read feature-attribution artifact")
        raise HTTPException(
            status_code=500, detail="Feature-attribution artifact is invalid"
        ) from exc


@app.get("/predictions")
def predictions(
    crop: Literal["maize", "sorghum", "cassava"] = "maize",
    year: int = Query(ge=1961, le=2100),
    risk: Literal["all", "drought", "flood"] = "all",
    region_id: str | None = Query(default=None, min_length=2, max_length=64),
) -> dict:
    if risk != "all":
        raise HTTPException(
            status_code=422,
            detail="No calibrated crop-risk filter is available; use risk=all.",
        )
    result = _load_metrics()
    matches = [
        row for row in result["predictions"]
        if row["crop"] == crop
        and row["year"] == year
        and (region_id is None or row["region_id"] == region_id)
    ]
    if not matches:
        raise HTTPException(
            status_code=404,
            detail="No out-of-fold prediction exists for this crop/year/region. The API does not extrapolate to untested rows.",
        )
    if len(matches) > 1:
        raise HTTPException(
            status_code=422,
            detail=(
                "This crop/year has multiple evaluated regions; specify region_id "
                "to select one."
            ),
        )
    prediction = matches[0]
    return {
        **prediction,
        "prediction_interval_90_mt_ha": prediction.get("prediction_interval_90_mt_ha"),
        "risk_tier": None,
        "risk_filter": risk,
        "risk_note": "No calibrated subnational climate-risk label is available.",
        "top_drivers": ["calendar year (the sole model feature)"],
        "data_status": result["data_status"],
        "geographic_resolution": (
            "Nigeria national" if prediction["region_id"] == "NGA" else "input region_id"
        ),
    }


@app.post("/simulate")
def simulate(request: SimulateRequest) -> dict:
    del request
    raise HTTPException(
        status_code=501,
        detail=(
            "What-if simulation is not scientifically supported by the current "
            "national yield-only model. Regional weather/vegetation training data is required."
        ),
    )


def _mount_frontend(application: FastAPI, dist_path: Path) -> bool:
    if not dist_path.is_dir():
        logger.warning("Vite build directory is unavailable at %s; serving API only", dist_path)
        return False
    application.mount(
        "/",
        StaticFiles(directory=str(dist_path), html=True),
        name="frontend",
    )
    logger.info("Serving Vite frontend from %s", dist_path)
    return True


_mount_frontend(app, WEB_DIST)
