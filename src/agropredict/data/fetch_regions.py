"""Download geoBoundaries Nigeria ADM1 geometry with a local cache fallback."""

import json
from datetime import datetime, timezone
from pathlib import Path

import httpx

API_URL = "https://www.geoboundaries.org/api/current/gbOpen/NGA/ADM1/"
DEFAULT_PATH = Path("data/cache/nigeria_adm1.geojson")
FOCUS_STATES = {"kaduna", "kano", "niger", "benue", "kogi", "bauchi"}


def _validate_geojson(payload: object) -> dict:
    if not isinstance(payload, dict) or payload.get("type") != "FeatureCollection":
        raise ValueError("Boundary source must be a GeoJSON FeatureCollection")
    features = payload.get("features")
    if not isinstance(features, list) or not features:
        raise ValueError("Boundary source has no features")
    selected = []
    for feature in features:
        props = feature.get("properties", {})
        name = str(props.get("shapeName", "")).strip()
        if name.casefold() not in FOCUS_STATES:
            continue
        code = props.get("shapeISO") or props.get("shapeID")
        geometry = feature.get("geometry")
        if not code or not isinstance(geometry, dict):
            raise ValueError(f"Boundary feature {name!r} lacks geometry or stable identifier")
        props["admin_code"] = str(code)
        selected.append(feature)
    if not selected:
        raise ValueError("Boundary source did not contain the six requested focus states")
    return {"type": "FeatureCollection", "features": selected}


def fetch_regions(
    path: Path = DEFAULT_PATH, client: httpx.Client | None = None
) -> tuple[dict, str]:
    owns_client = client is None
    http = client or httpx.Client(timeout=45.0, follow_redirects=True)
    try:
        response = http.get(API_URL)
        response.raise_for_status()
        api_payload = response.json()
        download_url = api_payload.get("gjDownloadURL")
        if not isinstance(download_url, str) or not download_url.startswith("https://"):
            raise ValueError("geoBoundaries response did not contain a secure GeoJSON URL")
        geo_response = http.get(download_url)
        geo_response.raise_for_status()
        return _validate_geojson(geo_response.json()), "Live Data"
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        if not path.exists():
            raise
        return _validate_geojson(json.loads(path.read_text(encoding="utf-8"))), "Cached/Sample Data"
    finally:
        if owns_client:
            http.close()


def main() -> None:
    path = DEFAULT_PATH
    payload, status = fetch_regions(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    metadata_path = path.with_suffix(".metadata.json")
    previous_metadata = (
        json.loads(metadata_path.read_text(encoding="utf-8"))
        if metadata_path.exists()
        else {}
    )
    lineage = {
        "source": "geoBoundaries, gbOpen Nigeria ADM1",
        "url": API_URL,
        "license": "CC BY 4.0 (geoBoundaries open boundaries)",
        "coverage_start": None,
        "coverage_end": None,
        "temporal_coverage": "not applicable; administrative boundaries",
        "last_fetched_at": (
            datetime.now(timezone.utc).isoformat()
            if status == "Live Data"
            else previous_metadata.get("last_fetched_at")
        ),
        "data_status": status,
        "admin_level": 1,
        "regions": len(payload["features"]),
    }
    metadata_path.write_text(json.dumps(lineage, indent=2), encoding="utf-8")
    print(json.dumps(lineage, indent=2))


if __name__ == "__main__":
    main()
