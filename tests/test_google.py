"""Google-клієнт на синтетичних відповідях; реальних викликів немає (TEST_)."""

import json

import pytest

from stations.google import GoogleClient, GoogleError, bearing, distance_m, house_number_matches, name_matches

SEED = {"location_id": "TEST_L1", "company_name": "TEST_ Sachverständigenbüro Mustermann GmbH",
        "address": "Teststraße 5, 93047 Regensburg", "lat": 49.0, "lon": 12.1}
PLACE = {"id": "TESTPLACE", "displayName": {"text": "Mustermann Prüfstelle"},
         "formattedAddress": "Teststraße 5, 93047 Regensburg, Germany",
         "location": {"latitude": 49.0005, "longitude": 12.1005},
         "photos": [{"name": f"places/TESTPLACE/photos/P{i}", "authorAttributions": [{"displayName": "A", "uri": "u"}]}
                    for i in range(6)]}
JPEG = b"\xff\xd8TEST_JPEG"


def fake(place=PLACE, meta=None, search_status=200, image_status=200):
    calls = {"search": 0, "meta": 0, "media": 0, "sv": 0}
    meta = meta or {"status": "OK", "pano_id": "PANO", "date": "2023-05", "copyright": "© 2026 Google",
                    "location": {"lat": 49.0006, "lng": 12.1003}}

    def http(method, url, headers=None, body=None):
        if "places:searchText" in url:
            calls["search"] += 1
            return search_status, json.dumps({"places": [place] if place else []}).encode()
        if url.startswith("https://places.googleapis.com/v1/places/") and "/media" in url:
            calls["media"] += 1
            return image_status, JPEG
        if "streetview/metadata" in url:
            calls["meta"] += 1
            return 200, json.dumps(meta).encode()
        calls["sv"] += 1
        return image_status, JPEG

    return http, calls


def test_two_batches_cap_places_and_street_view():
    http, calls = fake()
    client = GoogleClient("TESTKEY", http=http, places_batch=4)
    match, photos = client.photos_for(SEED)
    assert match.place_id == "TESTPLACE" and match.lat == 49.0005
    assert calls["media"] == 4 and calls["sv"] == 3 and calls["meta"] == 1
    assert [p.source for p in photos] == ["places"] * 4 + ["streetview"] * 3
    _, extra = client.photos_for(SEED, more=True)
    # PLACE has 6 photos: the second batch is the remaining 2, no new search or Street View.
    assert [p.source for p in extra] == ["places"] * 2
    assert calls == {"search": 1, "meta": 1, "media": 6, "sv": 3}
    assert photos[0].attribution == "A u" and photos[4].captured == "2023-05"


def test_no_match_requests_no_images():
    other = {**PLACE, "displayName": {"text": "Completely Different Autohaus"}}
    http, calls = fake(place=other)
    match, photos = GoogleClient("TESTKEY", http=http).photos_for(SEED)
    assert photos == [] and not match.place_id and "name differs" in match.note
    assert calls["media"] == calls["sv"] == calls["meta"] == 0


def test_rejects_far_place_and_wrong_house_number():
    far = {**PLACE, "location": {"latitude": 49.02, "longitude": 12.1}}
    _, photos = GoogleClient("K", http=fake(place=far)[0]).photos_for(SEED)
    wrong = {**PLACE, "formattedAddress": "Teststraße 99, Regensburg"}
    match, photos2 = GoogleClient("K", http=fake(place=wrong)[0]).photos_for(SEED)
    assert photos == photos2 == [] and "house number" in match.note


def test_zero_results_and_far_pano_skip_street_view_images():
    for meta in ({"status": "ZERO_RESULTS"},
                 {"status": "OK", "pano_id": "P", "copyright": "© Google", "location": {"lat": 49.01, "lng": 12.1}},
                 # A user photosphere next door, e.g. a shop interior: never requested.
                 {"status": "OK", "pano_id": "P", "copyright": "© TEST_User", "location": {"lat": 49.0006, "lng": 12.1003}}):
        http, calls = fake(meta=meta)
        _, photos = GoogleClient("K", http=http).photos_for(SEED)
        assert calls["sv"] == 0 and [p.source for p in photos] == ["places"] * 5


def test_run_ceiling_stops_google():
    http, calls = fake()
    client = GoogleClient("K", http=http, max_image_requests=4)
    with pytest.raises(GoogleError, match="ceiling"):
        client.photos_for(SEED)
    assert calls["media"] + calls["sv"] == 4
    with pytest.raises(GoogleError):
        client.photos_for(SEED)


def test_three_errors_in_a_row_disable_google_and_hide_key():
    http, calls = fake(search_status=403)
    client = GoogleClient("SECRETKEY", http=http)
    for _ in range(3):
        with pytest.raises(GoogleError) as error:
            client.photos_for(SEED)
        assert "SECRETKEY" not in str(error.value)
    with pytest.raises(GoogleError, match="disabled"):
        client.photos_for(SEED)
    assert calls["search"] == 3


def test_same_place_is_paid_once():
    http, calls = fake()
    client = GoogleClient("K", http=http)
    client.photos_for(SEED)
    client.photos_for({**SEED, "location_id": "TEST_L2"})
    assert calls["media"] == 5 and calls["sv"] == 3 and calls["meta"] == 1


def test_geometry_and_matching_helpers():
    assert round(distance_m(49, 12, 49, 12.001)) == 73
    assert round(bearing(49, 12, 49.001, 12)) == 0 and round(bearing(49, 12, 49, 12.001)) == 90
    assert name_matches("Sachverständigenbüro Brettner GmbH", "Brettner Prüfstelle")
    assert not name_matches("Sachverständigenbüro GmbH", "Büro GmbH")
    assert house_number_matches("Dallackenried 15, 93183 Kallmünz", "Dallackenried 15, Kallmünz")
    assert not house_number_matches("Dallackenried 15, 93183", "Dallackenried 150, Kallmünz")


def test_place_matches_real_shapes():
    from stations.google import place_matches
    # Letter-prefixed house number from web search vs Google's abbreviated street.
    assert place_matches("TEST_ Ingenieurbüro Hofmann (TÜV NORD Station Cham)", "Gewerbepark Chammünster Nord A5, 93413 Cham",
                         "Kfz-Prüfstelle Cham | TÜV NORD / Ingenieurbüro Hofmann", "Gewerbepark Chammünster N 5, 93413 Cham")
    # Generic Google name: accepted only on the same street and number.
    assert place_matches("KÜS Kfz-Prüfstelle TEST_Dobler", "Regensburger Str. 15, 92421 Schwandorf",
                         "KÜS Kfz-Prüfstelle", "Regensburger Str. 15, 92421 Schwandorf, Deutschland")
    assert not place_matches("KÜS Kfz-Prüfstelle TEST_Dobler", "Regensburger Str. 15, 92421 Schwandorf",
                             "KÜS Kfz-Prüfstelle", "Amberger Str. 15, 92421 Schwandorf, Deutschland")
    assert not place_matches("TEST_Hofmann", "Hauptstr. 5, 93413 Cham", "Autohaus Beispiel", "Hauptstr. 5, 93413 Cham")


def test_house_number_with_letter_prefix_on_google_side():
    from stations.google import house_number_matches
    assert house_number_matches("Gewerbepark A12, 93086 Wörth", "Im Gewerbepark A12, 93086 Wörth an der Donau")
    assert not house_number_matches("Hauptstr. 13, 93413 Cham", "Hauptstr. 113, 93413 Cham")


def test_disk_cache_survives_new_client_and_hides_key(tmp_path):
    http, calls = fake()
    first = GoogleClient("SECRETKEY", http=http, cache_dir=tmp_path)
    _, photos = first.photos_for(SEED)
    paid = dict(calls)
    second = GoogleClient("OTHERKEY", http=http, cache_dir=tmp_path, max_image_requests=0)
    _, again = second.photos_for(SEED)
    assert calls == paid and second.cache_hits == 10
    assert [p.jpeg for p in again] == [p.jpeg for p in photos]
    for file in tmp_path.iterdir():
        assert "SECRETKEY" not in file.name and b"SECRETKEY" not in file.read_bytes()


def test_disk_cache_skips_errors(tmp_path):
    http, calls = fake(search_status=403)
    with pytest.raises(GoogleError):
        GoogleClient("K", http=http, cache_dir=tmp_path).photos_for(SEED)
    assert not any(tmp_path.iterdir())


def test_name_matches_brand_from_website_domain():
    assert name_matches("TEST_HAS4 Technologies Nürnberg GmbH", "HolDeinePlakette.de Regensburg, KÜS Prüfstelle",
                        "https://www.HolDeinePlakette.de")
    assert not name_matches("TEST_HAS4 Technologies Nürnberg GmbH", "Autohaus Beispiel", "https://www.HolDeinePlakette.de")
    assert not name_matches("TEST_Firma", "KFZ Prüfstelle", "https://kfz.example")
