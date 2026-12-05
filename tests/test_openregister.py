import json

import pytest

from stations import storage
from stations.openregister import OpenRegister, OpenRegisterError

SEARCH = {"results": [{"company_id": "DE-HRB-TEST-1", "name": "TEST_Prüfbüro GmbH"}]}
FINANCIALS = {"indicators": [{"date": "2024-12-31", "employees": 7, "report_id": "TEST_r1"}]}


class FakeHttp:
    def __init__(self, status=200):
        self.status = status
        self.urls = []

    def __call__(self, url, headers):
        self.urls.append(url)
        body = SEARCH if "autocomplete" in url else FINANCIALS
        return self.status, json.dumps(body).encode()


def client(tmp_path, http):
    return OpenRegister("TEST_KEY", cache_dir=tmp_path / "cache", http=http)


def test_second_call_is_served_from_disk(tmp_path):
    http = FakeHttp()
    assert client(tmp_path, http).search("TEST_Prüfbüro GmbH") == SEARCH["results"]
    again = client(tmp_path, http)
    assert again.search("  test_prüfbüro gmbh ") == SEARCH["results"]
    assert again.financials("DE-HRB-TEST-1") == FINANCIALS
    assert again.financials("DE-HRB-TEST-1") == FINANCIALS
    assert len(http.urls) == 2
    assert again.paid_calls == 1


def test_raw_body_stored_without_key(tmp_path):
    client(tmp_path, FakeHttp()).financials("DE-HRB-TEST-1")
    stored = (tmp_path / "cache" / "financials" / "DE-HRB-TEST-1.json").read_text(encoding="utf-8")
    assert json.loads(stored) == FINANCIALS
    assert "TEST_KEY" not in stored


def test_error_is_not_cached(tmp_path):
    http = FakeHttp(status=402)
    with pytest.raises(OpenRegisterError, match="402"):
        client(tmp_path, http).financials("DE-HRB-TEST-1")
    assert not (tmp_path / "cache").exists()


def test_clean_keeps_register_cache(tmp_path):
    csv_path = tmp_path / "data" / "stations.csv"
    storage.write_rows([], csv_path)
    cache = tmp_path / "cache" / "openregister" / "financials" / "TEST_x.json"
    cache.parent.mkdir(parents=True)
    cache.write_text("{}", encoding="utf-8")
    storage.clean(csv_path)
    assert not csv_path.exists()
    assert cache.exists()


class FakeRegister:
    """TEST client: one search answer and one financials answer."""

    def __init__(self, results, financials):
        self.results, self.fin, self.asked = results, financials, []

    def search(self, name):
        self.asked.append(name)
        return self.results

    def financials(self, company_id):
        return self.fin


ENTRY = {"company_id": "TEST-HRB-1", "name": "TEST Prüfbüro GmbH", "legal_form": "gmbh", "register_type": "HRB",
         "register_number": "42", "register_court": "TEST_Court", "address": {"postal_code": "93047"}}
FIN = {"indicators": [{"date": "2023-12-31", "employees": 18}, {"date": "2024-12-31", "employees": 22},
                      {"date": "2025-12-31", "employees": None}],
       "reports": [{"report_end_date": "2024-12-31", "published_at": "2026-02-20"}]}


def station(**extra):
    return {"row_type": "station", "company_id": "dom-test", "company_name": "TEST Prüfbüro GmbH",
            "address": "TEST_Str. 1, 93047 TEST_City", "register_entry": "", "employees": "2",
            "employees_basis": "team_list_count", "notes": "", **extra}


def test_register_facts_use_newest_year_with_a_number():
    from stations.openregister import apply
    rows = apply([station(), station(location_id="TEST_2")], FakeRegister([ENTRY], FIN), lambda name: True)
    assert all(row["employees"] == "22" and row["employees_basis"] == "register_report" for row in rows)
    assert rows[0]["register_entry"] == "HRB 42, Amtsgericht TEST_Court" and rows[0]["legal_form"] == "GmbH"
    assert "2024-12-31" in rows[0]["employees_note"] and "2026-02-20" in rows[0]["employees_note"]
    assert "at least 2" in rows[0]["notes"]


def test_no_matching_entry_changes_nothing():
    from stations.openregister import apply
    other = dict(ENTRY, name="TEST Other GmbH", address={"postal_code": "10115"})
    client = FakeRegister([other], FIN)
    [row] = apply([station()], client, lambda name: True)
    assert row["employees"] == "2" and row["register_entry"] == ""


def test_companies_without_legal_form_or_with_entry_are_not_searched():
    from stations.openregister import apply
    client = FakeRegister([ENTRY], FIN)
    apply([station(register_entry="HRB 1"), station(company_id="dom-b", company_name="TEST Einzelbüro")],
          client, lambda name: "GmbH" in name)
    assert client.asked == []


def test_old_report_or_stated_site_number_keeps_website_value():
    from datetime import date
    from stations.openregister import register_choice
    facts = {"register_entry": "HRB 42", "employees": "50", "employees_basis": "register_report",
             "employees_src": "OpenRegister TEST annual report 2015-12-31", "employees_note": "50 employees in 2015."}
    old = register_choice(station(), facts, today=date(2026, 12, 5))
    assert "employees" not in old and "older than 3 years" in old["notes"] and old["register_entry"] == "HRB 42"
    recent = dict(facts, employees_src="OpenRegister TEST annual report 2024-12-31")
    stated = register_choice(station(employees="125", employees_basis="stated_number"), recent, today=date(2026, 12, 5))
    assert "employees" not in stated and "states its own number" in stated["notes"]
    used = register_choice(station(), recent, today=date(2026, 12, 5))
    assert used["employees"] == "50"
