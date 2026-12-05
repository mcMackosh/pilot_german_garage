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


class Contact(StrictModel):
    value: str
    src: str
    quote: str = Field(max_length=200)


class LocationExtras(StrictModel):
    location_id: str
    phone: Contact | None = None
    email: Contact | None = None
    opening_hours: Contact | None = None
    lanes_photo_ids: list[str] = []


class Person(StrictModel):
    name: str
    role: str
    src: str
    quote: str = Field(max_length=200)
    confidence: Literal["low", "medium", "high"]


class PhotoNote(StrictModel):
    photo_id: str
    location_id: str | None = None
    role: Literal["lanes", "employees", "facade", "surroundings", "other", "unrelated"]
    description: str = Field(max_length=300)


class Extras(StrictModel):
    """Validated locally (not a strict tool schema) to keep submit_result's grammar small."""

    locations: list[LocationExtras] = []
    employees_photo_ids: list[str] = []
    people: list[Person] = []
    photos: list[PhotoNote] = []


RowType = Literal["station", "nearby", "photo", "person"]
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
    "place_id", "place_lat", "place_lon", "place_match_note",
    "phone", "phone_src", "phone_quote", "email", "email_src", "email_quote",
    "opening_hours", "opening_hours_src", "opening_hours_quote",
    "employees_photo_ids", "lanes_photo_ids",
    "photo_id", "photo_source", "photo_file", "photo_src_url", "photo_attribution",
    "photo_captured", "photo_role", "photo_description", "photo_retrieved_at",
    "person_name", "person_role", "person_src", "person_quote", "person_confidence",
    "legal_form", "legal_form_src", "legal_form_quote", "register_entry", "register_entry_src", "register_entry_quote",
    "founded", "founded_src", "founded_quote",
)
