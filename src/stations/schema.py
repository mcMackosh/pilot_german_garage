"""Єдине джерело колонок CSV та типів рядків."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

class StrictModel(BaseModel):
    """Заборонити невідомі поля й неявні перетворення типів."""

    model_config = ConfigDict(extra="forbid", strict=True)


class CompanyResult(StrictModel):
    name: str | None
    name_src: str | None
    name_quote: str | None = Field(max_length=200)
    n_locations: int | None = Field(ge=1)
    n_locations_basis: Literal["stated", "listed_addresses", "not_found"]
    n_locations_src: str | None
    n_locations_quote: str | None = Field(max_length=200)
    employees: int | None = Field(ge=0)
    employees_basis: Literal["stated_number", "team_list_count", "team_photo_count", "not_found"]
    employees_confidence: Literal["low", "medium", "high"] | None
    employees_src: str | None
    employees_note: str | None = Field(description="Required with a count. For team_photo_count, describe visible people counted once; no names or identification, not a complete staffing claim.")


class LocationResult(StrictModel):
    location_id: str
    address: str | None
    address_src: str | None
    pti: Literal["yes"] | None
    pti_src: str | None
    pti_quote: str | None = Field(max_length=200)
    sga: Literal["yes"] | None
    sga_src: str | None
    sga_quote: str | None = Field(max_length=200)
    gga: Literal["yes"] | None
    gga_src: str | None
    gga_quote: str | None = Field(max_length=200)
    lanes: int | None = Field(ge=0)
    lanes_basis: Literal["stated_number", "photo_estimate", "not_found"]
    lanes_confidence: Literal["low", "medium", "high"] | None
    lanes_src: str | None
    lanes_note: str | None = Field(description="Required with a count. For photo_estimate, describe visible lanes/gates, uncertainty, and evidence connecting the photo to this location; do not sum repeated views.")


class SiteResult(StrictModel):
    company: CompanyResult
    locations: list[LocationResult]
    other_addresses: list[str]
    notes: str


RowType = Literal["station", "nearby"]
CollectionStatus = Literal["ok", "partial", "no_website", "error"]
COMPLETED_STATUSES = {"ok", "partial", "no_website"}

COLUMNS = (
    "row_type", "run_id", "collected_at", "model",
    "location_id", "company_id", "organization", "catalog_url", "website",
    "distance_to_center_km", "company_name", "company_name_src", "company_name_quote",
    "n_locations", "n_locations_basis", "n_locations_src", "n_locations_quote",
    "n_locations_catalog_seen", "address", "address_src", "lat", "lon", "coord_source",
    "pti", "pti_src", "pti_quote", "sga", "sga_src", "sga_quote",
    "gga", "gga_src", "gga_quote", "employees", "employees_basis",
    "employees_confidence", "employees_src", "employees_note", "lanes", "lanes_basis",
    "lanes_confidence", "lanes_src", "lanes_note", "klassifizierung",
    "collection_status", "error", "notes", "target_id", "nb_category", "nb_name",
    "nb_address", "nb_lat", "nb_lon", "nb_osm_ref", "straight_km", "drive_minutes",
    "drive_km", "within_filter", "routing_source", "osm_retrieved_at", "data_license",
)
