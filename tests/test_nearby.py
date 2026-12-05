"""Synthetic TEST_ businesses only; every network request is mocked."""

import csv
from datetime import datetime
from io import BytesIO, StringIO
import json
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import pytest

from stations import nearby
from stations.schema import COLUMNS


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("Tests must not access real APIs")
    monkeypatch.setattr(nearby, "urlopen", blocked)


def station(**overrides):
    return {"location_id": "TEST_target", "lat": "49", "lon": "12", "run_id": "TEST_run", **overrides}


def element(identifier=1, *, kind="node", lat=49.001, lon=12.001, **tags):
    row = {"type": kind, "id": identifier,
           "tags": {"shop": "car_repair", "name": f"TEST_workshop_{identifier}", **tags}}
    coords = {"lat": lat, "lon": lon}
    row.update(coords if kind == "node" else {"center": coords})
    return row



def matrix(seconds, metres):
    """TEST Valhalla sources_to_targets answer for one source."""
    return {"units": "kilometers", "sources_to_targets": [[
        {"time": t, "distance": None if m is None else m / 1000} for t, m in zip(seconds, metres)]]}


def targets(url):
    return json.loads(parse_qs(urlsplit(url).query)["json"][0])["targets"]


def transport(elements, route=None):
    calls = []

    def request(url, *, data=None, timeout=60):
        calls.append((url, data, timeout))
        if data is not None:
            return {"elements": elements}
        if isinstance(route, Exception):
            raise route
        if route is not None:
            return route
        count = len(targets(url))
        return matrix([600] * count, [12500] * count)

    return request, calls


def test_query_parsing_categories_dedup_and_schema():
    workshop = element(**{"addr:street": "TEST_Straße", "addr:housenumber": "2", "addr:postcode": "TEST_123", "addr:city": "TEST_City"})
    duplicate = element(22, kind="way", **workshop["tags"])
    dealer = element(2, kind="way", shop="car", **{"addr:full": "TEST_Dealer address"})
    inspection = element(3, kind="relation", shop="", amenity="vehicle_inspection", name="TEST TÜV SÜD")
    other_inspection = element(4, shop="", amenity="vehicle_inspection", name="TEST TÜV NORD")
    request, calls = transport([workshop, workshop, duplicate, dealer, inspection, other_inspection, element(5, lat=50)])
    rows = nearby.enrich_nearby([station()], request_json=request)
    # TÜV SÜD comes from the region-wide list (tuev_sued_sites), not from the per-target query.
    assert [row["nb_category"] for row in rows] == ["workshop", "dealer", "competitor_station"]
    assert [row["nb_osm_ref"] for row in rows] == ["node/1", "way/2", "node/4"]
    assert rows[0]["nb_address"] == "TEST_Straße 2, TEST_123 TEST_City"
    assert rows[1]["nb_address"] == "TEST_Dealer address"
    assert rows[0]["drive_minutes"] == 10
    assert rows[0]["drive_km"] == 12.5
    assert rows[0]["within_filter"] == "true"
    assert 0.13 < rows[0]["straight_km"] < 0.14
    for row in rows:
        assert row.keys() <= set(COLUMNS)
        assert row["target_id"] == "TEST_target"
        assert row["run_id"] == "TEST_run"
        assert row["data_license"] == "ODbL OpenStreetMap contributors"
        assert datetime.fromisoformat(row["osm_retrieved_at"]).utcoffset().total_seconds() == 0
    stream = StringIO()
    writer = csv.DictWriter(stream, fieldnames=COLUMNS)
    writer.writeheader()
    writer.writerows(rows)
    assert len(list(csv.DictReader(StringIO(stream.getvalue())))) == 3
    assert len(calls) == 2
    query = parse_qs(calls[0][1].decode())["data"][0]
    assert query.count("nwr(around:15000,49.0,12.0)") == 3
    assert '["shop"="car_repair"]' in query and '["shop"="car"]' in query
    assert '["amenity"="vehicle_inspection"]' in query
    assert "out center tags;" in query
    route_url = urlsplit(calls[1][0])
    assert route_url.path == "/sources_to_targets" and "+" not in route_url.query
    query = json.loads(parse_qs(route_url.query)["json"][0])
    assert query["sources"] == [{"lat": 49.0, "lon": 12.0}] and query["costing"] == "auto"
    assert query["targets"][0] == {"lat": 49.001, "lon": 12.001} and len(query["targets"]) == 3


@pytest.mark.parametrize("name", ["TEST TÜV SÜD", "TEST TUV SUD", "TEST TUEV SUED", "TEST tüv-süd Service"])
def test_inspection_requires_tuev_sued_name(name):
    request, _ = transport([element(shop="", amenity="vehicle_inspection", name=name)])
    assert len(nearby.tuev_sued_sites(49.0, 12.0, 15, request_json=request)) == 1


@pytest.mark.parametrize("name", ["TEST GTÜ", "TEST TÜV NORD", "TEST TÜV SÜDwest", "TEST Inspection"])
def test_other_inspections_are_competitors(name):
    request, _ = transport([element(shop="", amenity="vehicle_inspection", name=name)])
    assert nearby.enrich_nearby([station()], request_json=request)[0]["nb_category"] == "competitor_station"


def test_operator_tag_marks_tuev_sued():
    request, _ = transport([element(shop="", amenity="vehicle_inspection", name="TEST Prüfstelle", operator="TÜV SÜD Auto Service GmbH")])
    assert len(nearby.tuev_sued_sites(49.0, 12.0, 15, request_json=request)) == 1


def test_competitor_at_target_is_excluded():
    request, _ = transport([element(shop="", amenity="vehicle_inspection", name="TEST target", lat=49.0003, lon=12.0)])
    assert nearby.enrich_nearby([station()], request_json=request) == []


def test_dedup_name_coordinates_without_address():
    request, _ = transport([element(name="TEST Same"), element(2, kind="way", name="test same", lat=49.001001), element(3, name="TEST Other")])
    assert len(nearby.enrich_nearby([station()], request_json=request)) == 2


def test_boundary_is_inclusive_before_rounding():
    request, _ = transport([element(1), element(2), element(3)], {
        **matrix([900, 900.01, 0], [10000, 10001, 0])})
    rows = nearby.enrich_nearby([station()], request_json=request)
    assert [row["within_filter"] for row in rows] == ["true", "false", "true"]
    assert rows[1]["drive_minutes"] > 15
    assert rows[2]["drive_minutes"] == rows[2]["drive_km"] == 0


def test_custom_filter_radius_endpoints_timeout_and_batches():
    request, calls = transport([element(index) for index in range(5)])
    rows = nearby.enrich_nearby([station()], radius_km=2, max_drive_minutes=5, batch_size=2,
        overpass_url="https://test.invalid/overpass", routing_url="https://test.invalid/valhalla/",
        timeout=17, request_json=request)
    assert len(rows) == 5
    assert all(row["within_filter"] == "false" for row in rows)
    assert all(call[2] == 17 for call in calls)
    assert calls[0][0] == "https://test.invalid/overpass"
    assert "around:2000" in parse_qs(calls[0][1].decode())["data"][0]
    assert [len(targets(call[0])) for call in calls[1:]] == [2, 2, 1]
    assert calls[1][0].startswith("https://test.invalid/valhalla/sources_to_targets?")


def test_default_batch_at_most_50():
    request, calls = transport([element(index) for index in range(51)])
    assert len(nearby.enrich_nearby([station()], request_json=request)) == 51
    assert len(calls) == 3
    assert len(targets(calls[1][0])) == 50


@pytest.mark.parametrize("route", [
    URLError("TEST offline"), HTTPError("https://test.invalid", 429, "TEST limited", {}, None),
    {"error_code": 154, "error": "TEST too far"},
    {"sources_to_targets": []}, matrix([1, 2], [100, 200]),
    matrix([-1], [100]),
    matrix([True], [100]),
    matrix([float("nan")], [100]),
    {**matrix([12], [100]), "units": "miles"},
    {}, None,
])
def test_routing_failures_preserve_candidates(route, capsys):
    request, _ = transport([element()], route)
    if route is None:
        def request(url, *, data=None, timeout=60):
            return {"elements": [element()]} if data is not None else None
    row = nearby.enrich_nearby([station()], request_json=request)[0]
    assert row["drive_minutes"] == row["drive_km"] == row["within_filter"] == ""
    assert "Routing error" in row["notes"]
    assert "routing error" in capsys.readouterr().out


def test_unreachable_null_cell_is_not_zero_or_false(capsys):
    request, _ = transport([element(1), element(2)], {
        **matrix([None, 120], [None, 1500])})
    missing, reachable = nearby.enrich_nearby([station()], request_json=request)
    assert missing["drive_minutes"] == missing["drive_km"] == missing["within_filter"] == ""
    assert "unreachable" in missing["notes"]
    assert reachable["drive_minutes"] == 2
    assert "no driving route" in capsys.readouterr().out


@pytest.mark.parametrize("response", [URLError("TEST offline"), TimeoutError("TEST timeout"),
    HTTPError("https://test.invalid", 504, "TEST unavailable", {}, None),
    ValueError("TEST invalid JSON"), {"remark": "TEST runtime timeout", "elements": []}, {}, None])
def test_overpass_failure_is_explicit_not_no_candidates(response, capsys):
    def request(*args, **kwargs):
        if isinstance(response, Exception):
            raise response
        return response
    assert nearby.enrich_nearby([station()], request_json=request) == []
    output = capsys.readouterr().out
    assert "Overpass error" in output
    assert "0 candidates" not in output


def test_no_candidates_does_not_call_routing(capsys):
    request, calls = transport([])
    assert nearby.enrich_nearby([station()], request_json=request) == []
    assert len(calls) == 1
    assert "0 candidates" in capsys.readouterr().out


def test_invalid_elements_reported_and_valid_kept(capsys):
    request, _ = transport([{"type": "way", "id": 1, "tags": {"shop": "car"}}, element(2, lat=float("nan")), element(3)])
    rows = nearby.enrich_nearby([station()], request_json=request)
    assert len(rows) == 1 and rows[0]["nb_osm_ref"] == "node/3"
    assert "skipped malformed" in capsys.readouterr().out


def test_target_linkage_and_invalid_coordinates(capsys):
    request, calls = transport([element()])
    rows = nearby.enrich_nearby([station(), station(location_id="TEST_second"), station(location_id="TEST_missing", lat="")], request_json=request)
    assert [row["target_id"] for row in rows] == ["TEST_target", "TEST_second"]
    assert len(calls) == 4
    assert "invalid target coordinates" in capsys.readouterr().out


def test_routing_batch_failure_does_not_discard_later_batch():
    calls = []

    def request(url, *, data=None, timeout=60):
        calls.append(url)
        if data is not None:
            return {"elements": [element(1), element(2)]}
        if len(calls) == 2:
            raise URLError("TEST first batch unavailable")
        return matrix([60], [500])

    first, second = nearby.enrich_nearby([station()], batch_size=1, request_json=request)
    assert first["drive_minutes"] == "" and "Routing error" in first["notes"]
    assert second["drive_minutes"] == 1 and second["drive_km"] == 0.5


def test_overpass_failure_does_not_stop_next_target():
    calls = []

    def request(url, *, data=None, timeout=60):
        calls.append(url)
        if len(calls) == 1:
            raise URLError("TEST first target unavailable")
        if data is not None:
            return {"elements": [element()]}
        return matrix([60], [500])

    rows = nearby.enrich_nearby([station(), station(location_id="TEST_second")], request_json=request)
    assert len(rows) == 1 and rows[0]["target_id"] == "TEST_second"


def test_default_transport_json_headers_timeout_and_pacing(monkeypatch):
    calls, paced = [], []

    def open_mock(request, *, timeout):
        calls.append((request, timeout))
        return BytesIO(json.dumps({"elements": []}).encode())

    monkeypatch.setattr(nearby, "urlopen", open_mock)
    monkeypatch.setattr(nearby, "_pace", paced.append)
    assert nearby.enrich_nearby([station()], timeout=12) == []
    request, timeout = calls[0]
    assert timeout == 12
    assert request.get_method() == "POST"
    assert request.get_header("User-agent") == "StationResearchBot/1.0"
    assert request.get_header("Accept") == "application/json"
    assert request.get_header("Content-type") == "application/x-www-form-urlencoded"
    assert paced == ["overpass-api.de"]
    assert nearby._request_json("https://test.invalid/json") == {"elements": []}
    assert calls[-1][0].get_method() == "GET"
    assert paced[-1] == "test.invalid"


@pytest.mark.parametrize("kwargs", [{"batch_size": 0}, {"radius_km": 0}, {"max_drive_minutes": -1}, {"timeout": 0}])
def test_invalid_parameters(kwargs):
    with pytest.raises(ValueError):
        nearby.enrich_nearby([], **kwargs)


def test_network_rows_link_each_station_to_the_others():
    from stations.nearby import network_rows

    stations = [{"location_id": f"TEST_{n}", "company_name": f"TEST_firm{n}", "address": "TEST_addr", "lat": 49 + n / 10, "lon": 12}
                for n in range(3)]
    calls = []

    def fake(url, *, data=None, timeout=60):
        calls.append(url)
        return matrix([600, 1200], [8000, 20000])

    rows = network_rows(stations, max_drive_minutes=15, request_json=fake, routing_url="https://valhalla.test")
    assert len(calls) == 3 and len(rows) == 6
    first = [r for r in rows if r["target_id"] == "TEST_0"]
    assert [r["nb_osm_ref"] for r in first] == ["TEST_1", "TEST_2"]
    assert first[0]["nb_category"] == "network_station" and first[0]["within_filter"] == "true"
    assert first[1]["drive_minutes"] == 20 and first[1]["within_filter"] == "false"


def test_tuev_sued_sites_keep_only_tuev_sued_inspection_stations():
    from stations.nearby import tuev_sued_sites

    payload = {"elements": [
        {"type": "node", "id": 1, "lat": 49.01, "lon": 12.1, "tags": {"amenity": "vehicle_inspection", "name": "TÜV Süd Service-Center TEST_1"}},
        {"type": "node", "id": 2, "lat": 49.02, "lon": 12.1, "tags": {"amenity": "vehicle_inspection", "name": "TEST_DEKRA"}},
        {"type": "node", "id": 3, "lat": 49.03, "lon": 12.1, "tags": {"amenity": "vehicle_inspection", "operator": "TÜV SÜD Auto Service"}},
        {"type": "node", "id": 4, "lat": 50.5, "lon": 12.1, "tags": {"amenity": "vehicle_inspection", "name": "TÜV Süd TEST_far"}},
    ]}
    sites = tuev_sued_sites(49.0, 12.1, 30, request_json=lambda url, *, data=None, timeout=60: payload)
    assert [site["location_id"] for site in sites] == ["node/1", "node/3"]
    assert sites[0]["company_name"] == "TÜV Süd Service-Center TEST_1" and sites[0]["lat"] == 49.01


def test_drive_rows_to_tuev_sued_carry_osm_license():
    from stations.nearby import drive_rows

    stations = [{"location_id": "TEST_s", "lat": 49.0, "lon": 12.0}]
    sites = [{"location_id": "node/1", "company_name": "TEST_TÜV Süd", "address": "", "lat": 49.1, "lon": 12.0}]
    fake = lambda url, *, data=None, timeout=60: matrix([900], [12000])
    [row] = drive_rows(stations, sites, "tuev_sued_osm", request_json=fake, routing_url="https://valhalla.test")
    assert row["nb_category"] == "tuev_sued_osm" and row["within_filter"] == "true" and row["drive_km"] == 12
    assert row["data_license"].startswith("ODbL") and row["nb_osm_ref"] == "node/1"


def test_per_target_query_leaves_tuev_sued_to_region_list():
    from stations.nearby import enrich_nearby

    payload = {"elements": [
        {"type": "node", "id": 1, "lat": 49.01, "lon": 12.0, "tags": {"amenity": "vehicle_inspection", "name": "TÜV Süd TEST_2"}},
        {"type": "node", "id": 2, "lat": 49.02, "lon": 12.0, "tags": {"shop": "car_repair", "name": "TEST_Werkstatt"}},
    ]}

    def fake(url, *, data=None, timeout=60):
        return payload if data else matrix([300], [3000])

    rows = enrich_nearby([{"location_id": "TEST_s", "lat": 49.0, "lon": 12.0}], request_json=fake, routing_url="https://valhalla.test")
    assert [row["nb_category"] for row in rows] == ["workshop"]
