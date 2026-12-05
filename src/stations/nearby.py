"""In-memory Overpass candidates and Valhalla driving times; never write data files."""

from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timezone
import http.client
import json
import math
import re
import unicodedata
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from stations.web import USER_AGENT, _pace, when_not_busy

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
# Public Valhalla of FOSSGIS: matrix up to 150 km; at most one request per second.
ROUTING_URL = "https://valhalla1.openstreetmap.de"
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
    name = _normalized(f"{tags.get('name', '')} {tags.get('operator', '')}")
    if re.search(r"\b(?:tuv|tuev)[\s-]+s(?:u|ue)d\b", name):
        return "tuev_sued_osm"
    if tags.get("shop") == "car_repair":
        return "workshop"
    if tags.get("shop") == "car":
        return "dealer"
    if tags.get("amenity") == "vehicle_inspection":
        return "competitor_station"
    return ""


def _query(lat: float, lon: float, radius_km: float) -> str:
    around = f"(around:{radius_km * 1000:g},{lat},{lon})"
    return (
        '[out:json][timeout:60];('
        f'nwr{around}["shop"="car_repair"];'
        f'nwr{around}["shop"="car"];'
        f'nwr{around}["amenity"="vehicle_inspection"];'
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
            if distance > radius_km or (category == "competitor_station" and distance < 0.1):
                continue  # поза радіусом або це сам target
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
           routing_url: str, timeout: float, max_drive_minutes: float) -> None:
    """Drive time and distance from (lat, lon) to each row with one Valhalla matrix request.

    Valhalla also draws the site's drive-time area, so minutes in lists and the shaded area agree.
    """
    query = {"sources": [{"lat": lat, "lon": lon}], "costing": "auto",
             "targets": [{"lat": row["nb_lat"], "lon": row["nb_lon"]} for row in rows]}
    # Compact JSON: urlencode turns spaces into "+", which Valhalla fails to parse (error 100).
    url = f"{routing_url.rstrip('/')}/sources_to_targets?{urlencode({'json': json.dumps(query, separators=(',', ':'))})}"
    try:
        payload = request_json(url, timeout=timeout)
        if payload.get("units", "kilometers") != "kilometers":
            raise ValueError(f"Valhalla returned units {payload['units']}")
        cells = payload["sources_to_targets"][0]
        if len(cells) != len(rows):
            raise ValueError("Valhalla matrix dimensions do not match candidates")
        # Reject invalid tables as a whole rather than partially assigning bogus times.
        for cell in cells:
            for value in (cell.get("time"), cell.get("distance")):
                if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0):
                    raise ValueError("Valhalla returned an invalid time or distance")
        for row, cell in zip(rows, cells):
            seconds, km = cell.get("time"), cell.get("distance")
            if seconds is None or km is None:
                row["notes"] = "Valhalla: no driving route (unreachable)."
                print(f"Nearby {row['target_id']}: no driving route to {row['nb_osm_ref']}")
                continue
            row.update(drive_minutes=seconds / 60, drive_km=km,
                       within_filter="true" if seconds <= max_drive_minutes * 60 else "false")
    except (*_NETWORK_ERRORS, KeyError, TypeError, IndexError, AttributeError) as exc:
        print(f"Nearby {rows[0]['target_id']}: routing error: {exc}")
        for row in rows:
            row["notes"] = f"Routing error: {exc}"


def enrich_nearby(
    stations: Iterable[Mapping], *, radius_km: float = 15, max_drive_minutes: float = 15,
    request_json: Callable | None = None, overpass_url: str = OVERPASS_URL,
    routing_url: str = ROUTING_URL, batch_size: int = 50, timeout: float = 60,
) -> list[dict]:
    """Return CSV-compatible nearby rows linked by ``target_id``; do not persist.

    ``request_json(url, *, data=None, timeout=60)`` can inject a JSON transport.
    Default transport uses stdlib HTTP, a generic User-Agent and per-host 1/s pacing.
    Each target gets one Overpass POST; Valhalla batches contain at most ``batch_size``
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
            query = urlencode({"data": _query(lat, lon, radius_km)}).encode()
            payload = when_not_busy(lambda: request_json(overpass_url, data=query, timeout=timeout))
            rows = _candidates(payload, lat, lon, radius_km)
        except (*_NETWORK_ERRORS, TypeError) as exc:
            print(f"Nearby {target_id}: Overpass error: {exc}")
            continue
        retrieved_at = datetime.now(timezone.utc).isoformat()
        rows = [row for row in rows if row["nb_category"] != "tuev_sued_osm"]  # region-wide list, see tuev_sued_sites
        print(f"Nearby {target_id}: Overpass returned {len(rows)} candidates within {radius_km:g} km")
        for row in rows:
            row.update(row_type="nearby", target_id=target_id, run_id=station.get("run_id", ""),
                       collected_at=retrieved_at, osm_retrieved_at=retrieved_at,
                       data_license="ODbL OpenStreetMap contributors", routing_source=routing_url,
                       drive_minutes="", drive_km="", within_filter="", notes="")
        for start in range(0, len(rows), batch_size):
            _route(rows[start:start + batch_size], lat, lon, request_json=request_json,
                   routing_url=routing_url, timeout=timeout, max_drive_minutes=max_drive_minutes)
        result.extend(rows)
    return result


def tuev_sued_sites(lat: float, lon: float, radius_km: float, *, request_json: Callable | None = None,
                    overpass_url: str = OVERPASS_URL, timeout: float = 120) -> list[dict]:
    """TÜV SÜD inspection stations in OpenStreetMap around a point (one Overpass query).

    Only ``amenity=vehicle_inspection`` whose name, operator or brand says TÜV SÜD; offices are not stations.
    OSM coverage is incomplete: this is not TÜV SÜD's own list of sites.
    """
    request_json = request_json or _request_json
    around = f"(around:{radius_km * 1000:g},{lat},{lon})"
    query = urlencode({"data": f'[out:json][timeout:{timeout:g}];nwr{around}["amenity"="vehicle_inspection"];out center tags;'}).encode()
    payload = when_not_busy(lambda: request_json(overpass_url, data=query, timeout=timeout))
    return [{"location_id": row["nb_osm_ref"], "company_name": row["nb_name"], "address": row["nb_address"],
             "lat": row["nb_lat"], "lon": row["nb_lon"]}
            for row in _candidates(payload, lat, lon, radius_km) if row["nb_category"] == "tuev_sued_osm"]


def drive_rows(stations: list[Mapping], others: list[Mapping], category: str, *, max_drive_minutes: float = 15,
               max_straight_km: float = 60,
               request_json: Callable | None = None, routing_url: str = ROUTING_URL, timeout: float = 60) -> list[dict]:
    """Drive time from every station to each of ``others`` (one Valhalla matrix per station), as nearby rows.

    ``nb_osm_ref`` holds the other place's ``location_id``. Places farther than ``max_straight_km`` in a
    straight line are left out (far beyond any drive-time limit). Routing failures keep the row with blank metrics and a reason.
    """
    request_json = request_json or _request_json
    def placed(items):
        result = []
        for item in items:
            try:
                result.append((item, *_coordinates(item.get("lat"), item.get("lon"))))
            except (TypeError, ValueError) as exc:
                print(f"Drive times {item['location_id']}: invalid coordinates: {exc}")
        return result
    targets, places = placed(stations), placed(others)
    osm = category != "network_station"
    result = []
    retrieved_at = datetime.now(timezone.utc).isoformat()
    for station, lat, lon in targets:
        rows = [{"row_type": "nearby", "target_id": station["location_id"], "run_id": station.get("run_id", ""),
                 "collected_at": retrieved_at, "nb_category": category, "nb_name": other.get("company_name", ""),
                 "nb_address": other.get("address", ""), "nb_lat": other_lat, "nb_lon": other_lon,
                 "nb_osm_ref": other["location_id"], "straight_km": _haversine(lat, lon, other_lat, other_lon),
                 "osm_retrieved_at": retrieved_at if osm else "", "data_license": "ODbL OpenStreetMap contributors" if osm else "",
                 "routing_source": routing_url, "drive_minutes": "", "drive_km": "", "within_filter": "", "notes": ""}
                for other, other_lat, other_lon in places if other["location_id"] != station["location_id"]
                and _haversine(lat, lon, other_lat, other_lon) <= max_straight_km]
        if rows:
            _route(rows, lat, lon, request_json=request_json, routing_url=routing_url, timeout=timeout,
                   max_drive_minutes=max_drive_minutes)
        result.extend(rows)
    return result


def network_rows(stations: list[Mapping], *, max_drive_minutes: float = 15, request_json: Callable | None = None,
                 routing_url: str = ROUTING_URL, timeout: float = 60) -> list[dict]:
    """Drive time from every collected station to each other one (category ``network_station``, no radius)."""
    return drive_rows(stations, stations, "network_station", max_drive_minutes=max_drive_minutes,
                      request_json=request_json, routing_url=routing_url, timeout=timeout)
