"""Fetch observed Open-Meteo daily weather and derive transparent state rainfall anomalies."""

import json
import math
import os
from calendar import monthrange
from datetime import date, datetime, timezone
from pathlib import Path

import httpx
from shapely.geometry import shape

BOUNDARIES = Path(os.environ.get("AGROPREDICT_REGIONS", "data/cache/nigeria_adm1.geojson"))
OUTPUT = Path(os.environ.get("AGROPREDICT_WEATHER", "data/cache/nigeria_weather.json"))
API_URL = "https://archive-api.open-meteo.com/v1/archive"
NASA_POWER_URL = "https://power.larc.nasa.gov/api/temporal/monthly/point"
START_DATE = os.environ.get("AGROPREDICT_WEATHER_START", "2015-01-01")


def _annual_observations(payload: dict) -> dict[int, dict[str, float]]:
    daily = payload.get("daily")
    if not isinstance(daily, dict):
        raise ValueError("Open-Meteo response lacks daily observations")
    days = daily.get("time")
    precipitation = daily.get("precipitation_sum")
    temperatures = daily.get("temperature_2m_mean")
    if not isinstance(days, list) or not isinstance(precipitation, list) or not isinstance(temperatures, list):
        raise ValueError("Open-Meteo response lacks dates, rainfall, or temperature arrays")
    if len(days) != len(precipitation) or len(days) != len(temperatures):
        raise ValueError("Open-Meteo daily dates and climate values do not align")
    totals: dict[int, dict[str, float]] = {}
    for day, amount, temperature in zip(days, precipitation, temperatures):
        year = int(str(day)[:4])
        annual = totals.setdefault(year, {"precipitation_mm": 0.0, "temperature_sum_c": 0.0, "temperature_days": 0.0})
        if amount is not None:
            annual["precipitation_mm"] += float(amount)
        if temperature is not None:
            annual["temperature_sum_c"] += float(temperature)
            annual["temperature_days"] += 1
    for annual in totals.values():
        if annual["temperature_days"]:
            annual["temperature_mean_c"] = annual["temperature_sum_c"] / annual["temperature_days"]
        else:
            annual["temperature_mean_c"] = math.nan
    if not totals:
        raise ValueError("Open-Meteo returned no daily observations")
    return totals


def _feature_summary(feature: dict, annual: dict[int, dict[str, float]]) -> dict:
    precipitation_by_year = {
        year: values["precipitation_mm"] for year, values in annual.items()
    }
    values = list(precipitation_by_year.values())
    mean = sum(values) / len(values)
    variance = sum((value - mean) ** 2 for value in values) / (len(values) - 1) if len(values) > 1 else 0
    std = math.sqrt(variance)
    latest_year = max(precipitation_by_year)
    latest = precipitation_by_year[latest_year]
    anomaly = (latest - mean) / std if std > 0 else None
    if anomaly is None:
        tier = "Insufficient Baseline"
    elif anomaly <= -1:
        tier = "Drought Watch"
    elif anomaly >= 1:
        tier = "Wet Watch"
    else:
        tier = "Typical Range"
    properties = feature["properties"]
    return {
        "admin_code": properties["admin_code"],
        "region": properties["shapeName"],
        "annual_precipitation_mm": {
            str(year): round(value, 2) for year, value in sorted(precipitation_by_year.items())
        },
        "annual_mean_temperature_c": {
            str(year): round(values["temperature_mean_c"], 2)
            for year, values in sorted(annual.items())
            if math.isfinite(values["temperature_mean_c"])
        },
        "latest_year": latest_year,
        "latest_annual_precipitation_mm": round(latest, 2),
        "historical_mean_mm": round(mean, 2),
        "rainfall_anomaly_z": round(anomaly, 3) if anomaly is not None else None,
        "rainfall_tier": tier,
        "threshold_rule": "annual precipitation z-score <= -1 / >= +1; not a flood forecast",
    }


def _annual_from_nasa_power(payload: dict) -> dict[int, dict[str, float]]:
    properties = payload.get("properties", {})
    parameters = properties.get("parameter", {})
    if not isinstance(parameters, dict):
        raise ValueError("NASA POWER response lacks parameter data")
    precipitation = parameters.get("PRECTOTCORR")
    temperatures = parameters.get("T2M")
    parameter_info = payload.get("parameters", {})
    if not isinstance(precipitation, dict) or not isinstance(temperatures, dict):
        raise ValueError("NASA POWER response lacks precipitation or temperature")
    if parameter_info.get("PRECTOTCORR", {}).get("units") != "mm/day":
        raise ValueError("NASA POWER precipitation unit must be mm/day")
    if parameter_info.get("T2M", {}).get("units") != "C":
        raise ValueError("NASA POWER temperature unit must be C")

    annual: dict[int, dict[str, float]] = {}
    for month_key, precipitation_rate in precipitation.items():
        if len(month_key) != 6 or not month_key.isdigit():
            continue
        year, month = int(month_key[:4]), int(month_key[4:])
        if not 1 <= month <= 12 or precipitation_rate is None:
            continue
        rainfall_rate = float(precipitation_rate)
        temperature = temperatures.get(month_key)
        if rainfall_rate < 0 or temperature is None or float(temperature) < -900:
            continue
        days = monthrange(year, month)[1]
        row = annual.setdefault(
            year,
            {
                "precipitation_mm": 0.0,
                "temperature_sum_c": 0.0,
                "temperature_days": 0.0,
            },
        )
        row["precipitation_mm"] += rainfall_rate * days
        row["temperature_sum_c"] += float(temperature) * days
        row["temperature_days"] += days

    for row in annual.values():
        row["temperature_mean_c"] = row["temperature_sum_c"] / row["temperature_days"]
    if not annual:
        raise ValueError("NASA POWER returned no valid monthly climate observations")
    return annual


def _load_boundaries(boundaries_path: Path) -> dict:
    if not boundaries_path.exists():
        raise FileNotFoundError("Run `python -m agropredict.data.fetch_regions` first.")
    boundaries = json.loads(boundaries_path.read_text(encoding="utf-8"))
    if not boundaries.get("features"):
        raise ValueError("Boundary file contains no regions")
    return boundaries


def _fetch_open_meteo(boundaries: dict, http: httpx.Client) -> dict:
    end_date = date(date.today().year - 1, 12, 31).isoformat()
    results = []
    for feature in boundaries["features"]:
        centroid = shape(feature["geometry"]).centroid
        response = http.get(
            API_URL,
            params={
                "latitude": centroid.y,
                "longitude": centroid.x,
                "start_date": START_DATE,
                "end_date": end_date,
                "daily": "precipitation_sum,temperature_2m_mean",
                "timezone": "UTC",
            },
        )
        response.raise_for_status()
        results.append(_feature_summary(feature, _annual_observations(response.json())))
    years = [
        year
        for item in results
        for year in item["annual_precipitation_mm"]
    ]
    return {
        "lineage": {
            "source": "Open-Meteo Historical Weather API (ERA5 reanalysis)",
            "url": API_URL,
            "license": "CC BY 4.0 (Open-Meteo data attribution)",
            "coverage_start": min(years),
            "coverage_end": max(years),
            "last_fetched_at": datetime.now(timezone.utc).isoformat(),
            "data_status": "Live Data",
        },
        "features": results,
    }


def _fetch_nasa_power(boundaries: dict, http: httpx.Client) -> dict:
    end_year = date.today().year - 1
    results = []
    years = []
    for feature in boundaries["features"]:
        centroid = shape(feature["geometry"]).centroid
        response = http.get(
            NASA_POWER_URL,
            params={
                "parameters": "PRECTOTCORR,T2M",
                "community": "AG",
                "longitude": centroid.x,
                "latitude": centroid.y,
                "start": START_DATE[:4],
                "end": str(end_year),
                "format": "JSON",
            },
        )
        response.raise_for_status()
        annual = _annual_from_nasa_power(response.json())
        years.extend(annual)
        results.append(_feature_summary(feature, annual))
    return {
        "lineage": {
            "source": "NASA POWER monthly point API",
            "url": NASA_POWER_URL,
            "license": "NASA POWER data; cite NASA POWER and review provider guidance",
            "coverage_start": min(years),
            "coverage_end": max(years),
            "last_fetched_at": datetime.now(timezone.utc).isoformat(),
            "data_status": "Alternative Public Data",
            "parameters": {
                "PRECTOTCORR": "mm/day monthly mean, converted to monthly total",
                "T2M": "monthly mean degrees Celsius",
            },
        },
        "features": results,
    }


def fetch_weather(
    boundaries_path: Path = BOUNDARIES,
    client: httpx.Client | None = None,
    cache_path: Path = OUTPUT,
) -> dict:
    boundaries = _load_boundaries(boundaries_path)
    owns_client = client is None
    http = client or httpx.Client(timeout=60.0, follow_redirects=True)
    failures: list[str] = []
    try:
        for fetch in (_fetch_open_meteo, _fetch_nasa_power):
            try:
                weather = fetch(boundaries, http)
                if failures:
                    weather["lineage"]["fallback_errors"] = failures
                return weather
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                failures.append(f"{fetch.__name__}: {type(exc).__name__}: {exc}")
        if cache_path.exists():
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            cached["lineage"]["data_status"] = "Cached Data"
            cached["lineage"]["fallback_errors"] = failures
            return cached
        raise RuntimeError("No public weather source was available. " + " | ".join(failures))
    finally:
        if owns_client:
            http.close()


def main() -> None:
    weather = fetch_weather()
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(weather, indent=2), encoding="utf-8")
    print(json.dumps({"status": weather["lineage"]["data_status"], "regions": len(weather["features"])}, indent=2))


if __name__ == "__main__":
    main()
