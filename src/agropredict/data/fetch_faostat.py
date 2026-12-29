"""Load verified Nigeria crop-yield observations from public APIs or a local CSV."""

import csv
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from agropredict.data.lineage import DatasetLineage, YieldDataset, YieldRecord

FAOSTAT_API_URL = "https://fenixservices.fao.org/faostat/api/v1/en/data/QCL"
FAOSTAT_LICENSE = "FAOSTAT Terms and Conditions of Use"
FAOSTAT_CROP_CODES = {"maize": 56, "sorghum": 83, "cassava": 125}
AREA_CODE_NIGERIA = 159
ELEMENT_CODE_YIELD = 5419
OWID_YIELD_URLS = {
    "maize": "https://ourworldindata.org/grapher/maize-yields.csv",
    "sorghum": "https://ourworldindata.org/grapher/sorghum-yield.csv",
    "cassava": "https://ourworldindata.org/grapher/cassava-yields.csv",
}
OWID_LICENSE = (
    "CC BY 4.0 for the Our World in Data chart dataset; underlying FAO source terms "
    "may additionally apply"
)
DEFAULT_CACHE = Path("data/cache/faostat_nigeria_yields.json")
DEFAULT_LOCAL_CSV = Path("data/raw/yields.csv")
CSV_FIELDS = {"region_id", "year", "crop", "yield_mt_ha"}


def _records_from_response(payload: dict[str, Any], crop: str) -> list[YieldRecord]:
    raw_records = payload.get("data")
    if not isinstance(raw_records, list):
        raise ValueError("FAOSTAT response did not contain a data array")

    parsed: list[YieldRecord] = []
    for row in raw_records:
        if not isinstance(row, dict):
            continue
        year_value = row.get("Year")
        yield_value = row.get("Value")
        unit = str(row.get("Unit", "")).strip().lower()
        if year_value is None or yield_value is None:
            continue
        value = float(yield_value)
        if unit in {"t/ha", "tonnes/ha", "tonne/ha"}:
            yield_mt_ha = value
        elif unit in {"hg/ha", "hectograms/ha"}:
            yield_mt_ha = value / 10_000
        elif unit in {"kg/ha", "kilograms/ha"}:
            yield_mt_ha = value / 1_000
        else:
            raise ValueError(f"Unexpected FAOSTAT yield unit: {unit or '(missing)'}")
        parsed.append(
            YieldRecord(
                region_id="NGA",
                year=int(str(year_value).replace("Y", "")),
                crop=crop,
                yield_mt_ha=yield_mt_ha,
            )
        )
    return parsed


def _records_from_owid_csv(text: str, crop: str) -> list[YieldRecord]:
    reader = csv.DictReader(text.splitlines())
    fields = set(reader.fieldnames or [])
    if not {"Entity", "Code", "Year"} <= fields:
        raise ValueError(f"OWID {crop} data is missing Entity/Code/Year columns")
    value_columns = fields - {"Entity", "Code", "Year"}
    if len(value_columns) != 1:
        raise ValueError(f"OWID {crop} data must have exactly one yield value column")
    value_column = next(iter(value_columns))
    records: list[YieldRecord] = []
    for row in reader:
        if row.get("Code") != "NGA" or not row.get(value_column):
            continue
        records.append(
            YieldRecord(
                region_id="NGA",
                year=int(row["Year"]),
                crop=crop,
                yield_mt_ha=float(row[value_column]),
            )
        )
    if not records:
        raise ValueError(f"OWID {crop} CSV did not include Nigeria observations")
    return records


def _dataset(
    records: list[YieldRecord],
    *,
    source: str,
    url: str,
    license: str,
    status: str,
    source_details: dict[str, str] | None = None,
) -> YieldDataset:
    years = [record.year for record in records]
    return YieldDataset(
        lineage=DatasetLineage(
            source=source,
            url=url,
            license=license,
            coverage_start=min(years),
            coverage_end=max(years),
            source_details=source_details or {},
            data_status=status,
        ),
        records=records,
    )


def load_local_csv(
    csv_path: Path = DEFAULT_LOCAL_CSV,
    metadata_path: Path | None = None,
) -> YieldDataset:
    """Validate a user drop with required columns and optional lineage sidecar."""
    sidecar = metadata_path or csv_path.with_suffix(".metadata.json")
    with csv_path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        fields = set(reader.fieldnames or [])
        if not CSV_FIELDS <= fields:
            raise ValueError(
                "Local yield CSV must contain region_id, year, crop, yield_mt_ha"
            )
        records = [
            YieldRecord(
                region_id=row["region_id"].strip(),
                year=int(row["year"]),
                crop=row["crop"].strip().lower(),
                yield_mt_ha=float(row["yield_mt_ha"]),
            )
            for row in reader
        ]
    if not records:
        raise ValueError(f"Local yield CSV contains no observations: {csv_path}")

    metadata: dict[str, Any] = {}
    if sidecar.exists():
        metadata = json.loads(sidecar.read_text(encoding="utf-8"))
    return _dataset(
        records,
        source=str(metadata.get("source", f"User-provided CSV: {csv_path.as_posix()}")),
        url=str(metadata.get("url", f"file:{csv_path.as_posix()}")),
        license=str(
            metadata.get(
                "license",
                "Not declared; uploader must confirm rights before redistribution",
            )
        ),
        status="Local CSV",
        source_details={
            "path": str(csv_path),
            "metadata_path": str(sidecar) if sidecar.exists() else "not provided",
        },
    )


def _fetch_faostat(client: httpx.Client) -> YieldDataset:
    records: list[YieldRecord] = []
    for crop, item_code in FAOSTAT_CROP_CODES.items():
        response = client.get(
            FAOSTAT_API_URL,
            params={
                "area_code": AREA_CODE_NIGERIA,
                "item_code": item_code,
                "element_code": ELEMENT_CODE_YIELD,
                "output_type": "objects",
            },
        )
        response.raise_for_status()
        records.extend(_records_from_response(response.json(), crop))
    if not records:
        raise ValueError("FAOSTAT returned no yield records for requested crops")
    return _dataset(
        records,
        source="FAOSTAT, Crops and livestock products (QCL)",
        url=FAOSTAT_API_URL,
        license=FAOSTAT_LICENSE,
        status="Live Data",
    )


def _fetch_owid(client: httpx.Client) -> YieldDataset:
    records: list[YieldRecord] = []
    for crop, url in OWID_YIELD_URLS.items():
        response = client.get(url)
        response.raise_for_status()
        records.extend(_records_from_owid_csv(response.text, crop))
    return _dataset(
        records,
        source="Our World in Data Grapher, FAO-derived crop yields (Nigeria)",
        url="https://ourworldindata.org/grapher/",
        license=OWID_LICENSE,
        status="Alternative Public Data",
        source_details=OWID_YIELD_URLS,
    )


def fetch_dataset(
    cache_path: Path = DEFAULT_CACHE,
    client: httpx.Client | None = None,
    local_csv_path: Path = DEFAULT_LOCAL_CSV,
) -> tuple[YieldDataset, str]:
    """Prefer an explicit local drop; otherwise try FAOSTAT, OWID, then a validated cache."""
    if local_csv_path.exists():
        dataset = load_local_csv(local_csv_path)
        return dataset, dataset.lineage.data_status

    owns_client = client is None
    http = client or httpx.Client(timeout=45.0, follow_redirects=True)
    failures: list[str] = []
    try:
        for fetch in (_fetch_faostat, _fetch_owid):
            try:
                dataset = fetch(http)
                if failures:
                    dataset.lineage.source_details["fallback_errors"] = " | ".join(
                        failures
                    )
                return dataset, dataset.lineage.data_status
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                failures.append(f"{fetch.__name__}: {type(exc).__name__}: {exc}")

        if cache_path.exists():
            cached = YieldDataset.model_validate_json(
                cache_path.read_text(encoding="utf-8")
            )
            cached.lineage.data_status = "Cached Data"
            cached.lineage.source_details["fallback_errors"] = " | ".join(failures)
            return cached, cached.lineage.data_status

        raise RuntimeError(
            "No yield source was available. " + " | ".join(failures)
        )
    finally:
        if owns_client:
            http.close()


def main() -> None:
    target = Path(os.environ.get("AGROPREDICT_YIELD_CACHE", str(DEFAULT_CACHE)))
    local_csv = Path(os.environ.get("AGROPREDICT_YIELD_CSV", str(DEFAULT_LOCAL_CSV)))
    dataset, status = fetch_dataset(target, local_csv_path=local_csv)
    target.parent.mkdir(parents=True, exist_ok=True)
    dataset.lineage.last_fetched_at = datetime.now(timezone.utc)
    target.write_text(dataset.model_dump_json(indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "status": status,
                "source": dataset.lineage.source,
                "records": len(dataset.records),
                "regions": len({record.region_id for record in dataset.records}),
                "coverage": [
                    dataset.lineage.coverage_start,
                    dataset.lineage.coverage_end,
                ],
                "cache": str(target),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
