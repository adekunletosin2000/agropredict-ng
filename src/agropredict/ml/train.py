"""Temporal and, when possible, held-out-region evaluation for yield panels."""

import json
import os
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np
from sklearn.dummy import DummyRegressor
from sklearn.linear_model import LinearRegression
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

from agropredict.data.lineage import YieldDataset

DATA_PATH = Path(
    os.environ.get("AGROPREDICT_YIELD_CACHE", "data/cache/faostat_nigeria_yields.json")
)
OUTPUT_PATH = Path(os.environ.get("AGROPREDICT_METRICS", "artifacts/metrics.json"))
SHAP_OUTPUT_PATH = Path(
    os.environ.get("AGROPREDICT_SHAP", "artifacts/shap_summary.json")
)
MIN_TRAIN_YEARS = 4


def expanding_window_splits(years: list[int], min_train_years: int = MIN_TRAIN_YEARS):
    ordered = sorted(set(years))
    for test_index in range(min_train_years, len(ordered)):
        yield ordered[:test_index], [ordered[test_index]]


def _score(actual: list[float], predicted: list[float]) -> dict[str, float | None]:
    if not actual:
        return {"mae": None, "rmse": None, "r2": None}
    r2 = (
        float(r2_score(actual, predicted))
        if len(actual) >= 2 and len(set(actual)) > 1
        else None
    )
    return {
        "mae": float(mean_absolute_error(actual, predicted)),
        "rmse": float(np.sqrt(mean_squared_error(actual, predicted))),
        "r2": r2,
    }


def _folds(
    observations: list[dict[str, Any]], min_train_years: int
):
    """Yield future-year tests, excluding each test region from grouped training."""
    regions = sorted({row["region_id"] for row in observations})
    has_multiple_regions = len(regions) > 1
    for test_year in sorted({row["year"] for row in observations}):
        test_regions = (
            regions
            if has_multiple_regions
            else [regions[0]]
        )
        for test_region in test_regions:
            test_rows = [
                row
                for row in observations
                if row["year"] == test_year and row["region_id"] == test_region
            ]
            if not test_rows:
                continue
            train_rows = [
                row
                for row in observations
                if row["year"] < test_year
                and (not has_multiple_regions or row["region_id"] != test_region)
            ]
            train_years = sorted({row["year"] for row in train_rows})
            if len(train_years) < min_train_years:
                continue
            yield train_rows, test_rows, test_region, has_multiple_regions


def evaluate(dataset: YieldDataset) -> tuple[dict[str, Any], dict[str, Any]]:
    """Fit chronological folds and emit out-of-fold metrics and exact linear SHAP."""
    by_crop: dict[str, list[dict[str, Any]]] = defaultdict(list)
    seen: set[tuple[str, int, str]] = set()
    for record in dataset.records:
        key = (record.crop, record.year, record.region_id)
        if key in seen:
            raise ValueError(f"Duplicate crop/year/region yield record: {key}")
        seen.add(key)
        by_crop[record.crop].append(
            {
                "region_id": record.region_id,
                "year": record.year,
                "yield_mt_ha": record.yield_mt_ha,
            }
        )

    all_predictions: list[dict[str, Any]] = []
    per_crop: dict[str, Any] = {}
    per_crop_region: dict[str, Any] = {}
    model_comparison: dict[str, Any] = {}
    split_metadata: dict[str, list[dict[str, Any]]] = {}
    shap_per_crop: dict[str, Any] = {}
    validation_designs: set[str] = set()

    for crop, observations in sorted(by_crop.items()):
        observations.sort(key=lambda row: (row["year"], row["region_id"]))
        crop_predictions: list[dict[str, Any]] = []
        crop_splits: list[dict[str, Any]] = []
        prior_residuals: list[float] = []
        shap_local: list[dict[str, Any]] = []
        current_test_year: int | None = None
        errors_for_test_year: list[float] = []

        for train_rows, test_rows, test_region, grouped in _folds(
            observations, MIN_TRAIN_YEARS
        ):
            test_year = test_rows[0]["year"]
            if current_test_year is not None and test_year != current_test_year:
                prior_residuals.extend(errors_for_test_year)
                errors_for_test_year = []
            current_test_year = test_year

            train_years = sorted({row["year"] for row in train_rows})
            x_train = np.asarray(
                [[row["year"]] for row in train_rows], dtype=float
            )
            y_train = np.asarray([row["yield_mt_ha"] for row in train_rows])
            linear_model = LinearRegression().fit(x_train, y_train)
            mean_model = DummyRegressor(strategy="mean").fit(x_train, y_train)
            train_year_mean = float(np.mean(x_train))
            base_value = float(
                linear_model.predict(np.asarray([[train_year_mean]]))[0]
            )
            validation_designs.add(
                "joint temporal + held-out-region"
                if grouped
                else "temporal; spatial holdout unavailable (one region)"
            )
            crop_splits.append(
                {
                    "train_years": train_years,
                    "test_years": [test_year],
                    "train_regions": sorted({row["region_id"] for row in train_rows}),
                    "test_region": test_region,
                    "grouped_region_holdout": grouped,
                }
            )

            for test_row in test_rows:
                x_test = np.asarray([[test_row["year"]]], dtype=float)
                predicted = max(0.0, float(linear_model.predict(x_test)[0]))
                baseline = max(0.0, float(mean_model.predict(x_test)[0]))
                interval = None
                conformal_index = int(np.ceil((len(prior_residuals) + 1) * 0.9)) - 1
                if 0 <= conformal_index < len(prior_residuals):
                    radius = sorted(abs(error) for error in prior_residuals)[
                        conformal_index
                    ]
                    interval = [max(0.0, predicted - radius), predicted + radius]
                shap_value = float(linear_model.coef_[0] * (test_row["year"] - train_year_mean))
                prediction = {
                    "region_id": test_row["region_id"],
                    "year": test_row["year"],
                    "crop": crop,
                    "actual_yield_mt_ha": test_row["yield_mt_ha"],
                    "predicted_yield_mt_ha": predicted,
                    "training_mean_baseline_mt_ha": baseline,
                    "prediction_interval_90_mt_ha": interval,
                }
                crop_predictions.append(prediction)
                all_predictions.append(prediction)
                errors_for_test_year.append(
                    test_row["yield_mt_ha"] - predicted
                )
                shap_local.append(
                    {
                        "region_id": test_row["region_id"],
                        "year": test_row["year"],
                        "base_value_mt_ha": base_value,
                        "feature_values": {"year": test_row["year"]},
                        "shap_values_mt_ha": {"year": shap_value},
                        "predicted_yield_mt_ha": predicted,
                        "actual_yield_mt_ha": test_row["yield_mt_ha"],
                    }
                )

        if current_test_year is not None:
            prior_residuals.extend(errors_for_test_year)
        if not crop_predictions:
            continue

        actual = [row["actual_yield_mt_ha"] for row in crop_predictions]
        predicted = [row["predicted_yield_mt_ha"] for row in crop_predictions]
        baseline = [row["training_mean_baseline_mt_ha"] for row in crop_predictions]
        per_crop[crop] = {
            **_score(actual, predicted),
            "n_test": len(crop_predictions),
            "regions_evaluated": len({row["region_id"] for row in crop_predictions}),
            "target_unit": "MT/ha",
        }
        model_comparison[crop] = {
            "linear_year_trend": _score(actual, predicted),
            "training_mean_baseline": _score(actual, baseline),
        }
        per_crop_region[crop] = {}
        for region in sorted({row["region_id"] for row in crop_predictions}):
            region_rows = [
                row for row in crop_predictions if row["region_id"] == region
            ]
            per_crop_region[crop][region] = {
                **_score(
                    [row["actual_yield_mt_ha"] for row in region_rows],
                    [row["predicted_yield_mt_ha"] for row in region_rows],
                ),
                "n_test": len(region_rows),
            }
        split_metadata[crop] = crop_splits
        mean_absolute_shap = float(
            np.mean(
                [abs(row["shap_values_mt_ha"]["year"]) for row in shap_local]
            )
        )
        shap_per_crop[crop] = {
            "global_importance": [
                {
                    "feature": "year",
                    "mean_abs_shap_mt_ha": mean_absolute_shap,
                }
            ],
            "local_values": shap_local,
        }

    if not all_predictions:
        raise ValueError(
            f"No evaluable crop series: each crop needs at least "
            f"{MIN_TRAIN_YEARS + 1} temporal observations."
        )

    metrics = {
        "evaluation": (
            "expanding_window_temporal_and_grouped_region_cv"
            if "joint temporal + held-out-region" in validation_designs
            else "expanding_window_temporal_cv"
        ),
        "model": "scikit-learn LinearRegression on calendar year",
        "target": "crop yield (MT/ha); geographic resolution comes from input data",
        "data_status": dataset.lineage.data_status,
        "lineage": dataset.lineage.model_dump(mode="json"),
        "metrics": {
            "n_test": len(all_predictions),
            "aggregation": "per-crop only; mixed-crop errors are not pooled",
        },
        "per_crop": per_crop,
        "per_crop_region": per_crop_region,
        "model_comparison": model_comparison,
        "cv_splits": split_metadata,
        "interval_method": (
            "prequential 90% absolute-residual quantile using only earlier "
            "out-of-fold residuals; not a calibrated coverage guarantee"
        ),
        "predictions": all_predictions,
        "run_metadata": {
            "minimum_training_years": MIN_TRAIN_YEARS,
            "feature_columns": ["year"],
            "model_parameters": LinearRegression().get_params(deep=False),
            "validation_design": sorted(validation_designs),
            "spatial_validation": (
                "held-out region in each test fold where multiple labeled regions exist; "
                "not available for national-only data"
            ),
            "input_data_status": dataset.lineage.data_status,
        },
    }
    shap_summary = {
        "method": (
            "Exact closed-form linear SHAP for a one-feature LinearRegression model: "
            "base = prediction at the training-fold mean year; contribution = "
            "coefficient * (test year - training-fold mean year)."
        ),
        "features": ["year"],
        "target_unit": "MT/ha",
        "data_status": dataset.lineage.data_status,
        "lineage": dataset.lineage.model_dump(mode="json"),
        "per_crop": shap_per_crop,
    }
    return metrics, shap_summary


def main() -> None:
    if not DATA_PATH.exists():
        raise FileNotFoundError(
            f"Missing {DATA_PATH}. Run `python -m agropredict.data.fetch_faostat` first."
        )
    dataset = YieldDataset.model_validate_json(
        DATA_PATH.read_text(encoding="utf-8")
    )
    result, shap_summary = evaluate(dataset)
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(result, indent=2), encoding="utf-8")
    SHAP_OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    SHAP_OUTPUT_PATH.write_text(json.dumps(shap_summary, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "metrics_file": str(OUTPUT_PATH),
                "shap_file": str(SHAP_OUTPUT_PATH),
                "data_status": result["data_status"],
                "per_crop_metrics": result["per_crop"],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
