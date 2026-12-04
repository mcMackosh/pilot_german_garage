"""TEST_: інтеграція CLI/субагента/CSV лише на синтетичних відповідях."""

from pathlib import Path

import pytest

from stations.agents import ResearchOutcome
from stations.cli import main
from stations.schema import SiteResult
from stations.storage import read_rows

ARGS = ["stations", "collect", "--limit", "1", "--website", "https://test.example",
        "--location-id", "TEST_1", "--organization", "GTÜ", "--catalog-url",
        "https://catalog.example/TEST_1", "--address", "TEST_address", "--lat", "49", "--lon", "12"]


def setup(monkeypatch, tmp_path, args):
    path = tmp_path / "TEST_data" / "stations.csv"
    monkeypatch.setattr("stations.cli.storage.CSV_PATH", path)
    monkeypatch.setattr("stations.cli.load_dotenv", lambda *args: None)
    monkeypatch.setattr("stations.nearby.enrich_nearby", lambda *args, **kwargs: [])
    monkeypatch.setenv("ANTHROPIC_API_KEY", "TEST_not_a_key")
    monkeypatch.setattr("sys.argv", args)
    return path


def test_no_paid_call_without_confirmation(monkeypatch, tmp_path, capsys):
    path = setup(monkeypatch, tmp_path, ARGS)
    monkeypatch.setattr("stations.agents.research_site", lambda *args: pytest.fail("Unapproved API"))
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert "НЕ виконано" in capsys.readouterr().err
    assert not path.exists()


def test_mock_collect_writes_sourced_station(monkeypatch, tmp_path):
    path = setup(monkeypatch, tmp_path, ARGS + ["--yes"])
    result = SiteResult.model_validate_json((Path(__file__).parent / "fixtures" / "TEST_result.json").read_text(encoding="utf-8"))
    from stations.agents import orchestrate
    from test_orchestrator import TEST_Client, TEST_response, TEST_tool
    client = TEST_Client([TEST_response("tool_use", [TEST_tool("research_site", "dom-test.example")]),
                          TEST_response("end_turn")])
    monkeypatch.setattr("stations.agents.orchestrate", lambda seeds, **kwargs: orchestrate(
        seeds, client=client, research=lambda *args, **kw: ResearchOutcome(result=result, status="ok"), **kwargs))
    main()
    rows = read_rows(path)
    assert len(rows) == 1
    assert rows[0]["pti"] == "yes"
    assert rows[0]["pti_src"]
    assert rows[0]["employees"] == ""
    assert rows[0]["coord_source"] == "catalog"
    monkeypatch.setattr("sys.argv", ARGS + ["--resume", "--yes"])
    monkeypatch.setattr("stations.agents.research_site", lambda *args: pytest.fail("Completed site repeated"))
    main()
    assert len(read_rows(path)) == 1


def test_automatic_resume_selects_pending_after_known_alias(monkeypatch, tmp_path):
    from stations.agents import CollectionOutcome
    from stations.storage import append_rows
    from test_orchestrator import TEST_seed
    path = setup(monkeypatch, tmp_path, ["stations", "collect", "--resume", "--limit", "1", "--yes"])
    completed, pending = TEST_seed(1), TEST_seed(2)
    append_rows([{**completed, "location_id": "TEST_OLD", "website": "https://canonical.example",
                  "company_id": "dom-canonical.example", "collection_status": "partial"}], path)
    monkeypatch.setattr("stations.cli.discovery.discover", lambda **kw: [completed, pending])
    selected = []
    def orchestrate(seeds, **kwargs):
        selected.extend(seeds)
        return CollectionOutcome(report="TEST_report")
    monkeypatch.setattr("stations.agents.orchestrate", orchestrate)
    main()
    assert [seed["location_id"] for seed in selected] == ["TEST_2"]
    assert len(read_rows(path)) == 1


def test_automatic_no_website_has_no_paid_call(monkeypatch, tmp_path):
    from test_orchestrator import TEST_seed
    path = setup(monkeypatch, tmp_path, ["stations", "collect"])
    monkeypatch.setattr("stations.cli.discovery.discover", lambda **kw: [TEST_seed(website=False)])
    monkeypatch.setattr("stations.agents.anthropic.Anthropic", lambda **kw: pytest.fail("No paid API"))
    main()
    assert read_rows(path)[0]["collection_status"] == "no_website"
