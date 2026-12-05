"""TEST_: підроблені відповіді SDK, жодного мережевого виклику."""

import copy
import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from stations.agents import research_site, station_rows

URL = "https://test.example/impressum"
SEEDS = [{"location_id": "TEST_1", "company_id": "TEST_company", "address": "TEST_catalog", "lat": 49, "lon": 12}]


def payload():
    return json.loads((Path(__file__).parent / "fixtures" / "TEST_result.json").read_text(encoding="utf-8"))


def tool(name, data, id="TEST_tool"):
    return NS(type="tool_use", name=name, input=data, id=id)


def response(blocks, stop="tool_use"):
    return NS(content=blocks, stop_reason=stop, usage=NS(input_tokens=100, output_tokens=20), model="TEST_model")


class FakeReader:
    fetched_text = {URL: "TEST_Prüfbüro Hauptuntersuchung"}
    viewed_images = set()
    photos = []

    def fetch_page(self, url):
        return {"url": url, "text": self.fetched_text[url], "links": [], "images": []}

    def quote_found(self, url, quote):
        return quote in self.fetched_text[url]


class FakeClient:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.messages = self
        self.calls = []

    @contextmanager
    def stream(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        value = next(self.responses)
        yield NS(get_final_message=lambda: value)


def run(responses, **kwargs):
    client = FakeClient(responses)
    return research_site("https://test.example", SEEDS, client=client, reader=FakeReader(), **kwargs), client


def test_submit_and_rows():
    outcome, client = run([response([tool("submit_result", payload())])])
    assert outcome.status == "ok"
    row = station_rows(SEEDS, outcome, run_id="TEST_run", collected_at="2026-12-04T00:00:00Z")[0]
    assert row["company_name"] == "TEST_Prüfbüro"
    assert row["address"] == "TEST_catalog"
    assert row["sga"] is None
    assert row["lat"] == 49
    assert outcome.estimated_usd > 0
    assert client.calls[0]["output_config"] == {"effort": "medium"}
    assert "tool_choice" not in client.calls[0]


def test_parallel_results_preserve_assistant_content():
    blocks = [tool("fetch_page", {"url": URL}, "TEST_a"), tool("fetch_page", {"url": URL}, "TEST_b")]
    outcome, client = run([response(blocks), response([tool("submit_result", payload())])])
    assert outcome.status == "ok"
    history = client.calls[1]["messages"]
    assert history[1]["content"][0].id == "TEST_a"
    assert [r["tool_use_id"] for r in history[2]["content"] if r["type"] == "tool_result"] == ["TEST_a", "TEST_b"]
    assert history[2]["content"][-1]["type"] == "text"
    assert "Remaining turns" in history[2]["content"][-1]["text"]


@pytest.mark.parametrize("stop", ["max_tokens", "refusal", "pause_turn"])
def test_stop_checked_before_tools(stop):
    outcome, _ = run([response([tool("submit_result", payload())], stop)])
    assert outcome.result is None
    assert outcome.status == "error"


def test_one_reminder_then_error():
    outcome, client = run([response([], "end_turn"), response([], "end_turn")])
    assert outcome.status == "error"
    assert len(client.calls) == 2


def test_unknown_location_rejected():
    data = payload()
    data["locations"][0]["location_id"] = "TEST_fake"
    outcome, _ = run([response([tool("submit_result", data)])], max_turns=1)
    assert outcome.result is None


def test_unverified_quote_gets_one_retry_then_field_is_emptied():
    data = payload()
    data["company"]["name_quote"] = "TEST_missing_quote"
    outcome, client = run([response([tool("submit_result", data)]), response([tool("submit_result", data)])])
    feedback = client.calls[1]["messages"][-1]["content"][0]["content"]
    assert "left empty" in feedback and "name" in feedback
    assert outcome.status == "partial"
    assert outcome.result.company.name is None and outcome.result.company.name_quote is None
    assert sum(note.startswith("Unverified") for note in outcome.notes) == 1


def test_corrected_quote_clears_the_earlier_note():
    bad = payload()
    bad["company"]["name_quote"] = "TEST_missing_quote"
    outcome, _ = run([response([tool("submit_result", bad)]), response([tool("submit_result", payload())])])
    assert outcome.status == "ok" and outcome.result.company.name == "TEST_Prüfbüro"


def test_low_confidence_photo_lanes_are_kept_as_low(monkeypatch):
    image = "https://test.example/TEST_hall.jpg"
    monkeypatch.setattr(FakeReader, "viewed_images", {image})
    data = payload()
    data["locations"][0].update(lanes=2, lanes_basis="photo_estimate", lanes_confidence="low",
                                lanes_src=image, lanes_note="TEST_two gates on facade")
    outcome, _ = run([response([tool("submit_result", data)])])
    location = outcome.result.locations[0]
    assert (location.lanes, location.lanes_confidence) == (2, "low")


def test_location_note_stays_on_its_own_row():
    from stations.agents import ResearchOutcome
    seeds = SEEDS + [{**SEEDS[0], "location_id": "TEST_2"}]
    outcome = ResearchOutcome(status="partial", notes=["TEST_site note", "[TEST_1] TEST_lanes note"])
    first, second = station_rows(seeds, outcome, run_id="TEST_run", collected_at="2026-12-04T00:00:00Z")
    assert first["notes"] == "TEST_site note\nTEST_lanes note"
    assert second["notes"] == "TEST_site note"


def test_unread_source_rejected():
    data = payload()
    data["company"]["name_src"] = "https://test.example/unread"
    outcome, _ = run([response([tool("submit_result", data)])], max_turns=1)
    assert outcome.result is None


def test_result_tools_are_plain_schemas_and_simple_tools_strict():
    from stations.agents import tools
    from stations.schema import SiteResult
    from pydantic import ValidationError

    by_name = {item["name"]: item for item in tools(google=True)}
    for name in ("submit_result", "save_progress", "submit_extras"):
        assert "strict" not in by_name[name]
    assert by_name["submit_result"]["input_schema"] == SiteResult.model_json_schema()
    assert all(by_name[name]["strict"] for name in ("fetch_page", "view_image", "google_photos"))
    data = payload()
    data["company"]["employees"] = -1
    with pytest.raises(ValidationError):
        SiteResult.model_validate(data)


def test_token_limit_stops_without_request():
    outcome, client = run([], max_tokens=0)
    assert not client.calls
    assert outcome.result is None
