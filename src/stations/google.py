"""Google Places (New) і Street View Static: до 10 фото Places (дві порції по 5) і 3 Street View на локацію.

Ключ ніколи не потрапляє в результати, помилки чи рядки CSV. Жорсткі ліміти:
на локацію (5 + 5 Places, 3 Street View), на запуск (`max_image_requests`) і зупинка після трьох
помилок Google поспіль. Деталі й обґрунтування: docs/google-notes.md.
Успішні відповіді зберігаються назавжди в `cache/google/` (якщо передано `cache_dir`),
тож повторний збір після `clean` не платить удруге (CLAUDE.md, правило 4).
"""

import hashlib
import json
import math
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import urlsplit
from dataclasses import dataclass
from pathlib import Path

CACHE_DIR = Path(__file__).resolve().parents[2] / "cache" / "google"
PLACES_SEARCH = "https://places.googleapis.com/v1/places:searchText"
PLACES_MEDIA = "https://places.googleapis.com/v1/{name}/media"
STREETVIEW = "https://maps.googleapis.com/maps/api/streetview"
FIELD_MASK = "places.id,places.displayName,places.formattedAddress,places.location,places.photos"
GENERIC = {"gmbh", "kfz", "büro", "buero", "prüfstelle", "pruefstelle", "sachverständigenbüro",
           "ingenieurbüro", "ingenieure", "sachverständige", "gutachter", "technischer", "dienst"}


class GoogleError(RuntimeError):
    """Google вимкнено до кінця запуску або запит не вдався."""


@dataclass
class RawPhoto:
    source: str          # places | streetview
    jpeg: bytes
    src_url: str
    attribution: str = ""
    captured: str = ""


@dataclass
class PlaceMatch:
    place_id: str = ""
    lat: float | None = None
    lon: float | None = None
    note: str = ""


def _urllib_http(method: str, url: str, headers: dict | None = None, body: bytes | None = None) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()
    except urllib.error.URLError as error:
        raise GoogleError(f"network: {error.reason}") from None


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Відстань по великому колу в метрах."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 12_742_000 * math.asin(math.sqrt(a))


def bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Початковий азимут із точки 1 у точку 2, градуси 0-360."""
    p1, p2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def _tokens(text: str) -> set[str]:
    return {word for word in re.findall(r"[^\W\d_]{4,}", text.lower()) if word not in GENERIC}


def name_matches(catalog_name: str, place_name: str, website: str = "") -> bool:
    """Спільне значуще слово назви (без загальних слів на кшталт GmbH, Kfz) або бренд із домену сайту.

    Бренд потрібен, коли каталог дає юридичну назву (HAS4 Technologies), а Google - бренд (HolDeinePlakette.de).
    """
    host = (urlsplit(website).hostname or "").lower().removeprefix("www.")
    brand = re.sub(r"[^a-z0-9]", "", host.split(".")[0])
    by_brand = len(brand) >= 6 and brand not in GENERIC and brand in re.sub(r"[^a-z0-9]", "", place_name.lower())
    return by_brand or bool(_tokens(catalog_name) & _tokens(place_name))


def place_matches(name: str, address: str, place_name: str, place_address: str) -> bool:
    """Name and house number match; a purely generic Google name (e.g. "KÜS Kfz-Prüfstelle") needs the same street."""
    if not house_number_matches(address, place_address):
        return False
    same_street = bool(_tokens(address.split(",")[0]) & _tokens(place_address))
    return name_matches(name, place_name) or (not _tokens(place_name) and same_street)


def house_number_matches(catalog_address: str, place_address: str) -> bool:
    """Перше число каталожної адреси (номер будинку) є в адресі Google; "Nord A5" дає 5."""
    match = re.search(r"(\d+[a-z]?)\b", catalog_address.lower().split(",")[0])
    # Not preceded by a digit, so Google's "A12" matches 12 while "112" or postcode digits do not.
    return bool(match) and re.search(rf"(?<!\d){re.escape(match.group(1))}\b", place_address.lower()) is not None


class GoogleClient:
    def __init__(self, key: str, *, http=None, places_batch: int = 5, places_max: int = 10, streetview_max: int = 3,
                 max_image_requests: int = 120, place_max_m: float = 300, pano_max_m: float = 60,
                 max_errors_in_row: int = 3, cache_dir: Path | None = None) -> None:
        self._key = key
        self._http = http or _urllib_http
        self.cache_dir = cache_dir
        self.cache_hits = 0
        self.places_batch, self.places_max, self.streetview_max = places_batch, places_max, streetview_max
        self.max_image_requests = max_image_requests
        self.place_max_m, self.pano_max_m, self.max_errors = place_max_m, pano_max_m, max_errors_in_row
        self.image_requests = 0
        self.search_requests = 0
        self.metadata_requests = 0
        self.stopped = ""
        self._errors = 0
        self._lock = threading.Lock()
        self._by_place: dict[tuple[str, bool], list[RawPhoto]] = {}
        self._found: dict[str, tuple[PlaceMatch, dict | None]] = {}

    def _cache_file(self, method: str, url: str, headers: dict | None, body: bytes | None) -> Path | None:
        """Cache path from the request without the API key (field mask and body included)."""
        if self.cache_dir is None:
            return None
        parts = urllib.parse.urlsplit(url)
        query = urllib.parse.urlencode([p for p in urllib.parse.parse_qsl(parts.query) if p[0] != "key"])
        mask = (headers or {}).get("X-Goog-FieldMask", "")
        request = "\n".join([method, parts._replace(query=query).geturl(), mask, (body or b"").decode()])
        return self.cache_dir / f"{hashlib.sha256(request.encode()).hexdigest()}.bin"

    def _call(self, method: str, url: str, *, headers=None, body=None, images: bool = False) -> bytes:
        file = self._cache_file(method, url, headers, body)
        if file and file.exists():
            with self._lock:
                self.cache_hits += 1
            return file.read_bytes()
        data = self._paid_call(method, url, headers=headers, body=body, images=images)
        if file:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(data)
        return data

    def _paid_call(self, method: str, url: str, *, headers=None, body=None, images: bool = False) -> bytes:
        with self._lock:
            if self.stopped:
                raise GoogleError(self.stopped)
            if images and self.image_requests >= self.max_image_requests:
                self.stopped = f"Google image request ceiling reached ({self.max_image_requests})"
                raise GoogleError(self.stopped)
            self.image_requests += images
        status, data = self._http(method, url, headers, body)
        with self._lock:
            self._errors = 0 if status == 200 else self._errors + 1
            if self._errors >= self.max_errors:
                self.stopped = f"Google disabled after {self._errors} consecutive errors (last HTTP {status})"
        if status != 200:
            raise GoogleError(f"HTTP {status}")
        return data

    def _signed(self, base: str, **params) -> str:
        return f"{base}?{urllib.parse.urlencode({**params, 'key': self._key})}"

    def find_place(self, seed: dict) -> tuple[PlaceMatch, dict | None]:
        """Один Text Search (Pro); приймає місце лише за збігом назви, номера й відстані."""
        body = {"textQuery": f"{seed['company_name']}, {seed['address']}", "pageSize": 5, "languageCode": "de",
                "locationBias": {"circle": {"center": {"latitude": seed["lat"], "longitude": seed["lon"]}, "radius": 500.0}}}
        headers = {"X-Goog-Api-Key": self._key, "X-Goog-FieldMask": FIELD_MASK, "Content-Type": "application/json"}
        self.search_requests += 1
        places = json.loads(self._call("POST", PLACES_SEARCH, headers=headers, body=json.dumps(body).encode())).get("places", [])
        reasons = []
        for place in places:
            name = place.get("displayName", {}).get("text", "")
            point = place.get("location", {})
            meters = distance_m(float(seed["lat"]), float(seed["lon"]), point.get("latitude", 0), point.get("longitude", 0))
            if not name_matches(seed["company_name"], name, seed.get("website", "")):
                reasons.append(f"{name}: name differs")
            elif not house_number_matches(seed["address"], place.get("formattedAddress", "")):
                reasons.append(f"{name}: house number differs")
            elif meters > self.place_max_m:
                reasons.append(f"{name}: {meters:.0f} m from catalog point")
            else:
                note = f"Accepted '{name}', {place.get('formattedAddress', '')}; {meters:.0f} m from catalog point."
                return PlaceMatch(place["id"], point["latitude"], point["longitude"], note), place
        return PlaceMatch(note="No acceptable Google place: " + ("; ".join(reasons) or "no results")), None

    def locate(self, name: str, address: str, near: tuple[float, float], radius_m: float) -> tuple[float, float, str] | str:
        """Координати станції за назвою й адресою: один Text Search; повертає (lat, lon, note) або причину відмови."""
        body = {"textQuery": f"{name}, {address}", "pageSize": 5, "languageCode": "de",
                "locationBias": {"circle": {"center": {"latitude": near[0], "longitude": near[1]}, "radius": min(radius_m, 50_000.0)}}}
        headers = {"X-Goog-Api-Key": self._key, "X-Goog-FieldMask": "places.id,places.displayName,places.formattedAddress,places.location",
                   "Content-Type": "application/json"}
        self.search_requests += 1
        places = json.loads(self._call("POST", PLACES_SEARCH, headers=headers, body=json.dumps(body).encode())).get("places", [])
        for place in places:
            place_name = place.get("displayName", {}).get("text", "")
            if place_matches(name, address, place_name, place.get("formattedAddress", "")):
                point = place["location"]
                return point["latitude"], point["longitude"], f"Google Places '{place_name}', {place.get('formattedAddress', '')}"
        top = (f"; Google top result: '{places[0].get('displayName', {}).get('text', '')}', {places[0].get('formattedAddress', '')}"
               if places else "; Google returned no places")
        return "no Google place matches name and house number" + top

    def _places_photos(self, place: dict, start: int, stop: int) -> list[RawPhoto]:
        photos = []
        for item in place.get("photos", [])[start:stop]:
            url = self._signed(PLACES_MEDIA.format(name=item["name"]), maxWidthPx=1024)
            attributions = item.get("authorAttributions", [])
            authors = "; ".join(f"{a.get('displayName', '')} {a.get('uri', '')}".strip() for a in attributions)
            photos.append(RawPhoto("places", self._call("GET", url, images=True),
                                   f"https://www.google.com/maps/search/?api=1&query=Google&query_place_id={place['id']}",
                                   attribution=authors or "Google Maps"))
        return photos

    def _streetview(self, match: PlaceMatch) -> list[RawPhoto]:
        self.metadata_requests += 1
        meta = json.loads(self._call("GET", self._signed(STREETVIEW + "/metadata", location=f"{match.lat},{match.lon}",
                                                         radius=50, source="outdoor")))
        # User-uploaded photospheres pass source=outdoor yet can show a neighbour's interior; keep Google's own.
        if meta.get("status") != "OK" or "Google" not in meta.get("copyright", ""):
            return []
        pano = meta["location"]
        if distance_m(pano["lat"], pano["lng"], match.lat, match.lon) > self.pano_max_m:
            return []
        base = bearing(pano["lat"], pano["lng"], match.lat, match.lon)
        link = f"https://www.google.com/maps/@?api=1&map_action=pano&viewpoint={pano['lat']},{pano['lng']}&pano={meta['pano_id']}"
        shots = []
        for offset in (0, -35, 35)[:self.streetview_max]:
            url = self._signed(STREETVIEW, size="640x640", pano=meta["pano_id"], heading=round((base + offset) % 360),
                               fov=90, pitch=0, return_error_code="true")
            shots.append(RawPhoto("streetview", self._call("GET", url, images=True), link,
                                  attribution="Google Street View", captured=meta.get("date", "")))
        return shots

    def photos_for(self, seed: dict, more: bool = False) -> tuple[PlaceMatch, list[RawPhoto]]:
        """Photos in two batches: first Places 1..batch plus Street View; `more` adds Places batch+1..max.

        No place match means no image requests. The same place is fetched once per batch.
        """
        with self._lock:
            found = self._found.get(seed["location_id"])
        if found is None:
            found = self.find_place(seed)
            with self._lock:
                self._found[seed["location_id"]] = found
        match, place = found
        if place is None:
            return match, []
        with self._lock:
            cached = self._by_place.get((match.place_id, more))
        if cached is None:
            cached = (self._places_photos(place, self.places_batch, self.places_max) if more
                      else self._places_photos(place, 0, self.places_batch) + self._streetview(match))
            with self._lock:
                self._by_place[(match.place_id, more)] = cached
        return match, cached
