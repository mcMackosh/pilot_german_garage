"""Спільні допоміжні функції seed-станцій. Пошук станцій робить ШІ-розвідник (`scout.py`)."""

import math
from urllib.parse import urlsplit

CENTER = (49.0134, 12.1016)
ORG_IDS = {"GTÜ": "gtue", "TÜV NORD": "tuev-nord", "FSP": "fsp", "KÜS": "kues"}


def haversine(lat: float, lon: float, center: tuple[float, float] = CENTER) -> float:
    """Great-circle distance in kilometres, without rounding before filtering."""
    a, b, c, d = map(math.radians, (*center, lat, lon))
    value = math.sin((c - a) / 2) ** 2 + math.cos(a) * math.cos(c) * math.sin((d - b) / 2) ** 2
    return 6371.0088 * 2 * math.asin(math.sqrt(min(1.0, value)))


def make_seed(organization: str, catalog_id: str, url: str, name: str,
          address: str, lat, lon, website: str) -> dict:
    lat, lon = float(lat), float(lon)
    if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("Invalid catalog coordinates")
    location_id = f"{ORG_IDS[organization]}-{catalog_id}"
    domain = urlsplit(website).hostname if website else ""
    domain = domain.removeprefix("www.")
    return {
        "row_type": "station", "location_id": location_id,
        "company_id": f"dom-{domain}" if domain else f"no-website-{location_id}",
        "organization": organization, "catalog_url": url, "website": website,
        "company_name": name.strip(), "company_name_src": url,
        "address": address, "address_src": url, "lat": lat, "lon": lon,
        "coord_source": "catalog", "collection_status": "" if website else "no_website",
        "notes": "Partial catalog discovery; operator eligibility not independently verified. "
                 + ("Website redirects not checked; cross-domain changes require explicit approval." if website else "No operator website found in catalog."),
    }


def group_sites(seeds: list[dict]) -> dict[str, list[dict]]:
    """Group by company/site ID; missing websites always retain distinct IDs."""
    groups: dict[str, list[dict]] = {}
    for seed in seeds:
        site_id = seed["company_id"] if seed.get("website") else f"no-website-{seed['location_id']}"
        groups.setdefault(site_id, []).append(seed)
    return groups
