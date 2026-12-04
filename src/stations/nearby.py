"""In-memory Overpass candidates and OSRM driving times; never write data files."""

from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timezone
import http.client
import json
import math
import re
import unicodedata
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from stations.web import USER_AGENT, _pace

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
OSRM_URL = "https://router.project-osrm.org"
_NETWORK_ERRORS = (OSError, http.client.HTTPException, ValueError)


def _request_json(url: str, *, data: bytes | None = None, timeout: float = 60) -> dict:
    """Fetch JSON sequentially, at most once per second per public API host."""
    _pace(urlsplit(url).netloc)
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    request = Request(url, data=data, headers=headers)
    with urlopen(request, timeout=timeout) as response:
        return json.load(response)


def _coordinates(lat, lon) -> tuple[float, float]:
    lat, lon = float(lat), float(lon)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("Coordinates outside latitude/longitude bounds")
    return lat, lon


def _haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (lat1, lon1, lat2, lon2))
    value = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371.0088 * 2 * math.asin(math.sqrt(min(1, value)))


def _normalized(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.casefold())
    return " ".join("".join(char for char in text if not unicodedata.combining(char)).split())


def _category(tags: dict) -> str:
    name = _normalized(tags.get("name", ""))
    if re.search(r"\b(?:tuv|tuev)[\s-]+s(?:u|ue)d\b", name):
        return "tuev_sued_osm"
    if tags.get("shop") == "car_repair":
        return "workshop"
    if tags.get("shop") == "car":
        return "dealer"
    return ""


def _query(lat: float, lon: float, radius_km: float) -> str:
    around = f"(around:{radius_km * 1000:g},{lat},{lon})"
    return (
        '[out:json][timeout:60];('
        f'nwr{around}["shop"="car_repair"];'
        f'nwr{around}["shop"="car"];'
        f'nwr{around}["amenity"="vehicle_inspection"]'
        '["name"~"(TÜV|TUV|TUEV)[ -]+S(Ü|U|UE)D",i];'
        ');out center tags;'
    )


def _address(tags: dict) -> str:
    if tags.get("addr:full"):
        return tags["addr:full"]
    street = " ".join(filter(None, (tags.get("addr:street", tags.get("addr:place", "")), tags.get("addr:housenumber", ""))))
    city = " ".join(filter(None, (tags.get("addr:postcode", ""), tags.get("addr:city", ""))))
    return ", ".join(filter(None, (street, city)))


def _candidates(payload: dict, lat: float, lon: float, radius_km: float) -> list[dict]:
    if not isinstance(payload, dict) or "elements" not in payload or payload.get("remark"):
        raise ValueError(f"Overpass response failed: {payload.get('remark', 'missing elements') if isinstance(payload, dict) else 'not an object'}")
    if not isinstance(payload["elements"], list):
        raise ValueError("Overpass elements is not a list")
    rows, refs, identities, positions = [], set(), set(), set()
    for element in payload["elements"]:
        try:
            tags = element.get("tags", {})
            category = _category(tags)
            if not category:
                continue
            coordinates = element if element["type"] == "node" else element["center"]
            nb_lat, nb_lon = _coordinates(coordinates["lat"], coordinates["lon"])
            ref = f"{element['type']}/{element['id']}"
            distance = _haversine(lat, lon, nb_lat, nb_lon)
            if distance > radius_km:
                continue
            name, address = tags.get("name", ""), _address(tags)
            identity = (_normalized(name), _normalized(address))
            position = (_normalized(name), category, round(nb_lat, 4), round(nb_lon, 4))
            if ref in refs or (name and address and identity in identities) or position in positions:
                continue
            refs.add(ref)
            if name and address:
                identities.add(identity)
            positions.add(position)
            rows.append({"nb_category": category, "nb_name": name, "nb_address": address,
                         "nb_lat": nb_lat, "nb_lon": nb_lon, "nb_osm_ref": ref, "straight_km": distance})
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            print(f"Nearby: skipped malformed OSM element: {exc}")
    return rows


def _route(rows: list[dict], lat: float, lon: float, *, request_json: Callable,
           osrm_url: str, timeout: float, max_drive_minutes: float) -> None:
    coordinates = ";".join([f"{lon},{lat}"] + [f"{row['nb_lon']},{row['nb_lat']}" for row in rows])
    query = urlencode({"sources": "0", "destinations": ";".join(str(index) for index in range(1, len(rows) + 1)),
                       "annotations": "duration,distance"})
    url = f"{osrm_url.rstrip('/')}/table/v1/driving/{coordinates}?{query}"
    try:
        payload = request_json(url, timeout=timeout)
        if payload.get("code") != "Ok":
            raise ValueError(f"OSRM {payload.get('code', 'missing code')}: {payload.get('message', '')}")
        durations, distances = payload["durations"][0], payload["distances"][0]
        if len(durations) != len(rows) or len(distances) != len(rows):
            raise ValueError("OSRM table dimensions do not match candidates")
        # Reject invalid tables as a whole rather than partially assigning bogus times.
        for value in durations + distances:
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0):
                raise ValueError("OSRM returned an invalid duration or distance")
        if payload.get("fallback_speed_cells"):
            raise ValueError("OSRM returned fallback estimates, not driving routes")
        for row, seconds, metres in zip(rows, durations, distances):
            if seconds is None or metres is None:
                row["notes"] = "OSRM: no driving route (unreachable)."
                print(f"Nearby {row['target_id']}: no driving route to {row['nb_osm_ref']}")
                continue
            row.update(drive_minutes=seconds / 60, drive_km=metres / 1000,
                       within_filter="true" if seconds <= max_drive_minutes * 60 else "false")
    except (*_NETWORK_ERRORS, KeyError, TypeError, IndexError, AttributeError) as exc:
        print(f"Nearby {rows[0]['target_id']}: OSRM routing error: {exc}")
        for row in rows:
            row["notes"] = f"OSRM routing error: {exc}"


def enrich_nearby(
    stations: Iterable[Mapping], *, radius_km: float = 15, max_drive_minutes: float = 15,
    request_json: Callable | None = None, overpass_url: str = OVERPASS_URL,
    osrm_url: str = OSRM_URL, batch_size: int = 50, timeout: float = 60,
) -> list[dict]:
    """Return CSV-compatible nearby rows linked by ``target_id``; do not persist.

    ``request_json(url, *, data=None, timeout=60)`` can inject a JSON transport.
    Default transport uses stdlib HTTP, a generic User-Agent and per-host 1/s pacing.
    Each target gets one Overpass POST; OSRM batches contain at most ``batch_size``
    destinations plus source 0. Endpoint overrides support another approved service.
    Failures are printed, never converted into an invented 'no businesses' row.
    Routing failure preserves candidates with blank metrics/filter and a reason.
    The filter is inclusive on unrounded seconds (900 yes, 900.01 no at 15 min).
    Times exclude traffic; OSM centers may differ from business entrances.
    """
    if radius_km <= 0 or max_drive_minutes < 0 or batch_size < 1 or timeout <= 0:
        raise ValueError("Radius, batch size and timeout must be positive; minutes nonnegative")
    request_json = request_json or _request_json
    result = []
    for station in stations:
        target_id = station["location_id"]
        try:
            lat, lon = _coordinates(station.get("lat"), station.get("lon"))
        except (TypeError, ValueError) as exc:
            print(f"Nearby {target_id}: invalid target coordinates: {exc}")
            continue
        try:
            payload = request_json(overpass_url, data=urlencode({"data": _query(lat, lon, radius_km)}).encode(), timeout=timeout)
            rows = _candidates(payload, lat, lon, radius_km)
        except (*_NETWORK_ERRORS, TypeError) as exc:
            print(f"Nearby {target_id}: Overpass error: {exc}")
            continue
        retrieved_at = datetime.now(timezone.utc).isoformat()
        print(f"Nearby {target_id}: Overpass returned {len(rows)} candidates within {radius_km:g} km")
        for row in rows:
            row.update(row_type="nearby", target_id=target_id, run_id=station.get("run_id", ""),
                       collected_at=retrieved_at, osm_retrieved_at=retrieved_at,
                       data_license="ODbL OpenStreetMap contributors", routing_source=osrm_url,
                       drive_minutes="", drive_km="", within_filter="", notes="")
        for start in range(0, len(rows), batch_size):
            _route(rows[start:start + batch_size], lat, lon, request_json=request_json,
                   osrm_url=osrm_url, timeout=timeout, max_drive_minutes=max_drive_minutes)
        result.extend(rows)
    return result
