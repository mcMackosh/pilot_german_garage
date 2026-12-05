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
    monkeypatch.setattr("stations.agents.site_unreachable", lambda website: None)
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
    path = setup(monkeypatch, tmp_path, ["stations", "collect", "--discovery", "ai", "--resume", "--limit", "1", "--yes"])
    completed, pending = TEST_seed(1), TEST_seed(2)
    append_rows([{**completed, "location_id": "TEST_OLD", "website": "https://canonical.example",
                  "company_id": "dom-canonical.example", "collection_status": "partial"}], path)
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "TEST_not_a_key")
    monkeypatch.setattr("stations.cli.ai_seeds", lambda args, parser: [completed, pending])
    selected = []
    def orchestrate(seeds, **kwargs):
        selected.extend(seeds)
        return CollectionOutcome(report="TEST_report")
    monkeypatch.setattr("stations.agents.orchestrate", orchestrate)
    main()
    assert [seed["location_id"] for seed in selected] == ["TEST_2"]
    assert len(read_rows(path)) == 1


def test_automatic_without_confirmation_has_no_paid_call(monkeypatch, tmp_path, capsys):
    path = setup(monkeypatch, tmp_path, ["stations", "collect", "--discovery", "ai"])
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "TEST_not_a_key")
    monkeypatch.setattr("stations.scout.anthropic.Anthropic", lambda **kw: pytest.fail("No paid API"))
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2 and "НЕ виконано" in capsys.readouterr().err
    assert not path.exists()


def test_catalog_discovery_is_default_and_stops_before_paid_call(monkeypatch, tmp_path, capsys):
    from stations.discovery import make_seed

    path = setup(monkeypatch, tmp_path, ["stations", "collect", "--limit", "2"])
    seed = make_seed("KÜS", "1", "https://test.example/api#adressid=1", "TEST_Büro", "TEST_Str. 1", 49.0, 12.1,
                     "https://test-buero.example")
    calls = []
    monkeypatch.setattr("stations.catalogs.catalog_seeds", lambda *a, **kw: calls.append(kw) or ([seed], ["TEST_note"]))
    monkeypatch.setattr("stations.agents.site_unreachable", lambda url: "")
    monkeypatch.setattr("stations.agents.orchestrate", lambda *a, **kw: pytest.fail("No paid API"))
    with pytest.raises(SystemExit) as error:
        main()
    out = capsys.readouterr()
    assert error.value.code == 2 and "НЕ виконано" in out.err and "Catalog discovery: 1 stations" in out.out
    assert calls[0]["plz"] == "93047" and not path.exists()


def test_automatic_without_google_key_refuses(monkeypatch, tmp_path, capsys):
    setup(monkeypatch, tmp_path, ["stations", "collect", "--discovery", "ai", "--yes"])
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2 and "GOOGLE_MAPS_API_KEY" in capsys.readouterr().err


def test_pick_reachable_fills_limit_and_keeps_unreachable_as_errors():
    from stations.cli import pick_reachable
    seeds = [{"location_id": f"TEST_{i}", "website": f"https://TEST-{i}.example"} for i in range(4)]
    seeds.append({"location_id": "TEST_nosite", "website": ""})
    down = {"https://TEST-0.example": "TEST_timeout"}
    picked = pick_reachable(seeds, 2, check=lambda website: down.get(website), snapshot=lambda website: "")
    assert [s["location_id"] for s in picked] == ["TEST_1", "TEST_2", "TEST_0"]
    assert picked[-1]["unreachable"] == "TEST_timeout"


def test_pick_reachable_uses_archived_copy_of_dead_site():
    from stations.cli import pick_reachable
    seeds = [{"location_id": "TEST_0", "website": "https://TEST-0.example"},
             {"location_id": "TEST_1", "website": "https://TEST-1.example"}]
    picked = pick_reachable(seeds, 5, check=lambda website: "TEST_timeout" if "0" in website else None,
                            snapshot=lambda website: "20260412033319")
    assert picked[0]["archive"] == "20260412033319" and "unreachable" not in picked[0]
    assert "archive" not in picked[1]


def test_unreachable_site_is_error_without_research(tmp_path):
    from stations.agents import orchestrate
    from test_orchestrator import TEST_seed
    path = tmp_path / "TEST_data" / "stations.csv"
    seed = dict(TEST_seed(1), unreachable="TEST_timeout")
    orchestrate([seed], path=path, research=lambda *a, **k: pytest.fail("researched"))
    rows = read_rows(path)
    assert rows[0]["collection_status"] == "error" and "TEST_timeout" in rows[0]["error"]
    assert "unreachable" not in rows[0]


def test_error_seeds_returns_only_unknown_error_stations():
    from stations.cli import SEED_KEYS, error_seeds
    base = dict({key: "" for key in SEED_KEYS}, lat="49.1", lon="12.1")
    rows = [dict(base, row_type="station", location_id="TEST_err", collection_status="error", notes="TEST_old"),
            dict(base, row_type="station", location_id="TEST_ok", collection_status="partial"),
            dict(base, row_type="station", location_id="TEST_again", collection_status="error")]
    seeds = error_seeds(rows, [{"location_id": "TEST_again"}])
    assert [s["location_id"] for s in seeds] == ["TEST_err"] and "notes" not in seeds[0]
    assert seeds[0]["lat"] == 49.1


def test_archived_sources_point_to_snapshot_but_keep_google_links():
    from stations.agents import archived_sources
    rows = [{"address_src": "https://www.TEST-site.example/kontakt", "person_src": "https://other.example/x",
             "photo_src_url": "https://www.google.com/maps/search/?api=1", "notes": "https://www.TEST-site.example/"}]
    out = archived_sources(rows, "https://www.TEST-site.example/", "20260412033319")[0]
    assert out["address_src"] == "https://web.archive.org/web/20260412033319/https://www.TEST-site.example/kontakt"
    assert out["person_src"] == "https://other.example/x" and out["photo_src_url"].startswith("https://www.google.com")
    assert out["notes"] == "https://www.TEST-site.example/"


def test_redo_selects_only_named_completed_company(monkeypatch, tmp_path):
    from stations.agents import CollectionOutcome
    from stations.storage import append_rows
    from test_orchestrator import TEST_seed
    path = setup(monkeypatch, tmp_path, ["stations", "collect", "--discovery", "ai", "--resume",
                                         "--redo", "dom-one.example", "--yes"])
    one, two = TEST_seed(1), TEST_seed(2)
    one.update(website="https://one.example", company_id="dom-one.example")
    two.update(website="https://two.example", company_id="dom-two.example")
    append_rows([{**one, "collection_status": "partial"}, {**two, "collection_status": "partial"}], path)
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "TEST_not_a_key")
    monkeypatch.setattr("stations.cli.ai_seeds", lambda args, parser: [one, two])
    calls = []
    monkeypatch.setattr("stations.agents.orchestrate",
                        lambda seeds, **kwargs: calls.append((seeds, kwargs)) or CollectionOutcome(report="TEST_report"))
    main()
    seeds, kwargs = calls[0]
    assert [seed["company_id"] for seed in seeds] == ["dom-one.example"] and kwargs["refresh"] is True


def test_redo_unknown_company_or_without_resume_refuses(monkeypatch, tmp_path):
    from test_orchestrator import TEST_seed
    setup(monkeypatch, tmp_path, ["stations", "collect", "--discovery", "ai", "--redo", "dom-x.example", "--yes"])
    with pytest.raises(SystemExit):
        main()
    path = setup(monkeypatch, tmp_path, ["stations", "collect", "--discovery", "ai", "--resume",
                                         "--redo", "dom-missing.example", "--yes"])
    from stations.storage import append_rows
    append_rows([{**TEST_seed(1), "collection_status": "partial"}], path)
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "TEST_not_a_key")
    monkeypatch.setattr("stations.cli.ai_seeds", lambda args, parser: [TEST_seed(1)])
    monkeypatch.setattr("stations.agents.orchestrate", lambda *a, **kw: pytest.fail("No paid API"))
    with pytest.raises(SystemExit):
        main()


def test_refresh_nearby_replaces_old_rows(monkeypatch, tmp_path):
    from stations.storage import append_rows
    path = setup(monkeypatch, tmp_path, ["stations", "collect", "--resume", "--nearby-only", "--refresh-nearby"])
    append_rows([{"row_type": "station", "location_id": "TEST_1", "lat": "49", "lon": "12"},
                 {"row_type": "nearby", "target_id": "TEST_1", "nb_category": "workshop", "nb_name": "TEST_old"}], path)
    monkeypatch.setattr("stations.nearby.enrich_nearby", lambda targets, **kwargs: [
        {"row_type": "nearby", "target_id": target["location_id"], "nb_category": "workshop", "nb_name": "TEST_new"} for target in targets])
    main()
    names = [row["nb_name"] for row in read_rows(path) if row["row_type"] == "nearby"]
    assert names == ["TEST_new"]


def test_tuev_rows_alone_do_not_count_as_surroundings(monkeypatch, tmp_path):
    from stations.storage import append_rows
    path = setup(monkeypatch, tmp_path, ["stations", "collect", "--resume", "--nearby-only"])
    append_rows([{"row_type": "station", "location_id": "TEST_1", "lat": "49", "lon": "12"},
                 {"row_type": "nearby", "target_id": "TEST_1", "nb_category": "tuev_sued_osm", "nb_name": "TEST_tsd"}], path)
    asked = []
    monkeypatch.setattr("stations.nearby.enrich_nearby", lambda targets, **kwargs: asked.extend(targets) or [])
    main()
    assert [target["location_id"] for target in asked] == ["TEST_1"]


def test_run_without_yes_shows_plan_and_spends_nothing(monkeypatch, tmp_path, capsys):
    path = setup(monkeypatch, tmp_path, ["stations", "run", "--limit", "2"])
    seeds = [{"location_id": "TEST_1", "organization": "KÜS", "catalog_url": "https://catalog.example/TEST_1",
              "website": "https://test.example", "address": "TEST_addr", "company_name": "TEST_firm",
              "lat": 49.0, "lon": 12.0, "coord_source": "catalog", "distance_to_center_km": 1.0}]
    monkeypatch.setattr("stations.cli.catalog_seeds", lambda args: seeds)
    monkeypatch.setattr("stations.cli.ai_seeds", lambda *args, **kwargs: pytest.fail("Scout is paid"))
    monkeypatch.setattr("stations.cli.collect_registry", lambda *args: pytest.fail("Registry is paid"))
    monkeypatch.setattr("stations.agents.research_site", lambda *args, **kwargs: pytest.fail("Agents are paid"))
    with pytest.raises(SystemExit):
        main()
    out = capsys.readouterr().out
    assert "Pipeline (stations run)" in out and "runs only with --yes" in out
    assert not path.exists()


def test_error_seeds_turn_csv_numbers_back_into_numbers():
    from stations.cli import SEED_KEYS, error_seeds
    row = {key: "" for key in SEED_KEYS} | {"row_type": "station", "collection_status": "error", "location_id": "TEST_e",
                                           "lat": "49.1", "lon": "12.1", "n_locations_catalog_seen": "1"}
    [seed] = error_seeds([row], [])
    assert seed["n_locations_catalog_seen"] == 1 and seed["lat"] == 49.1


def test_catalog_count_compares_as_number():
    from stations.agents import apply_catalog
    row = {"n_locations": "2", "notes": ""}
    apply_catalog(row, {"n_locations_catalog_seen": 3, "organization": "KÜS"})
    assert "lists 3" in row["notes"]


def test_run_without_yes_writes_nothing_even_without_new_sites(monkeypatch, tmp_path, capsys):
    path = setup(monkeypatch, tmp_path, ["stations", "run", "--limit", "2"])
    monkeypatch.setattr("stations.cli.catalog_seeds", lambda args: [])
    monkeypatch.setattr("stations.cli.collect_openregister", lambda: pytest.fail("OpenRegister uses credits"))
    monkeypatch.setattr("stations.cli.collect_nearby", lambda args: pytest.fail("Nearby writes rows"))
    with pytest.raises(SystemExit):
        main()
    assert not path.exists()
