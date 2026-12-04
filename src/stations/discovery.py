"""Partial, deterministic public-catalog discovery; no paid APIs or disk writes.

GTÜ uses town-token sitemap prefiltering, not exhaustive geographic coverage.
TÜV NORD uses its static index and station HTML. KÜS/FSP are availability probes
until their locator formats are supported. Counts describe records observed,
never an operator's total estate. Website URLs remain catalog-advertised: no
unconfirmed canonical links or cross-domain redirects are merged.
"""

from collections import Counter
from collections.abc import Callable
import json
import math
import re
from urllib.parse import urljoin, urlsplit, urlunsplit
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup

from stations.web import SiteReader, WebError

CENTER = (49.0134, 12.1016)
CATALOGS = {
    "GTÜ": "https://www.gtue.de/de/sitemap.xml",
    "TÜV NORD": "https://www.tuev-nord.de/de/stationen/liste-aller-stationen/",
    "KÜS": "https://www.kues.de/",
    "FSP": "https://www.fsp.de/standorte",
}
# Deliberately regional: changing the center/radius does not make this exhaustive.
TOWNS = (
    "regensburg", "regenstauf", "neutraubling", "schwandorf", "kelheim", "cham",
    "burglengenfeld", "maxhuette", "teublitz", "nittendorf", "pentling",
    "lappersdorf", "obertraubling", "barbing", "woerth", "donaustauf",
    "beratzhausen", "hemau", "parsberg", "abensberg", "bad-abbach",
    "saal", "rott", "roding", "nittenau", "bruck", "bodenwoehr",
    "schierling", "langquaid", "mallersdorf", "wiesent", "waldmuenchen",
)
ORG_IDS = {"GTÜ": "gtue", "TÜV NORD": "tuev-nord"}


def haversine(lat: float, lon: float, center: tuple[float, float] = CENTER) -> float:
    """Great-circle distance in kilometres, without rounding before filtering."""
    a, b, c, d = map(math.radians, (*center, lat, lon))
    value = math.sin((c - a) / 2) ** 2 + math.cos(a) * math.cos(c) * math.sin((d - b) / 2) ** 2
    return 6371.0088 * 2 * math.asin(math.sqrt(min(1.0, value)))


def _nearby_slug(url: str, towns: tuple[str, ...]) -> bool:
    slug = urlsplit(url).path.lower()
    return any(re.search(r"(?:/|-)" + re.escape(town) + r"(?:-|/|$)", slug) for town in towns)


def _download(reader: SiteReader, url: str) -> tuple[str, bytes]:
    final, status, headers, body = reader._download(url, 4_000_000)
    if status != 200:
        raise WebError(f"HTTP {status}: {url}")
    if not body.strip():
        raise WebError(f"Empty catalog response: {url}")
    media = headers.get("content-type", "").split(";")[0].lower().strip()
    if media not in {"text/html", "application/xhtml+xml", "text/xml", "application/xml"}:
        raise WebError(f"Unexpected catalog content type: {media}")
    return final, body


def _objects(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from _objects(child)


def _website(soup: BeautifulSoup, catalog_url: str, organization: str) -> str:
    """Use a labeled operator link, never an arbitrary external/social link."""
    for link in soup.select("a[href]"):
        label = link.get_text(" ", strip=True)
        value = urljoin(catalog_url, link["href"])
        try:
            host = SiteReader._host(value)
        except WebError:
            continue
        text_host = re.sub(r"^https?://", "", label).strip("/").lower()
        labeled = text_host in {host, host.removeprefix("www.")}
        if organization == "TÜV NORD":
            labeled = "Weitere Informationen zum" in label
        catalog_host = urlsplit(catalog_url).hostname
        if labeled and host != catalog_host and not host.endswith("." + catalog_host):
            parts = urlsplit(value)
            return urlunsplit((parts.scheme, host, parts.path or "/", parts.query, ""))
    return ""


def _seed(organization: str, catalog_id: str, url: str, name: str,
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


def _gtue(soup: BeautifulSoup, url: str, catalog_id: str) -> dict | None:
    documents = [json.loads(tag.get_text()) for tag in soup.select('script[type="application/ld+json"]')]
    candidates = [item for doc in documents for item in _objects(doc)
                  if isinstance(item.get("geo"), dict) and isinstance(item.get("address"), dict)]
    if not candidates:
        raise ValueError("GTÜ location JSON-LD missing")
    item = candidates[0]
    services = " ".join(str(obj.get("name", "")) for obj in _objects(item.get("hasOfferCatalog", {})))
    if not re.search(r"hauptuntersuchung|abgasuntersuchung|kfz|fahrzeug|änderungsabnahme", services, re.I):
        return None
    address = item["address"]
    line = ", ".join(filter(None, [address.get("streetAddress"), " ".join(filter(None, [address.get("postalCode"), address.get("addressLocality")]))]))
    return _seed("GTÜ", catalog_id, url, item["name"], line,
                 item["geo"]["latitude"], item["geo"]["longitude"], _website(soup, url, "GTÜ"))


def _nord(soup: BeautifulSoup, url: str, catalog_id: str) -> dict | None:
    if "TÜV NORD-Partner" not in soup.get_text(" ", strip=True):
        return None
    marker = soup.select_one("[data-googlemap-locations]")
    if marker is None:
        raise ValueError("TÜV NORD catalog coordinates missing")
    places = json.loads(marker["data-googlemap-locations"])
    if len(places) != 1:
        raise ValueError("Ambiguous TÜV NORD catalog coordinates")
    place = places[0]
    # Address is rendered as two adjacent divs, not obtained from Google.
    postcode = soup.find(string=re.compile(r"^\s*\d{5}\s+\S"))
    if postcode is None:
        raise ValueError("TÜV NORD catalog address missing")
    address = postcode.parent.parent.get_text(" ", strip=True)
    return _seed("TÜV NORD", catalog_id, url, place["name"], address,
                 place["coords"]["lat"], place["coords"]["lng"], _website(soup, url, "TÜV NORD"))


def _entries(organization: str, body: bytes, base: str, towns: tuple[str, ...]) -> list[tuple[str, str]]:
    if organization == "GTÜ":
        urls = [node.text for node in ET.fromstring(body).iter() if node.tag.split("}")[-1] == "loc" and node.text]
        entries = [(url, urlsplit(url).path.rstrip("/").split("/")[-1]) for url in urls
                   if re.fullmatch(r"/standorte/[^/]+/\d+", urlsplit(url).path)]
    else:
        soup = BeautifulSoup(body, "html.parser")
        entries = []
        for tag in soup.select("a[data-list-teaser][href][data-id]"):
            match = re.search(r"/pages/(\d+)/", tag["data-id"])
            if match:
                entries.append((urljoin(base, tag["href"]), match[1]))
    if not entries:
        raise ValueError("Catalog format unrecognized: no location entries")
    return sorted(set((url, ident) for url, ident in entries if _nearby_slug(url, towns)))


def group_sites(seeds: list[dict]) -> dict[str, list[dict]]:
    """Group by company/site ID; missing websites always retain distinct IDs."""
    groups: dict[str, list[dict]] = {}
    for seed in seeds:
        site_id = seed["company_id"] if seed.get("website") else f"no-website-{seed['location_id']}"
        groups.setdefault(site_id, []).append(seed)
    return groups


def discover(limit: int = 20, radius_km: float = 40, *,
             center: tuple[float, float] = CENTER, towns: tuple[str, ...] = TOWNS,
             reader_factory: Callable = SiteReader, max_detail_pages: int = 30) -> list[dict]:
    """Return nearest CSV-compatible seeds (max 20), with per-org stdout reports.

    Inject ``reader_factory(url) -> SiteReader`` for offline tests/custom transport.
    Detail attempts are bounded independently of selection. Catalog-seen counts
    include all parsed eligible records before radius/limit filtering. KÜS/FSP
    availability does not imply a supported or complete discovery adapter.
    """
    if not 0 <= limit <= 20 or not math.isfinite(radius_km) or radius_km < 0 or max_detail_pages < 0:
        raise ValueError("Require limit 0–20, nonnegative finite radius and detail budget")
    records = {}
    errors = {org: [] for org in CATALOGS}
    attempts = 0
    for org, index_url in CATALOGS.items():
        try:
            reader = reader_factory(index_url)
            final, body = _download(reader, index_url)
            if org in {"KÜS", "FSP"}:
                raise ValueError("Public locator accessible; discovery adapter unsupported"
                                 + (" (paginated FSP locator; first page is not coverage)" if org == "FSP" else ""))
            entries = _entries(org, body, final, towns)
            for url, catalog_id in entries:
                if attempts >= max_detail_pages:
                    errors[org].append("Detail request budget exhausted; coverage truncated")
                    break
                attempts += 1
                try:
                    final_detail, html = _download(reader, url)
                    parser = _gtue if org == "GTÜ" else _nord
                    seed = parser(BeautifulSoup(html, "html.parser"), final_detail, catalog_id)
                    if seed:
                        seed["distance_to_center_km"] = haversine(seed["lat"], seed["lon"], center)
                        records[seed["location_id"]] = seed
                except (WebError, ValueError, KeyError, TypeError) as exc:
                    errors[org].append(f"{url}: {exc}")
        except (WebError, ValueError, ET.ParseError) as exc:
            errors[org].append(f"Catalog failed: {exc}")
    seeds = list(records.values())
    counts = Counter(seed["company_id"] for seed in seeds)
    for seed in seeds:
        seed["n_locations_catalog_seen"] = counts[seed["company_id"]]
    selected = sorted((seed for seed in seeds if seed["distance_to_center_km"] <= radius_km),
                      key=lambda seed: (seed["distance_to_center_km"], seed["location_id"]))[:limit]
    for org in CATALOGS:
        print(f"{org}: found={sum(s['organization'] == org for s in seeds)} "
              f"selected={sum(s['organization'] == org for s in selected)} errors={len(errors[org])}; partial coverage")
        for error in errors[org]:
            print(f"  {org}: {error}")
    return selected
