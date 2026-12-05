"""TEST_: a failed refresh must not destroy previously collected facts."""

from stations.agents import ResearchOutcome, orchestrate
from stations.storage import append_rows, read_rows
from test_orchestrator import TEST_Client, TEST_response, TEST_seed, TEST_tool


def test_failed_refresh_preserves_rows_and_nearby(tmp_path):
    seed = TEST_seed()
    path = tmp_path / "TEST_stations.csv"
    append_rows([{**seed, "collection_status": "partial", "pti": "yes"},
                 {"row_type": "nearby", "target_id": seed["location_id"], "nb_name": "TEST_shop"}], path)
    before = path.read_bytes()
    client = TEST_Client([TEST_response("tool_use", [TEST_tool("research_site", seed["company_id"])]),
                          TEST_response("end_turn")])
    result = orchestrate([seed], client=client, research=lambda *a, **k: ResearchOutcome(),
                         path=path, resume=True, refresh=True)
    assert result.statuses[seed["company_id"]] == "error"
    assert path.read_bytes() == before
    assert read_rows(path)[0]["pti"] == "yes"
