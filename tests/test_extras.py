"""TEST_: контакти, люди, фото й google_photos на підроблених клієнтах."""

from io import BytesIO

from PIL import Image

from stations import storage
from stations.agents import (finalize_photos, person_rows, photo_rows, research_site, station_rows, tools)
from stations.google import PlaceMatch, RawPhoto
from stations.web import SiteReader
from test_agents import SEEDS, FakeClient, payload, response, tool

URL = "https://test.example/impressum"
RUN = {"run_id": "TEST_run", "collected_at": "2026-12-04T00:00:00Z"}


def jpeg() -> bytes:
    out = BytesIO()
    Image.new("RGB", (40, 30), "gray").save(out, format="JPEG")
    return out.getvalue()


class FakeGoogle:
    def __init__(self):
        self.calls = 0
        self.more_calls = 0

    def photos_for(self, seed, more=False):
        self.calls += 1
        self.more_calls += more
        match = PlaceMatch("TESTPLACE", 49.0, 12.0, "Accepted TEST place.")
        return match, [RawPhoto("places", jpeg(), "https://www.google.com/maps/search/?TEST", attribution="Author"),
                       RawPhoto("streetview", jpeg(), "https://www.google.com/maps/@?TEST", captured="2023-05")]


def reader() -> SiteReader:
    site = SiteReader("https://test.example")
    site.fetched_text[URL] = "TEST_Prüfbüro Hauptuntersuchung Tel. +49 941 1234, Geschäftsführer: TEST_Max Muster"
    return site


def extras(**changes) -> dict:
    data = {"locations": [{"location_id": "TEST_1", "phone": {"value": "+49 941 1234", "src": URL, "quote": "Tel. +49 941 1234"},
                           "lanes_photo_ids": ["places1"]}],
            "employees_photo_ids": [],
            "people": [{"name": "TEST_Max Muster", "role": "Geschäftsführer", "src": URL,
                        "quote": "Geschäftsführer: TEST_Max Muster", "confidence": "high"}],
            "photos": [{"photo_id": "places1", "role": "facade", "description": "Facade with three gates."},
                       {"photo_id": "streetview1", "role": "unrelated", "description": "Neighbouring building."}]}
    return {**data, **changes}


def run(responses, google=None):
    client = FakeClient(responses)
    site = reader()
    return research_site("https://test.example", [dict(SEEDS[0], company_name="TEST_Prüfbüro")], client=client,
                         reader=site, google=google), client


def test_google_tool_only_offered_with_google():
    assert "google_photos" not in [t["name"] for t in tools()]
    assert "google_photos" in [t["name"] for t in tools(True)]


def test_full_flow_rows_and_files(tmp_path):
    google = FakeGoogle()
    outcome, client = run([response([tool("google_photos", {"location_id": "TEST_1", "more": False}, "b")]),
                           response([tool("submit_extras", extras())]),
                           response([tool("submit_result", payload())])], google)
    assert outcome.status == "ok" and google.calls == 1
    tool_result = client.calls[1]["messages"][2]["content"][0]
    assert [b["type"] for b in tool_result["content"]] == ["image", "text", "image", "text", "text"]
    assert "photo_id: places1" in tool_result["content"][1]["text"]

    photos, mapping = finalize_photos(SEEDS, outcome)
    assert mapping == {"places1": "TEST_1-places1", "streetview1": "TEST_1-streetview1"}
    files = storage.save_photo_files(photos, tmp_path / "stations.csv")
    assert (tmp_path / files["TEST_1-places1"]).read_bytes() == photos[0].jpeg

    station = station_rows(SEEDS, outcome, **RUN)[0]
    assert station["phone"] == "+49 941 1234" and station["phone_src"] == URL
    assert station["lanes_photo_ids"] == "TEST_1-places1" and station["place_id"] == "TESTPLACE"
    photo = photo_rows(outcome, photos, mapping, files, **RUN)
    assert [(r["photo_id"], r["photo_source"], r["photo_role"]) for r in photo] == [
        ("TEST_1-places1", "places", "facade"), ("TEST_1-streetview1", "streetview", "unrelated")]
    assert photo[1]["photo_captured"] == "2023-05" and photo[0]["photo_attribution"] == "Author"
    person = person_rows(SEEDS, outcome, **RUN)
    assert [(r["person_name"], r["company_id"]) for r in person] == [("TEST_Max Muster", "TEST_company")]


def test_google_called_once_per_location():
    google = FakeGoogle()
    first = {"location_id": "TEST_1", "more": False}
    run([response([tool("google_photos", first)]), response([tool("google_photos", first, "again")]),
         response([tool("submit_result", payload())])], google)
    assert google.calls == 1


def test_google_second_batch_once_and_only_after_first():
    google = FakeGoogle()
    more = {"location_id": "TEST_1", "more": True}
    outcome, client = run([response([tool("google_photos", more, "early")]),
                           response([tool("google_photos", {"location_id": "TEST_1", "more": False}, "first")]),
                           response([tool("google_photos", more, "second")]),
                           response([tool("google_photos", more, "third")]),
                           response([tool("submit_result", payload())])], google)
    early = client.calls[1]["messages"][2]["content"][0]
    assert early["is_error"] and "more=false" in early["content"]
    assert google.calls == 2 and google.more_calls == 1


def test_extras_with_unread_source_or_unknown_photo_is_rejected():
    bad_source = extras(people=[{"name": "TEST_X", "role": "r", "src": "https://test.example/unread",
                                 "quote": "q", "confidence": "low"}])
    outcome, client = run([response([tool("submit_extras", bad_source)]),
                           response([tool("submit_extras", extras(employees_photo_ids=["nope"]))]),
                           response([tool("submit_result", payload())])])
    assert outcome.extras is None
    errors = [m["content"][0] for m in (client.calls[1]["messages"][2], client.calls[2]["messages"][4])]
    assert all(e.get("is_error") for e in errors)
    assert "непрочитане джерело" in errors[0]["content"] and "невідомі photo_id" in errors[1]["content"]


def test_person_with_unverified_quote_is_left_out():
    changed = extras(people=[{"name": "TEST_X", "role": "r", "src": URL, "quote": "not on page", "confidence": "low"}],
                     photos=[], locations=[])
    outcome, _ = run([response([tool("submit_extras", changed)]), response([tool("submit_result", payload())])])
    assert outcome.extras.people == []
    assert any(note.startswith("Unverified, left out: person TEST_X") for note in outcome.notes)


def test_failed_extras_in_same_turn_delays_finish_until_fixed():
    bad = extras(locations=[{"location_id": "TEST_1", "phone": "+49 941 1234"}], photos=[], people=[])
    good = extras(photos=[], people=[], locations=[{"location_id": "TEST_1", "phone":
                  {"value": "+49 941 1234", "src": URL, "quote": "Tel. +49 941 1234"}}])
    outcome, client = run([response([tool("submit_extras", bad, "a"), tool("submit_result", payload(), "b")]),
                           response([tool("submit_extras", good, "c"), tool("submit_result", payload(), "d")])])
    assert len(client.calls) == 2
    assert outcome.extras.locations[0].phone.value == "+49 941 1234"


def test_extras_tool_carries_exact_schema():
    schema = next(t for t in tools() if t["name"] == "submit_extras")["input_schema"]
    assert "Contact" in schema["$defs"] and "confidence" in schema["$defs"]["Person"]["required"]


def test_submit_without_google_gets_one_reminder_then_finishes():
    google = FakeGoogle()
    outcome, client = run([response([tool("submit_result", payload(), "early")]),
                           response([tool("google_photos", {"location_id": "TEST_1", "more": False})]),
                           response([tool("submit_result", payload(), "final")])], google)
    reminder = client.calls[1]["messages"][2]["content"][0]["content"]
    assert "google_photos with more=false for TEST_1" in reminder
    assert outcome.status == "ok" and google.calls == 1 and len(client.calls) == 3


def test_google_reminder_given_only_once():
    google = FakeGoogle()
    outcome, client = run([response([tool("submit_result", payload(), "early")]),
                           response([tool("submit_result", payload(), "again")])], google)
    assert outcome.result is not None and google.calls == 0 and len(client.calls) == 2


def test_exhausted_pages_keep_google_and_drop_fetch():
    google = FakeGoogle()
    client = FakeClient([response([tool("google_photos", {"location_id": "TEST_1", "more": False})]),
                         response([tool("submit_result", payload())])])
    site = reader()
    site._pages = site.max_pages
    research_site("https://test.example", [dict(SEEDS[0], company_name="TEST_Prüfbüro")], client=client,
                  reader=site, google=google)
    offered = [t["name"] for t in client.calls[0]["tools"]]
    assert "google_photos" in offered and "fetch_page" not in offered


def test_agent_gets_site_pages_and_keyword_hits(monkeypatch):
    site = reader()
    site.fetched_text["https://test.example/karriere"] = "TEST_ unsere neue zweispurige Prüfstelle"
    monkeypatch.setattr(site, "crawl", lambda limit: ["https://test.example/karriere"])
    client = FakeClient([response([tool("submit_result", payload())])])
    research_site("https://test.example", [dict(SEEDS[0], company_name="TEST_Prüfbüro")], client=client, reader=site)
    import json
    first = json.loads(client.calls[0]["messages"][0]["content"])
    assert first["site_pages"] == ["https://test.example/karriere"]
    assert first["keyword_hits"]["lanes"][0]["url"] == "https://test.example/karriere"


def test_weak_facade_lanes_still_get_google_reminder(monkeypatch):
    image = "https://test.example/TEST_facade.jpg"
    google = FakeGoogle()
    site = reader()
    site.viewed_images.add(image)
    weak = payload()
    weak["locations"][0].update(lanes=3, lanes_basis="photo_estimate", lanes_confidence="low",
                                lanes_src=image, lanes_note="TEST_three gates on facade")
    client = FakeClient([response([tool("submit_result", weak, "early")]),
                         response([tool("google_photos", {"location_id": "TEST_1", "more": False})]),
                         response([tool("submit_result", weak, "final")])])
    research_site("https://test.example", [dict(SEEDS[0], company_name="TEST_Prüfbüro")], client=client,
                  reader=site, google=google)
    assert "google_photos with more=false for TEST_1" in client.calls[1]["messages"][2]["content"][0]["content"]
    assert google.calls == 1


def test_unviewed_site_photos_get_one_reminder_before_google():
    site = reader()
    site.discovered_images = {"https://test.example/TEST_halle.jpg": URL, "https://test.example/TEST_logo.png": URL}
    google = FakeGoogle()
    client = FakeClient([response([tool("submit_result", payload(), "early")]),
                         response([tool("submit_result", payload(), "again")]),
                         response([tool("google_photos", {"location_id": "TEST_1", "more": False})]),
                         response([tool("submit_result", payload(), "final")])])
    research_site("https://test.example", [dict(SEEDS[0], company_name="TEST_Prüfbüro")], client=client,
                  reader=site, google=google)
    first = client.calls[1]["messages"][2]["content"][0]["content"]
    assert "viewed no photo of the operator's website" in first and "TEST_halle.jpg" in first and "TEST_logo" not in first
    assert "google_photos with more=false" in client.calls[2]["messages"][4]["content"][0]["content"]


def test_no_site_photo_reminder_when_text_states_everything():
    from stations.agents import site_photo_candidates
    from stations.schema import SiteResult
    site = reader()
    site.discovered_images = {"https://test.example/TEST_halle.jpg": URL}
    data = payload()
    data["company"].update(employees=12, employees_basis="stated_number", employees_confidence="high",
                           employees_src=URL, employees_note="TEST_12 Mitarbeiter")
    data["locations"][0].update(lanes=2, lanes_basis="stated_number", lanes_confidence="high",
                                lanes_src=URL, lanes_note="TEST_zweispurig")
    assert site_photo_candidates(site, SiteResult.model_validate(data)) == []
