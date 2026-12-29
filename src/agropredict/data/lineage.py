from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class DatasetLineage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str
    url: str
    license: str
    coverage_start: int | None = None
    coverage_end: int | None = None
    source_details: dict[str, str] = Field(default_factory=dict)
    last_fetched_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    data_status: Literal[
        "Live Data",
        "Alternative Public Data",
        "Local CSV",
        "Cached Data",
        "Cached/Sample Data",
    ]


class YieldRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    region_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$")
    year: int = Field(ge=1961, le=2100)
    crop: Literal["maize", "sorghum", "cassava"]
    yield_mt_ha: float = Field(gt=0, allow_inf_nan=False)


class YieldDataset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lineage: DatasetLineage
    records: list[YieldRecord] = Field(min_length=1)
