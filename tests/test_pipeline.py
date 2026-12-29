import asyncio
import json
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from agropredict.data.fetch_faostat import (
    _records_from_owid_csv,
    _records_from_response,
    fetch_dataset,
    load_local_csv,
)
from agropredict.data.lineage import DatasetLineage, YieldDataset, YieldRecord
from agropredict.data.fetch_weather import (
    _annual_from_nasa_power,
    _annual_observations,
    _feature_summary,
    fetch_weather,
)
from agropredict.ml.train import evaluate, expanding_window_splits
from agropredict.api import main as api
from agropredict.api.main import _mount_frontend


def _request(method, url, json=None, app=api.app):
    async def send():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            return await client.request(method, url, json=json)

    return asyncio.run(send())


def test_frontend_mount_serves_index_for_get_and_head_without_shadowing_api(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html>frontend</html>", encoding="utf-8")
    (dist / "app.js").write_text("console.log('app')", encoding="utf-8")
    test_app = FastAPI()

    @test_app.get("/health")
    def health():
        return {"status": "ok"}

    assert _mount_frontend(test_app, dist)
    head = _request("HEAD", "/", app=test_app)
    assert head.status_code == 200
    assert head.headers["content-type"].startswith("text/html")
    assert _request("GET", "/", app=test_app).text == "<html>frontend</html>"
    assert _request("GET", "/app.js", app=test_app).text == "console.log('app')"
    assert _request("GET", "/health", app=test_app).json() == {"status": "ok"}
    assert _request("GET", "/docs").status_code == 200
    assert _request("GET", "/health").status_code == 200
    assert _request("GET", "/metrics").status_code in {200, 503}
    assert _request("GET", "/regions").status_code in {200, 503}
    if api.WEB_DIST.is_dir():
        assert _request("HEAD", "/", app=api.app).status_code == 200


def test_faostat_rows_are_unit_checked_and_normalized():
    rows = _records_from_response(
        {
            "data": [
                {"Year": "2020", "Value": 2.4, "Unit": "t/ha"},
                {"Year": "2021", "Value": 24000, "Unit": "hg/ha"},
                {"Year": "2022", "Value": 2400, "Unit": "kg/ha"},
            ]
        },
        "maize",
    )
    assert [row.yield_mt_ha for row in rows] == [2.4, 2.4, 2.4]
    with pytest.raises(ValueError, match="Unexpected FAOSTAT yield unit"):
        _records_from_response(
            {"data": [{"Year": "2020", "Value": 2400, "Unit": "acres"}]}, "maize"
        )


def test_owid_alternative_parser_keeps_only_nigeria_and_uses_tonnes_per_hectare():
    rows = _records_from_owid_csv(
        "Entity,Code,Year,Maize yield\n"
        "Nigeria,NGA,2020,2.4\n"
        "Ghana,GHA,2020,3.2\n",
        "maize",
    )
    assert len(rows) == 1
    assert rows[0].region_id == "NGA"
    assert rows[0].yield_mt_ha == 2.4


def test_local_csv_loader_sets_explicit_unknown_provenance(tmp_path):
    csv_path = tmp_path / "yields.csv"
    csv_path.write_text(
        "region_id,year,crop,yield_mt_ha\nNGA-KD,2020,maize,2.4\n",
        encoding="utf-8",
    )
    dataset = load_local_csv(csv_path)
    assert dataset.records[0].region_id == "NGA-KD"
    assert dataset.lineage.data_status == "Local CSV"
    assert "Not declared" in dataset.lineage.license


def test_fetch_uses_owid_when_faostat_api_fails():
    csv_by_crop = {
        "maize": "Entity,Code,Year,Maize yield\nNigeria,NGA,2020,2.4\n",
        "sorghum": "Entity,Code,Year,Sorghum yield\nNigeria,NGA,2020,1.1\n",
        "cassava": "Entity,Code,Year,Cassava yield\nNigeria,NGA,2020,5.8\n",
    }

    def handler(request):
        if "fenixservices.fao.org" in request.url.host:
            return httpx.Response(521)
        name = request.url.path.rsplit("/", 1)[-1]
        crop = {
            "maize-yields.csv": "maize",
            "sorghum-yield.csv": "sorghum",
            "cassava-yields.csv": "cassava",
        }[name]
        return httpx.Response(200, text=csv_by_crop[crop])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    dataset, status = fetch_dataset(
        cache_path=Path("missing-cache.json"),
        local_csv_path=Path("missing-local.csv"),
        client=client,
    )
    client.close()
    assert status == "Alternative Public Data"
    assert dataset.lineage.source.startswith("Our World in Data")
    assert {row.crop for row in dataset.records} == {"maize", "sorghum", "cassava"}
    assert "HTTPStatusError" in dataset.lineage.source_details["fallback_errors"]
    assert "521" in dataset.lineage.source_details["fallback_errors"]


def test_weather_aggregation_and_watch_rules_use_observed_fields():
    annual = _annual_observations(
        {
            "daily": {
                "time": ["2020-01-01", "2021-01-01", "2022-01-01"],
                "precipitation_sum": [10, 0, 100],
                "temperature_2m_mean": [20, 21, 22],
            }
        }
    )
    feature = {
        "properties": {"admin_code": "NGA-X", "shapeName": "Test State"},
    }
    summary = _feature_summary(feature, annual)
    assert summary[    "annual_precipitation_mm"] == {"2020": 10, "2021": 0, "2022": 100}
    assert summary["annual_mean_temperature_c"]["2021"] == 21
    assert summary["rainfall_tier"] == "Wet Watch"
    assert "not a flood forecast" in summary["threshold_rule"]


def test_nasa_power_monthly_values_convert_daily_rainfall_to_annual_mm():
    annual = _annual_from_nasa_power(
        {
            "parameters": {
                "PRECTOTCORR": {"units": "mm/day"},
                "T2M": {"units": "C"},
            },
            "properties": {
                "parameter": {
                    "PRECTOTCORR": {"202001": 1.0, "202002": 2.0},
                    "T2M": {"202001": 20.0, "202002": 22.0},
                }
            },
        }
    )
    assert annual[2020]["precipitation_mm"] == pytest.approx(89.0)
    assert annual[2020]["temperature_mean_c"] == pytest.approx(
        (20 * 31 + 22 * 29) / 60
    )


def test_weather_fetch_uses_nasa_power_if_open_meteo_fails(tmp_path):
    boundary_path = tmp_path / "regions.geojson"
    boundary_path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {
                            "admin_code": "NGA-KD",
                            "shapeName": "Kaduna",
                        },
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [
                                [[8, 9], [9, 9], [9, 10], [8, 10], [8, 9]]
                            ],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    def handler(request):
        if request.url.host == "archive-api.open-meteo.com":
            return httpx.Response(503)
        return httpx.Response(
            200,
            json={
                "parameters": {
                    "PRECTOTCORR": {"units": "mm/day"},
                    "T2M": {"units": "C"},
                },
                "properties": {
                    "parameter": {
                        "PRECTOTCORR": {"202001": 1.0, "202002": 2.0},
                        "T2M": {"202001": 20.0, "202002": 22.0},
                    }
                },
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    weather = fetch_weather(
        boundaries_path=boundary_path,
        client=client,
        cache_path=tmp_path / "weather-cache.json",
    )
    client.close()
    assert weather["lineage"]["data_status"] == "Alternative Public Data"
    assert weather["lineage"]["source"] == "NASA POWER monthly point API"
    assert weather["features"][0]["latest_annual_precipitation_mm"] == 89.0
    assert "503" in weather["lineage"]["fallback_errors"][0]


def test_temporal_splits_never_train_on_test_years():
    splits = list(expanding_window_splits([2018, 2019, 2020, 2021, 2022], 3))
    assert splits == [
        ([2018, 2019, 2020], [2021]),
        ([2018, 2019, 2020, 2021], [2022]),
    ]
    assert all(max(train) < min(test) for train, test in splits)


def test_cv_predictions_are_only_for_future_test_observations():
    dataset = YieldDataset(
        lineage=DatasetLineage(
            source="test-only",
            url="https://example.invalid",
            license="test",
            data_status="Live Data",
        ),
        records=[
            YieldRecord(region_id="NGA", year=year, crop="maize", yield_mt_ha=value)
            for year, value in [(2018, 1.0), (2019, 1.1), (2020, 1.2), (2021, 1.3), (2022, 1.4)]
        ],
    )
    result, shap = evaluate(dataset)
    assert [row["year"] for row in result["predictions"]] == [2022]
    assert result["metrics"]["n_test"] == 1
    assert result["per_crop"]["maize"]["r2"] is None
    assert "not available for national-only data" in result["run_metadata"]["spatial_validation"]
    assert "linear_year_trend" in result["model_comparison"]["maize"]
    assert "training_mean_baseline" in result["model_comparison"]["maize"]
    assert shap["per_crop"]["maize"]["global_importance"][0]["feature"] == "year"


def test_grouped_temporal_cv_excludes_test_region_and_future_years():
    dataset = YieldDataset(
        lineage=DatasetLineage(
            source="test-only",
            url="https://example.invalid",
            license="test",
            data_status="Local CSV",
        ),
        records=[
            YieldRecord(
                region_id=region,
                year=year,
                crop="maize",
                yield_mt_ha=1.0 + (year - 2015) * 0.05 + region_index * 0.02,
            )
            for region_index, region in enumerate(
                ["NGA-KD", "NGA-KN", "NGA-NI", "NGA-BE", "NGA-KG", "NGA-BA"]
            )
            for year in range(2015, 2023)
        ],
    )
    metrics, shap = evaluate(dataset)
    folds = metrics["cv_splits"]["maize"]
    assert folds
    assert metrics["evaluation"] == "expanding_window_temporal_and_grouped_region_cv"
    assert all(fold["grouped_region_holdout"] for fold in folds)
    assert all(fold["test_region"] not in fold["train_regions"] for fold in folds)
    assert all(max(fold["train_years"]) < min(fold["test_years"]) for fold in folds)
    for row in shap["per_crop"]["maize"]["local_values"]:
        assert row["base_value_mt_ha"] + row["shap_values_mt_ha"]["year"] == pytest.approx(
            row["predicted_yield_mt_ha"]
        )


def test_prediction_intervals_use_only_prior_out_of_fold_residuals():
    dataset = YieldDataset(
        lineage=DatasetLineage(
            source="test-only",
            url="https://example.invalid",
            license="test",
            data_status="Live Data",
        ),
        records=[
            YieldRecord(
                region_id="NGA",
                year=year,
                crop="maize",
                yield_mt_ha=1.0 + year * 0.01 + (0.03 if year % 2 else -0.02),
            )
            for year in range(2000, 2015)
        ],
    )
    predictions = evaluate(dataset)[0]["predictions"]
    assert all(row["prediction_interval_90_mt_ha"] is None for row in predictions[:9])
    assert predictions[9]["prediction_interval_90_mt_ha"] is not None


def test_training_refuses_to_write_metrics_without_enough_years():
    dataset = YieldDataset(
        lineage=DatasetLineage(
            source="test-only",
            url="https://example.invalid",
            license="test",
            data_status="Live Data",
        ),
        records=[
            YieldRecord(region_id="NGA", year=2020, crop="maize", yield_mt_ha=1.2)
        ],
    )
    with pytest.raises(ValueError, match="No evaluable crop series"):
        evaluate(dataset)


def test_api_health_and_unavailable_metrics_are_explicit(monkeypatch, tmp_path):
    monkeypatch.setattr(api, "METRICS_PATH", tmp_path / "not-created.json")
    assert _request("GET", "/health").json()["evaluation_artifacts"] == "not_created"
    response = _request("GET", "/metrics")
    assert response.status_code == 503
    assert "No evaluation artifacts yet" in response.json()["detail"]


def test_shap_api_returns_saved_explanation_artifact(monkeypatch, tmp_path):
    shap_path = tmp_path / "shap.json"
    shap_path.write_text(
        json.dumps({"method": "test", "per_crop": {"maize": {}}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(api, "SHAP_PATH", shap_path)
    response = _request("GET", "/shap")
    assert response.status_code == 200
    assert response.json()["method"] == "test"


def test_api_rejects_unsupported_risk_filter_and_simulation():
    assert _request(
        "GET", "/predictions?crop=maize&year=2020&risk=drought"
    ).status_code == 422
    response = _request(
        "POST",
        "/simulate",
        json={"region_id": "NGA-KD", "crop": "maize", "rainfall_change_pct": -20},
    )
    assert response.status_code == 501
    assert "not scientifically supported" in response.json()["detail"]
