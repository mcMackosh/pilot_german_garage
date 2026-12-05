"""Тести AI-discovery на синтетичних даних (без мережі)."""
from types import SimpleNamespace

from stations.google import GoogleError
from stations.scout import Candidate, Candidates, scout, to_seeds


def cand(name="TEST_ Prüf GmbH", street="TEST_Weg 5", city="93047 Regensburg", site="https://test-pruef.example"):
    return Candidate(organization="GTÜ", company_name=name, street_address=street, postcode_city=city,
                     website=site, source_url="https://example.test/s", quote="TEST_ quote")


class FakeGoogle:
    def __init__(self, answers): self.answers = list(answers)
    def locate(self, *a): 
        r = self.answers.pop(0)
        if isinstance(r, Exception): raise r
        return r


def test_added_with_google_coordinates():
    seeds, notes = to_seeds([cand()], FakeGoogle([(49.02, 12.10, "ok")]), [], radius_km=50)
    assert len(seeds) == 1 and seeds[0]["coord_source"] == "google_places" and seeds[0]["lat"] == 49.02
    assert seeds[0]["location_id"].startswith("gtue-ai") and seeds[0]["company_id"] == "dom-test-pruef.example"


def test_rejections_have_reasons():
    google = FakeGoogle(["no Google place matches name and house number", (50.5, 12.1, "far"), GoogleError("HTTP 403")])
    seeds, notes = to_seeds([cand(street="TEST_A 1"), cand(street="TEST_B 2"), cand(street="TEST_C 3")], google, [], radius_km=50)
    assert seeds == [] and len(notes) == 3
    assert "outside" in notes[1] and "Google unavailable" in notes[2]


def test_known_address_is_skipped_without_google_call():
    known = [{"address": "TEST_Weg 5, 93047 Regensburg", "website": ""}]
    seeds, notes = to_seeds([cand()], FakeGoogle([]), known, radius_km=50)
    assert seeds == [] and "already known" in notes[0]


class FakeStream:
    def __init__(self, message): self.message = message
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def get_final_message(self): return self.message


class FakeClient:
    def __init__(self, messages): self.messages = SimpleNamespace(stream=lambda **kw: FakeStream(messages.pop(0)))


def msg(stop, content, searches=0):
    usage = SimpleNamespace(input_tokens=10, output_tokens=5, cache_creation_input_tokens=0, cache_read_input_tokens=0,
                            server_tool_use=SimpleNamespace(web_search_requests=searches))
    return SimpleNamespace(stop_reason=stop, content=content, usage=usage)


def test_scout_handles_pause_then_submit():
    payload = Candidates(candidates=[cand()]).model_dump()
    block = SimpleNamespace(type="tool_use", name="submit_candidates", id="t1", input=payload)
    client = FakeClient([msg("pause_turn", [], 3), msg("tool_use", [block], 2)])
    outcome = scout(client=client)
    assert len(outcome.candidates) == 1 and outcome.searches == 5
    assert outcome.estimated_usd > 0.05


def test_scout_without_submit_reports_note():
    client = FakeClient([msg("end_turn", []), msg("end_turn", [])])
    outcome = scout(client=client)
    assert outcome.candidates == [] and outcome.notes


def test_find_seeds_sorted_by_distance():
    from stations.scout import find_seeds
    payload = Candidates(candidates=[cand(street="TEST_Far 1"), cand(street="TEST_Near 2", site="https://other.example")]).model_dump()
    block = SimpleNamespace(type="tool_use", name="submit_candidates", id="t", input=payload)
    google = FakeGoogle([(49.4, 12.1, "far"), (49.02, 12.1, "near")])
    seeds, outcome, rejected = find_seeds(google, client=FakeClient([msg("tool_use", [block])]))
    assert [s["address"].startswith("TEST_Near") for s in seeds] == [True, False] and rejected == []


def test_scout_counts_search_blocks_when_gateway_omits_usage():
    payload = Candidates(candidates=[]).model_dump()
    search = SimpleNamespace(type="server_tool_use", name="web_search", id="s1", input={})
    block = SimpleNamespace(type="tool_use", name="submit_candidates", id="t1", input=payload)
    message = msg("tool_use", [search, search, block])
    message.usage.server_tool_use = None
    assert scout(client=FakeClient([message])).searches == 2


def test_schemeless_website_gets_https_and_domain_company_id():
    seeds, _ = to_seeds([cand(site="www.TEST-pruef.example")], FakeGoogle([(49.02, 12.1, "ok")]), [], radius_km=50)
    assert seeds[0]["website"] == "https://www.TEST-pruef.example"
    assert seeds[0]["company_id"] == "dom-test-pruef.example"


def test_same_org_at_same_google_point_is_skipped_despite_spelling():
    known = [{"location_id": "TEST_old", "organization": "GTÜ", "address": "TEST_Industriestr. 13, 92421 Schwandorf",
              "website": "", "lat": "49.30000", "lon": "12.10000"}]
    seeds, notes = to_seeds([cand(street="TEST_Industriestraße 13", city="92421 Schwandorf")],
                            FakeGoogle([(49.30001, 12.10001, "ok")]), known, radius_km=50)
    assert seeds == [] and "same place as TEST_old" in notes[0]
