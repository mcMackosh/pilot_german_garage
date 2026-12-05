"""TEST_: offline scheduler, persistence and resume integration."""

from copy import deepcopy
from threading import Barrier
from types import SimpleNamespace as NS

import anthropic
import httpx2 as httpx
import pytest

from stations.agents import ResearchOutcome, orchestrate
from stations.cli import reconcile_seeds
from stations.storage import append_rows, read_rows


def TEST_response(reason, content=None):
    return NS(stop_reason=reason, content=content or [NS(type="text", text="TEST_report: invented 999")],
              usage=NS(input_tokens=10, output_tokens=2))


def TEST_tool(name, site_id, **kwargs):
    return NS(type="tool_use", name=name, id=f"TEST_{name}_{site_id}", input={"site_id": site_id, **kwargs})


class TEST_Client:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []
        self.messages = self

    def stream(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def get_final_message(self):
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return response


def TEST_seed(number=1, website=True):
    return {"row_type": "station", "location_id": f"TEST_{number}",
            "company_id": f"dom-test{number}.example" if website else f"no-website-TEST_{number}",
            "organization": "GTÜ", "website": f"https://test{number}.example" if website else "",
            "catalog_url": f"https://catalog.example/TEST_{number}", "address": "TEST_address",
            "lat": 49, "lon": 12}


def test_parallel_results_one_message_and_text_not_data(tmp_path):
    seeds = [TEST_seed(1), TEST_seed(2)]
    barrier = Barrier(2)
    def research(*args, **kwargs):
        barrier.wait(timeout=3)
        return ResearchOutcome(status="partial", notes=["TEST_missing"])
    client = TEST_Client([TEST_response("tool_use", [TEST_tool("research_site", s["company_id"]) for s in seeds]),
                          TEST_response("end_turn")])
    path = tmp_path / "TEST_stations.csv"
    outcome = orchestrate(seeds, client=client, research=research, path=path)
    assert len(read_rows(path)) == 2
    assert all(row["employees"] == "" for row in read_rows(path))
    assert "999" in outcome.report
    assert len(client.requests[1]["messages"][-1]["content"]) == 2
    assert client.requests[1]["messages"][-1]["role"] == "user"


def test_retry_once_and_refresh_removes_nearby(tmp_path):
    seed = TEST_seed()
    path = tmp_path / "TEST_stations.csv"
    append_rows([{**seed, "collection_status": "error"},
                 {"row_type": "nearby", "target_id": seed["location_id"], "nb_name": "TEST_nearby"}], path)
    calls = []
    def research(*args, hint=""):
        calls.append(hint)
        return ResearchOutcome(status="partial")
    site = seed["company_id"]
    client = TEST_Client([TEST_response("tool_use", [TEST_tool("research_site", site)]),
                          TEST_response("tool_use", [TEST_tool("retry_site", site, hint="TEST_hint")]),
                          TEST_response("tool_use", [TEST_tool("retry_site", site, hint="TEST_again")]),
                          TEST_response("end_turn")])
    orchestrate([seed], client=client, research=research, path=path, resume=True)
    assert calls == ["", "TEST_hint"]
    assert len(read_rows(path)) == 1
    assert client.requests[-1]["messages"][-1]["content"][0]["is_error"]


def test_kept_previous_rows_leave_no_orphan_photo_files(tmp_path):
    from stations.web import Photo
    seed = TEST_seed()
    path = tmp_path / "TEST_stations.csv"
    append_rows([{**seed, "collection_status": "partial"}], path)
    def research(*args, **kwargs):
        return ResearchOutcome(photos=[Photo("places1", "places", b"TEST_jpeg", "https://test.example/p")])
    client = TEST_Client([TEST_response("tool_use", [TEST_tool("research_site", seed["company_id"])]),
                          TEST_response("end_turn")])
    orchestrate([seed], client=client, research=research, path=path, resume=True, refresh=True)
    assert [row["collection_status"] for row in read_rows(path)] == ["partial"]
    assert not (tmp_path / "photos").exists()


@pytest.mark.parametrize("reason", ["max_tokens", "refusal", "stop_sequence"])
def test_stop_never_executes_tools(tmp_path, reason):
    seed = TEST_seed()
    client = TEST_Client([TEST_response(reason, [TEST_tool("research_site", seed["company_id"])])])
    outcome = orchestrate([seed], client=client, research=lambda *a, **kw: pytest.fail("Forbidden"),
                          path=tmp_path / "TEST_stations.csv")
    assert outcome.statuses[seed["company_id"]] == "error"
    assert reason in outcome.notes[0]


def test_no_website_and_completed_resume_need_no_client(tmp_path):
    seed = TEST_seed(website=False)
    path = tmp_path / "TEST_stations.csv"
    outcome = orchestrate([seed], path=path)
    assert outcome.statuses[seed["company_id"]] == "no_website"
    orchestrate([seed], path=path, resume=True)
    assert len(read_rows(path)) == 1


def test_reconcile_preserves_known_catalog_id_and_canonical_website():
    seed = TEST_seed()
    old = {**seed, "location_id": "TEST_OLD_UPPER", "website": "https://canonical.example",
           "company_id": "dom-canonical.example", "collection_status": "partial"}
    actual = reconcile_seeds([seed], [old])[0]
    assert actual["location_id"] == old["location_id"]
    assert actual["website"] == old["website"]
    assert actual["company_id"] == old["company_id"]


def test_limits_and_unknown_tools(tmp_path):
    seed = TEST_seed()
    client = TEST_Client([TEST_response("tool_use", [TEST_tool("invalid", seed["company_id"])])])
    outcome = orchestrate([seed], client=client, research=lambda *a, **kw: pytest.fail("Forbidden"),
                          max_tools=1, path=tmp_path / "TEST_stations.csv")
    assert "budget" in outcome.notes[0]
    assert outcome.statuses[seed["company_id"]] == "error"


def test_api_connection_error_retains_error_rows(tmp_path):
    client = TEST_Client([anthropic.APIConnectionError(request=httpx.Request("POST", "https://test.example"))])
    outcome = orchestrate([TEST_seed()], client=client, research=lambda *a, **kw: None,
                          path=tmp_path / "TEST_stations.csv")
    assert "connection" in outcome.notes[0]
    assert list(outcome.statuses.values()) == ["error"]


def test_tool_cap_runs_only_allowed_sites_and_keeps_saved_work(tmp_path):
    seeds = [TEST_seed(1), TEST_seed(2)]
    path = tmp_path / "TEST_stations.csv"
    calls = []
    def research(website, *args, **kwargs):
        calls.append(website)
        return ResearchOutcome(status="partial")
    client = TEST_Client([TEST_response("tool_use", [TEST_tool("research_site", s["company_id"]) for s in seeds])])
    outcome = orchestrate(seeds, client=client, research=research, max_tools=1, path=path)
    assert calls == [seeds[0]["website"]]
    assert [row["collection_status"] for row in read_rows(path)] == ["partial", "error"]
    assert "budget" in outcome.notes[0]


def test_worker_error_is_returned_and_saved_before_next_turn(tmp_path):
    path = tmp_path / "TEST_stations.csv"
    seed = TEST_seed()
    class InspectClient(TEST_Client):
        def stream(self, **kwargs):
            if self.requests:
                assert read_rows(path)[0]["collection_status"] == "error"
                assert kwargs["messages"][-1]["content"][0]["is_error"]
            return super().stream(**kwargs)
    def research(*args, **kwargs):
        raise anthropic.APIConnectionError(request=httpx.Request("POST", "https://test.example"))
    client = InspectClient([TEST_response("tool_use", [TEST_tool("research_site", seed["company_id"])]),
                            TEST_response("end_turn")])
    orchestrate([seed], client=client, research=research, path=path)
    assert len(read_rows(path)) == 1


def test_pause_resumes_and_turn_budget(tmp_path):
    client = TEST_Client([TEST_response("pause_turn"), TEST_response("pause_turn")])
    outcome = orchestrate([TEST_seed()], client=client, research=lambda *a, **kw: None,
                          max_turns=2, path=tmp_path / "TEST_stations.csv")
    assert "turn budget" in outcome.notes[0]
    assert client.requests[1]["messages"][-1]["role"] == "assistant"


def test_reconcile_fills_missing_company_name_from_known_row():
    seed = {**TEST_seed(), "company_name": ""}
    old = {**TEST_seed(), "company_name": "TEST_ Known GmbH", "collection_status": "error"}
    assert reconcile_seeds([seed], [old])[0]["company_name"] == "TEST_ Known GmbH"
