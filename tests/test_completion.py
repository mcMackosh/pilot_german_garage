"""TEST_: reproduce lost valid progress on a later budget/API failure."""

import json

from test_agents import payload, response, run, tool


def test_checkpoint_uses_compact_strict_schema():
    from stations.agents import tools
    checkpoint = next(item for item in tools() if item["name"] == "save_progress")
    assert "strict" not in checkpoint and "locations" in checkpoint["input_schema"]["properties"]


def test_missing_fields_passed_to_research():
    outcome, client = run([response([tool("submit_result", payload())])],
                          missing_fields=["lanes", "employees"])
    task = json.loads(client.calls[0]["messages"][0]["content"])
    assert task["missing_fields"] == ["lanes", "employees"]
    assert outcome.result is not None


def test_checkpoint_survives_turn_limit():
    outcome, _ = run([response([tool("save_progress", payload())])], max_turns=1)
    assert outcome.result is not None
    assert outcome.status == "partial"


def test_last_turn_disables_more_browsing():
    outcome, client = run([response([tool("submit_result", payload())])], max_turns=1)
    assert outcome.result is not None
    assert [item["name"] for item in client.calls[0]["tools"]] == ["submit_result"]


def test_bad_final_result_does_not_erase_checkpoint():
    bad = payload()
    bad["locations"][0]["location_id"] = "TEST_unrelated"
    outcome, _ = run([response([tool("save_progress", payload())]),
                      response([tool("submit_result", bad)])], max_turns=2)
    assert outcome.result is not None
    assert outcome.result.locations[0].location_id == "TEST_1"
    assert outcome.status == "partial"
