"""TEST_: синтетичний набір для перевірки сайту. Пише лише в явно вказану теку поза data/.

Запуск: uv run python tests/site_fixture.py OUTDIR  (потім: uv run stations serve --data OUTDIR)
"""

import csv
import sys
from pathlib import Path

from PIL import Image, ImageDraw

from stations.schema import COLUMNS

NOW = "2026-12-04T10:00:00+00:00"
BASE = {"run_id": "TEST_run", "collected_at": NOW, "model": "TEST_model"}


def station(loc, company, org, name, lat, lon, **extra):
    row = {**BASE, "row_type": "station", "location_id": loc, "company_id": company, "organization": org,
           "catalog_url": f"https://catalog.test/{loc}", "website": f"https://{company.removeprefix('dom-')}",
           "distance_to_center_km": "12.5", "company_name": name, "company_name_src": "https://x.test/impressum",
           "company_name_quote": name, "address": f"TEST_Straße {loc[-1]}, 93000 TEST_City", "address_src": "https://x.test/a",
           "lat": lat, "lon": lon, "coord_source": "catalog", "collection_status": "ok", "klassifizierung": ""}
    row.update(extra)
    return row


def nearby(target, n, category, minutes, km, lat, lon, **extra):
    row = {**BASE, "row_type": "nearby", "target_id": target, "nb_category": category, "nb_name": f"TEST_{category}_{n}",
           "nb_address": f"TEST_Weg {n}", "nb_lat": lat, "nb_lon": lon, "nb_osm_ref": f"node/{n}", "straight_km": km,
           "drive_minutes": minutes, "drive_km": round(km * 1.3, 1) if minutes != "" else "",
           "within_filter": "" if minutes == "" else str(float(minutes) <= 15).lower(), "routing_source": "TEST_osrm",
           "osm_retrieved_at": NOW, "data_license": "ODbL OpenStreetMap contributors"}
    row.update(extra)
    return row


def photo(loc, pid, source, role, desc, **extra):
    return {**BASE, "row_type": "photo", "location_id": loc, "photo_id": f"{loc}-{pid}", "photo_source": source,
            "photo_file": f"photos/{loc}/{loc}-{pid}.jpg", "photo_src_url": "https://x.test/img", "photo_role": role,
            "photo_description": desc, "photo_retrieved_at": NOW, **extra}


def person(company, name, role, conf):
    return {**BASE, "row_type": "person", "company_id": company, "person_name": name, "person_role": role,
            "person_src": "https://x.test/team", "person_quote": f"{name}, {role}", "person_confidence": conf}


def rows():
    a = "dom-brettner.test"
    result = [
        station("TEST-A1", a, "GTÜ", "TEST_ Brettner Sachverständigenbüro GmbH", 49.10, 11.97, n_locations=2,
                n_locations_basis="listed_addresses", n_locations_src="https://x.test/standorte", n_locations_quote="Zwei Standorte",
                n_locations_catalog_seen=2, pti="yes", pti_src="https://x.test/l", pti_quote="Hauptuntersuchung",
                sga="yes", sga_src="https://x.test/l", sga_quote="Unfallgutachten", employees=10, employees_basis="team_list_count",
                employees_confidence="medium", employees_src="https://x.test/team", employees_note="10 named on the team page.",
                lanes=3, lanes_basis="photo_estimate", lanes_confidence="low", lanes_src="https://x.test/img",
                lanes_note="Three gates visible on the facade.", lanes_photo_ids="TEST-A1-web1;TEST-A1-places1",
                employees_photo_ids="", phone="+49 9473 0000", phone_src="https://x.test/kontakt", phone_quote="Tel. +49 9473 0000",
                email="info@brettner.test", email_src="https://x.test/kontakt", email_quote="info@brettner.test",
                opening_hours="Tue, Thu 14:00-17:30", opening_hours_src="https://x.test/kontakt",
                opening_hours_quote="Di, Do 14:00-17:30", place_id="TESTPLACE", place_lat=49.1001, place_lon=11.9701,
                place_match_note="Accepted TEST place; 40 m from catalog point.", notes="TEST note: facade shows gates only."),
        station("TEST-A2", a, "GTÜ", "TEST_ Brettner Sachverständigenbüro GmbH", 49.05, 12.20, n_locations=2,
                n_locations_basis="listed_addresses", n_locations_catalog_seen=2, pti="yes", pti_src="https://x.test/l",
                pti_quote="Hauptuntersuchung", employees=10, employees_basis="team_list_count", employees_confidence="medium",
                employees_src="https://x.test/team", employees_note="10 named on the team page.", lanes_basis="not_found"),
        station("TEST-B1", "dom-nordwerk.test", "KÜS", "TEST_ Nordwerk GmbH", 49.20, 12.30, n_locations=1, n_locations_basis="stated",
                n_locations_src="https://x.test/s", n_locations_quote="Ein Standort", sga="yes", sga_src="https://x.test/l",
                sga_quote="Wertgutachten", gga="yes", gga_src="https://x.test/l", gga_quote="Gerichtsgutachten", employees=2,
                employees_basis="team_photo_count", employees_confidence="low", employees_src="https://x.test/img",
                employees_note="Two people visible on the team photo.", lanes=2, lanes_basis="stated_number", lanes_confidence="high",
                lanes_src="https://x.test/l", lanes_note="Site states two lanes.", employees_photo_ids="TEST-B1-web1",
                collection_status="partial", notes="TEST: opening hours need JavaScript."),
        station("TEST-C1", "dom-fehler.test", "TÜV NORD", "", 48.95, 12.00, collection_status="error", error="TEST: budget exhausted"),
        station("TEST-D1", "no-website-TEST-D1", "FSP", "TEST_ Ohne Website", 49.00, 12.40, collection_status="no_website", website=""),
    ]
    result += [photo("TEST-A1", "web1", "website", "facade", "Facade with three gates."),
               photo("TEST-A1", "places1", "places", "lanes", "Interior with two bays.", photo_attribution="TEST Author https://x.test/u"),
               photo("TEST-A1", "streetview1", "streetview", "surroundings", "Street view of the road.", photo_captured="2023-05",
                     photo_attribution="Google Street View"),
               photo("TEST-A1", "places2", "places", "unrelated", "Neighbouring bakery."),
               photo("TEST-B1", "web1", "website", "employees", "Team photo with two people.")]
    result += [person(a, "TEST_Max Muster", "Managing director", "high"), person(a, "TEST_Erika Beispiel", "Vehicle assessor", "medium")]
    result += [nearby("TEST-A1", 1, "workshop", 6.2, 3.1, 49.11, 11.99), nearby("TEST-A1", 2, "dealer", 11.9, 6.0, 49.13, 12.00),
               nearby("TEST-A1", 3, "tuev_sued_osm", 14.99, 9.0, 49.15, 11.90), nearby("TEST-A1", 4, "competitor_station", 15.0, 9.5, 49.12, 11.88),
               nearby("TEST-A1", 5, "workshop", 22.4, 13.0, 49.19, 12.10), nearby("TEST-A1", 6, "dealer", "", 7.0, 49.14, 12.05,
                                                                                  notes="TEST: no route returned"),
               nearby("TEST-B1", 7, "workshop", 4.0, 2.0, 49.21, 12.31)]
    return result


def write_photo(path: Path, label: str, color: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (640, 420), color)
    ImageDraw.Draw(image).text((20, 20), label, fill="white")
    image.save(path, format="JPEG")


def build(out: Path) -> None:
    if out.resolve() == (Path(__file__).resolve().parents[1] / "data").resolve():
        raise SystemExit("Refusing to write synthetic data into data/")
    out.mkdir(parents=True, exist_ok=True)
    data = rows()
    with (out / "stations.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=COLUMNS, restval="")
        writer.writeheader()
        writer.writerows(data)
    colors = {"website": "#6a8", "places": "#58b", "streetview": "#b85"}
    for row in data:
        if row["row_type"] == "photo":
            write_photo(out / row["photo_file"], f"TEST {row['photo_id']}", colors[row["photo_source"]])
    print(f"Wrote {len(data)} synthetic rows to {out}")


if __name__ == "__main__":
    build(Path(sys.argv[1]))
