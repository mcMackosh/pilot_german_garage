"""Official network catalogs as the base of every station (CLAUDE.md, section 6).

KÜS: the public partner API (JSON, coordinates, on-site flag, licensee code).
GTÜ: partner pages from the official sitemap; each page carries JSON-LD with the
address, coordinates and the services of that location. The GTÜ search API needs
authorisation and is not used. Facts taken from a catalog page win over the website.
"""

import json
import re
import time
import urllib.error
import urllib.request
from collections import Counter
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from stations.discovery import haversine, make_seed
from stations.web import USER_AGENT, _pace, when_not_busy

KUES_API = "https://webservice.kues.de/api/kues/partnersuche?plz={plz}"
GTUE_SITEMAP = "https://www.gtue.de/de/sitemap.xml"
TUEV_NORD_LIST = "https://www.tuev-nord.de/de/stationen/liste-aller-stationen/"
GATEWAY_ERRORS = {502, 503, 504}
FREE_MAIL = {"gmx.de", "gmx.net", "web.de", "gmail.com", "t-online.de", "yahoo.de", "outlook.de", "hotmail.com", "freenet.de"}
PTI = re.compile(r"Hauptuntersuchung", re.IGNORECASE)
SGA = re.compile(r"Schadengutachten|Unfallgutachten|Fahrzeugbewertung|Wertgutachten", re.IGNORECASE)
GGA = re.compile(r"Gericht|Unfallrekonstruktion|Forensik", re.IGNORECASE)


def get(url: str, data: bytes | None = None, retry_wait: float = 15) -> str:
    """One polite request (one per second per host, fixed User-Agent).

    A gateway error (502/503/504, seen intermittently on GTÜ) is retried once after ``retry_wait`` seconds.
    """
    for attempt in (1, 2):
        _pace(urlsplit(url).hostname)
        request = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                return response.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            if attempt == 2 or error.code not in GATEWAY_ERRORS:
                raise
        time.sleep(retry_wait)


def final_url(url: str) -> str:
    """Where the operator's own domain redirects (e.g. an email domain to the real website); unchanged on error."""
    _pace(urlsplit(url).hostname)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT}, method="HEAD")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.url
    except (OSError, ValueError):
        return url


def slug(text: str) -> str:
    text = text.lower().translate(str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}))
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


def website(url: str | None, email: str | None) -> str:
    """The catalog's homepage, else the domain of the catalog email unless it is a free-mail domain."""
    if url and url.strip():
        url = url.strip()
        return url if url.startswith("http") else "https://" + url
    domain = (email or "").rpartition("@")[2].strip().lower()
    return f"https://{domain}/" if domain and domain not in FREE_MAIL else ""


def fact(value: str, src: str, quote: str) -> dict:
    return {"value": value, "src": src, "quote": quote[:200]}


def kues_stations(plz: str, fetch=get) -> list[dict]:
    """On-site KÜS stations (pruefungvorortmoeglich=1) near a postcode; locations counted per licensee."""
    url = KUES_API.format(plz=plz)
    records = [r for r in json.loads(fetch(url)) if r.get("pruefungvorortmoeglich") == "1"]
    per_licensee = Counter(r["lizenznehmer"] for r in records)
    # One licensee is one operator: a record without homepage or email uses its sibling's website.
    sites = {}
    for r in records:
        sites[r["lizenznehmer"]] = sites.get(r["lizenznehmer"]) or website(r.get("http"), r.get("email"))
    seeds = []
    for r in records:
        name = " ".join(filter(None, [r["name"], (r.get("zusatz") or "").strip()])).strip()
        address = f"{r['strasse']}, {r['plz']} {r['ort']}"
        # The API URL is shared by all records; the fragment keeps each catalog entry distinct.
        seed = make_seed("KÜS", str(r["adressid"]), f"{url}#adressid={r['adressid']}", name, address,
                         r["lat"], r["lon"], sites[r["lizenznehmer"]])
        quote = f"{name}, {address}"
        # The on-site flag is what makes this record a target station, so it is also the PTI evidence.
        seed["catalog"] = {"pti": fact("yes", seed["catalog_url"], '"pruefungvorortmoeglich": "1"'),
                           "phone": fact(r["tel1"], url, r["tel1"]) if r.get("tel1") else None,
                           "email": fact(r["email"], url, r["email"]) if r.get("email") else None}
        seed["n_locations_catalog_seen"] = per_licensee[r["lizenznehmer"]]
        seed["catalog_note"] = (f"KÜS partner API: on-site inspection (pruefungvorortmoeglich=1), licensee {r['lizenznehmer']} "
                                f"with {per_licensee[r['lizenznehmer']]} on-site stations in this result; quote: {quote}")
        seeds.append(seed)
    return seeds


def nearby_towns(center: tuple[float, float], radius_km: float, overpass_url: str, fetch=get) -> set[str]:
    """Slugs of OSM place names (city, town, village) within the radius."""
    query = (f'[out:json][timeout:50];node[place~"^(city|town|village)$"]'
             f"(around:{radius_km * 1000:.0f},{center[0]},{center[1]});out tags;")
    body = when_not_busy(lambda: fetch(overpass_url, urlencode({"data": query}).encode()))
    elements = json.loads(body)["elements"]
    return {slug(e["tags"]["name"]) for e in elements if e.get("tags", {}).get("name")}


def gtue_candidates(sitemap: str, towns: set[str]) -> list[str]:
    """Partner pages whose URL slug ends with a nearby town; distance is checked on the page itself."""
    pages = re.findall(r"<loc>(https://www\.gtue\.de/standorte/([a-z0-9-]+)/\d+)</loc>", sitemap)
    return [url for url, name in pages if any(name.endswith("-" + town) for town in towns)]


def parse_gtue(html: str, url: str) -> dict | None:
    """Seed from a GTÜ partner page (JSON-LD); None without on-site inspection or coordinates."""
    soup = BeautifulSoup(html, "html.parser")
    block = soup.find("script", type="application/ld+json")
    if block is None:
        return None
    data = json.loads(block.string)
    for tag in soup(["script", "style", "nav", "header", "footer", "noscript"]):
        tag.decompose()
    text = " ".join(soup.get_text(" ", strip=True).split())
    geo, place = data.get("geo") or {}, data.get("address") or {}
    if "Prüfung vor Ort" not in text or not geo.get("latitude"):
        return None
    address = f"{place.get('streetAddress', '')}, {place.get('postalCode', '')} {place.get('addressLocality', '')}"
    email = next((a["href"][7:] for a in soup.find_all("a", href=True) if a["href"].startswith("mailto:")), "")
    phone = next((a.get_text(strip=True) or a["href"][4:] for a in soup.find_all("a", href=True) if a["href"].startswith("tel:")), "")
    services = [item["itemOffered"]["name"] for group in data.get("hasOfferCatalog", {}).get("itemListElement", [])
                for item in group.get("itemListElement", [])]
    name = re.sub(r"\s+GTÜ Prüfstelle\s*$", "", data["name"].strip())
    seed = make_seed("GTÜ", url.rstrip("/").rsplit("/", 1)[1], url, name, address, geo["latitude"], geo["longitude"],
                     website(None, email))
    hours = re.search(r"Öffnungszeiten (.{5,200}?)(?: Wir erinnern| Jetzt anmelden|$)", text)
    seed["catalog"] = {
        "pti": next((fact("yes", url, s) for s in services if PTI.search(s)), None),
        "sga": next((fact("yes", url, s) for s in services if SGA.search(s)), None),
        "gga": next((fact("yes", url, s) for s in services if GGA.search(s)), None),
        "phone": fact(phone, url, phone) if phone else None,
        "email": fact(email, url, email) if email else None,
        "opening_hours": fact(hours.group(1), url, hours.group(1)) if hours else None,
    }
    seed["catalog_note"] = "GTÜ partner page: on-site inspection ('Prüfung vor Ort'); services listed for this location."
    return seed


def gtue_stations(center: tuple[float, float], radius_km: float, overpass_url: str, fetch=get) -> list[dict]:
    towns = nearby_towns(center, radius_km, overpass_url, fetch)
    seeds = []
    for url in gtue_candidates(fetch(GTUE_SITEMAP), towns):
        seed = parse_gtue(fetch(url), url)
        if seed and haversine(seed["lat"], seed["lon"], center) <= radius_km:
            seeds.append(seed)
    counts = Counter(seed["company_id"] for seed in seeds if seed["website"])
    for seed in seeds:
        seed["n_locations_catalog_seen"] = counts.get(seed["company_id"], 1)
    return seeds


def _section(heading):
    """Elements after a heading up to the next h2."""
    for element in heading.find_all_next():
        if element.name == "h2":
            return
        yield element


def _text(element) -> str:
    return " ".join(element.get_text(" ", strip=True).replace("\xad", "").split())


def parse_tuev_nord(html: str, url: str) -> dict | None:
    """Seed from a TÜV NORD partner station page; None without HU on site or coordinates.

    The page's own map key is never read: only the station's coordinates.
    """
    soup = BeautifulSoup(html, "html.parser")
    h2 = {_text(h): h for h in soup.find_all("h2")}
    company = re.search(r"\((.+)\)\s*$", _text(soup.find("h1")))
    places = soup.find(attrs={"data-googlemap-locations": True})
    route = soup.find("a", href=re.compile(r"google\.com/maps/dir/"))
    if not (company and places and route and "Unsere Leistungen" in h2):
        return None
    services = []
    for element in _section(h2["Unsere Leistungen"]):
        if element.name == "h3" and _text(element) == "Serviceangebot":
            break
        if element.name == "h4":
            services.append(_text(element))
    if not any(PTI.search(s) for s in services):
        return None
    coords = json.loads(places["data-googlemap-locations"])[0]["coords"]
    street, plz, town = parse_qs(urlsplit(route["href"]).query)["destination"][0].split(",")[-3:]
    link = next((a for a in soup.find_all("a", href=re.compile(r"^https?://"))
                 if _text(a).startswith("Weitere Informationen zum")), None)
    seed = make_seed("TÜV NORD", url.rstrip("/").rsplit("/", 1)[1], url, company.group(1),
                     f"{street.strip()}, {plz.strip()} {town.strip()}", coords["lat"], coords["lng"],
                     link["href"] if link else "")
    hours_section = " ".join(_text(e) for e in _section(h2["Unsere Öffnungszeiten"]) if e.name == "p") \
        if "Unsere Öffnungszeiten" in h2 else ""
    hours = "; ".join(re.findall(r"(?:Montag|Dienstag|Mittwoch|Donnerstag|Freitag|Samstag|Sonntag)\S*\s+"
                                 r"(?:\d{2}:\d{2}–\d{2}:\d{2}(?: und \d{2}:\d{2}–\d{2}:\d{2})*|geschlossen)", hours_section))
    seed["catalog"] = {
        "pti": next((fact("yes", url, s) for s in services if PTI.search(s)), None),
        "sga": next((fact("yes", url, s) for s in services if SGA.search(s)), None),
        "gga": next((fact("yes", url, s) for s in services if GGA.search(s)), None),
        "opening_hours": fact(hours, url, hours) if hours else None,
    }
    others = next((h for t, h in h2.items() if t.startswith("Passende Leistungen")), None)
    seen = {a["href"] for a in _section(others) if a.name == "a" and a.get("href", "").startswith("/de/stationen/")} if others else set()
    seed["n_locations_catalog_seen"] = 1 + len(seen)
    seed["catalog_note"] = (f"TÜV NORD partner page: HU on site; services listed for this location; "
                            f"the page lists {len(seen)} other stations of this operator.")
    return seed


def tuev_nord_stations(center: tuple[float, float], radius_km: float, overpass_url: str, fetch=get) -> list[dict]:
    """Partner stations (operator name in brackets) whose town is near, checked by page coordinates."""
    towns = nearby_towns(center, radius_km, overpass_url, fetch)
    soup = BeautifulSoup(fetch(TUEV_NORD_LIST), "html.parser")
    seeds = []
    for a in soup.find_all("a", href=re.compile(r"^/de/stationen/[a-z0-9-]+/$")):
        town = re.match(r"(.+?)\s*\(.+\)\s*$", _text(a))
        if not town or not any(slug(town.group(1)) == t or slug(town.group(1)).startswith(t + "-") for t in towns):
            continue
        url = urljoin(TUEV_NORD_LIST, a["href"])
        seed = parse_tuev_nord(fetch(url), url)
        if seed and haversine(seed["lat"], seed["lon"], center) <= radius_km:
            seeds.append(seed)
    return seeds


def catalog_seeds(center: tuple[float, float], radius_km: float, limit: int, *, plz: str, overpass_url: str,
                  fetch=get, resolve=final_url) -> tuple[list[dict], list[str]]:
    """Nearest on-site stations of KÜS, GTÜ and TÜV NORD with a website, up to limit; notes say what was left out."""
    seeds, notes = [], []
    for label, load in (("KÜS", lambda: kues_stations(plz, fetch)),
                        ("GTÜ", lambda: gtue_stations(center, radius_km, overpass_url, fetch)),
                        ("TÜV NORD", lambda: tuev_nord_stations(center, radius_km, overpass_url, fetch))):
        try:
            found = load()
        except (OSError, ValueError, KeyError) as error:
            notes.append(f"{label} catalog unavailable: {error}")
            continue
        notes.append(f"{label} catalog: {len(found)} on-site stations")
        seeds += found
    for seed in seeds:
        seed["distance_to_center_km"] = round(haversine(seed["lat"], seed["lon"], center), 2)
    inside = sorted((s for s in seeds if s["distance_to_center_km"] <= radius_km), key=lambda s: s["distance_to_center_km"])
    picked = inside[:limit]
    without = [s for s in picked if not s["website"]]
    if without:
        notes.append("No operator website in the catalog, catalog data only: " + "; ".join(s["company_name"] for s in without))
    resolved = {site: resolve(site) for site in {s["website"] for s in picked if s["website"]}}
    for seed in (s for s in picked if s["website"]):
        target = resolved[seed["website"]]
        if urlsplit(target).hostname != urlsplit(seed["website"]).hostname:
            notes.append(f"{seed['company_name']}: {seed['website']} redirects to {target}; using it")
            seed.update(website=target, company_id="dom-" + urlsplit(target).hostname.removeprefix("www."))
    return picked, notes
