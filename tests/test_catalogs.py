"""Official catalogs on synthetic TEST_ responses (no network)."""
import json

from stations import catalogs
from stations.agents import apply_catalog

CENTER = (49.0, 12.0)


def kues_record(adressid, licensee, lat=49.0, http=None, email=None, onsite="1"):
    return {"adressid": adressid, "lizenznehmer": licensee, "name": f"TEST_Büro {licensee}", "zusatz": "",
            "strasse": f"TEST_Straße {adressid}", "plz": "93047", "ort": "TEST_Stadt", "lat": str(lat), "lon": "12.0",
            "tel1": "0941-1", "email": email, "http": http, "pruefungvorortmoeglich": onsite}


GTUE_PAGE = """<html><head><script type="application/ld+json">{json}</script></head><body>
<nav>Menü</nav><main><h1>TEST_Prüfbüro</h1><p>Prüfung vor Ort</p>
<a href="tel:+49941">0941 123</a><a href="mailto:info@test-pruef.example">mail</a>
<h2>Öffnungszeiten</h2><p>Mo.-Fr. 08.00-12.00 Uhr</p><p>Jetzt anmelden</p></main></body></html>"""


def gtue_page(lat="49.01", on_site=True, services=("Hauptuntersuchung Pkw", "Unfallschadengutachten")):
    data = {"name": "TEST_Prüfbüro GmbH GTÜ Prüfstelle  ",
            "address": {"streetAddress": "TEST_Weg 1", "postalCode": "93047", "addressLocality": "TEST_Stadt"},
            "geo": {"latitude": lat, "longitude": "12.0"},
            "hasOfferCatalog": {"itemListElement": [{"itemListElement": [{"itemOffered": {"name": s}} for s in services]}]}}
    page = GTUE_PAGE.replace("{json}", json.dumps(data))
    return page if on_site else page.replace("Prüfung vor Ort", "")


def test_kues_keeps_on_site_only_and_shares_licensee_website():
    records = [kues_record(1, "I1", http="www.test-a.example"), kues_record(2, "I1", lat=49.1),
               kues_record(3, "I2", email="x@gmx.de"), kues_record(4, "I3", onsite="0", http="test-c.example")]
    seeds = catalogs.kues_stations("93047", fetch=lambda url: json.dumps(records))
    assert [s["location_id"] for s in seeds] == ["kues-1", "kues-2", "kues-3"]
    assert seeds[1]["website"] == "https://www.test-a.example" and seeds[1]["company_id"] == seeds[0]["company_id"]
    assert seeds[2]["website"] == ""  # free-mail domain is not an operator website
    assert seeds[0]["n_locations_catalog_seen"] == 2 and seeds[2]["n_locations_catalog_seen"] == 1
    assert len({s["catalog_url"] for s in seeds}) == 3  # one shared API URL would merge stations


def test_kues_on_site_flag_is_pti_evidence():
    seed = catalogs.kues_stations("93047", fetch=lambda url: json.dumps([kues_record(1, "I1")]))[0]
    assert seed["catalog"]["pti"] == {"value": "yes", "src": seed["catalog_url"], "quote": '"pruefungvorortmoeglich": "1"'}
    assert "sga" not in seed["catalog"]  # the API says nothing about appraisals


def test_gtue_page_gives_location_services_and_contacts():
    seed = catalogs.parse_gtue(gtue_page(), "https://www.gtue.de/standorte/test-pruefbuero-test-stadt/000000001")
    assert seed["location_id"] == "gtue-000000001" and seed["company_name"] == "TEST_Prüfbüro GmbH"
    assert seed["website"] == "https://test-pruef.example/"
    assert seed["catalog"]["pti"]["quote"] == "Hauptuntersuchung Pkw"
    assert seed["catalog"]["sga"]["value"] == "yes" and seed["catalog"]["gga"] is None
    assert seed["catalog"]["opening_hours"]["value"] == "Mo.-Fr. 08.00-12.00 Uhr"


def test_gtue_page_without_on_site_inspection_is_skipped():
    assert catalogs.parse_gtue(gtue_page(on_site=False), "https://www.gtue.de/standorte/x/1") is None


def test_gtue_candidates_match_town_suffix_only():
    sitemap = ("<loc>https://www.gtue.de/standorte/buero-a-test-stadt/1</loc>"
               "<loc>https://www.gtue.de/standorte/buero-b-andere/2</loc>"
               "<loc>https://www.gtue.de/de/test-stadt</loc>")
    assert catalogs.gtue_candidates(sitemap, {"test-stadt"}) == ["https://www.gtue.de/standorte/buero-a-test-stadt/1"]


def test_catalog_seeds_sorts_by_distance_keeps_websiteless_and_drops_far():
    records = [kues_record(1, "I1", lat=49.2, http="test-far.example"), kues_record(2, "I2", lat=49.01, http="test-near.example"),
               kues_record(3, "I3", lat=49.02), kues_record(4, "I4", lat=50.0, http="test-out.example")]
    overpass = json.dumps({"elements": [{"tags": {"name": "TEST Stadt"}}]})
    sitemap = "<loc>https://www.gtue.de/standorte/pruef-test-stadt/7</loc>"

    def fetch(url, data=None):
        if "kues" in url:
            return json.dumps(records)
        if data is not None:
            return overpass
        return sitemap if url == catalogs.GTUE_SITEMAP else gtue_page(lat="49.05")

    seeds, notes = catalogs.catalog_seeds(CENTER, 40, 10, plz="93047", overpass_url="https://overpass.test", fetch=fetch,
                                          resolve=lambda url: "https://www.test-real.example/" if "near" in url else url)
    # A station without a website stays, with catalog data only (written as no_website).
    assert [s["location_id"] for s in seeds] == ["kues-2", "kues-3", "gtue-7", "kues-1"]
    assert seeds[1]["website"] == ""
    assert any("No operator website" in n and "I3" in n for n in notes)
    near = seeds[0]
    assert near["website"] == "https://www.test-real.example/" and near["company_id"] == "dom-test-real.example"
    assert any("redirects to" in n for n in notes)


def test_catalog_facts_win_and_contradiction_goes_to_notes():
    seed = {"catalog_url": "https://test.example/catalog", "organization": "KÜS", "catalog_note": "TEST_catalog note",
            "n_locations_catalog_seen": 4,
            "catalog": {"phone": catalogs.fact("0941-1", "https://test.example/catalog", "0941-1"), "gga": None}}
    row = {"phone": "0941-999", "phone_src": "https://test.example/site", "n_locations": "3", "gga": "yes", "notes": "agent"}
    apply_catalog(row, seed)
    assert row["phone"] == "0941-1" and row["phone_src"] == "https://test.example/catalog"
    assert row["gga"] == "yes"  # the catalog said nothing about it
    assert row["n_locations"] == "3" and "catalog alone lists 4" in row["notes"]  # regional count is a lower bound only
    assert row["notes"].startswith("TEST_catalog note") and "catalog value kept" in row["notes"] and row["notes"].endswith("agent")


def test_catalog_count_never_fills_n_locations():
    row = {"n_locations": None, "notes": ""}
    apply_catalog(row, {"catalog_url": "u", "organization": "KÜS", "n_locations_catalog_seen": 2})
    assert row["n_locations"] is None and row["notes"] == ""


def test_overpass_capacity_error_is_retried(monkeypatch):
    import urllib.error

    monkeypatch.setattr("stations.web.BUSY_WAIT", 0)
    answers = [urllib.error.HTTPError("u", 502, "at capacity", None, None), json.dumps({"elements": [{"tags": {"name": "TEST Ort"}}]})]

    def fetch(url, data=None):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    assert catalogs.nearby_towns(CENTER, 10, "https://overpass.test", fetch) == {"test-ort"}


TUEV_NORD_LIST = """<main><a href="/de/stationen/test-stadt-test-pruefbuero-gmbh/">TEST_Stadt (TEST_Prüfbüro GmbH)</a>
<a href="/de/stationen/test-stadt/">TEST_Stadt</a>
<a href="/de/stationen/fern-test-pruefbuero-gmbh/">Fern (TEST_Prüfbüro GmbH)</a></main>"""


def tuev_nord_page(services=("Hauptuntersuchung (HU) inkl. Abgasuntersuchung (AU)", "TÜV NORD Schadengutachten"), lat=49.01):
    items = "".join(f"<h4>{s}</h4><p>TEST_text</p>" for s in services)
    places = json.dumps([{"name": "TEST_Stadt (TEST_Prüfbüro GmbH)", "coords": {"lat": lat, "lng": 12.0}}])
    return f"""<main><h1>TEST_Stadt (TEST_Prüfbüro GmbH)</h1>
<a href="https://www.google.com/maps/dir/?api=1&amp;destination=T%C3%9CV+NORD+Station+TEST_Stadt%2CTEST_Weg+1%2C93047%2CTEST_Stadt">Route</a>
<div data-googlemap-key="TEST_KEY" data-googlemap-locations='{places}'></div>
<h2>Unsere Öffnungszeiten</h2><p>Montag–Freitag</p><p>08:00–12:00 und 13:00–17:00</p>
<h2>Unsere Leistungen</h2><h3>Haupt-Dienstleistungen</h3>{items}<h3>Serviceangebot</h3><h4>Terminservice</h4>
<h2>TÜV NORD-Partner</h2><a href="https://test-pruef.example/"> <span> Weitere Informationen zum TEST_Prüfbüro </span> </a>
<h2>Passende Leistungen</h2><a href="/de/stationen/fern-test-pruefbuero-gmbh/">Fern</a></main>"""


def test_tuev_nord_partner_page_gives_services_coordinates_and_website():
    url = "https://www.tuev-nord.de/de/stationen/test-stadt-test-pruefbuero-gmbh/"
    seed = catalogs.parse_tuev_nord(tuev_nord_page(), url)
    assert seed["location_id"] == "tuev-nord-test-stadt-test-pruefbuero-gmbh"
    assert seed["company_name"] == "TEST_Prüfbüro GmbH" and seed["organization"] == "TÜV NORD"
    assert seed["address"] == "TEST_Weg 1, 93047 TEST_Stadt" and seed["lat"] == 49.01
    assert seed["website"] == "https://test-pruef.example/"
    assert seed["catalog"]["pti"]["quote"] == "Hauptuntersuchung (HU) inkl. Abgasuntersuchung (AU)"
    assert seed["catalog"]["sga"]["quote"] == "TÜV NORD Schadengutachten" and seed["catalog"]["gga"] is None
    assert seed["catalog"]["opening_hours"]["value"] == "Montag–Freitag 08:00–12:00 und 13:00–17:00"
    assert seed["n_locations_catalog_seen"] == 2
    assert "TEST_KEY" not in json.dumps(seed)


def test_tuev_nord_without_hu_is_not_a_target():
    assert catalogs.parse_tuev_nord(tuev_nord_page(services=("TÜV NORD Schadengutachten",)), "https://x.example/a/") is None


def test_tuev_nord_takes_partner_stations_in_nearby_towns_only():
    pages = {catalogs.TUEV_NORD_LIST: TUEV_NORD_LIST,
             "https://overpass.example": json.dumps({"elements": [{"tags": {"name": "TEST_Stadt"}}]}),
             "https://www.tuev-nord.de/de/stationen/test-stadt-test-pruefbuero-gmbh/": tuev_nord_page()}
    seeds = catalogs.tuev_nord_stations(CENTER, 50, "https://overpass.example", fetch=lambda url, data=None: pages[url])
    assert [s["location_id"] for s in seeds] == ["tuev-nord-test-stadt-test-pruefbuero-gmbh"]


def test_get_retries_gateway_error_once(monkeypatch):
    import io
    import urllib.error
    from stations import catalogs

    calls = []

    def fake_urlopen(request, timeout):
        calls.append(request.full_url)
        if len(calls) == 1:
            raise urllib.error.HTTPError(request.full_url, 502, "Bad Gateway", {}, None)
        return io.BytesIO(b"TEST_ok")

    monkeypatch.setattr(catalogs.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(catalogs, "_pace", lambda host: None)
    assert catalogs.get("https://test.example/TEST", retry_wait=0) == "TEST_ok" and len(calls) == 2


def test_get_does_not_retry_not_found(monkeypatch):
    import urllib.error
    import pytest
    from stations import catalogs

    calls = []

    def fake_urlopen(request, timeout):
        calls.append(1)
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(catalogs.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(catalogs, "_pace", lambda host: None)
    with pytest.raises(urllib.error.HTTPError):
        catalogs.get("https://test.example/TEST", retry_wait=0)
    assert len(calls) == 1
