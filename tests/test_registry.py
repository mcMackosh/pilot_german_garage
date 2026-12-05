"""Register facts via a mocked web_search loop (synthetic TEST_ data, no network)."""
from types import SimpleNamespace

from stations.registry import Registry, apply, needs_registry, research_company
from test_scout import FakeClient, msg

SRC = "https://www.TEST-register.example/firma/1"


def cited_text(text):
    return SimpleNamespace(type="text", text="TEST_ fact.", citations=[SimpleNamespace(url=SRC + "/", cited_text=text)])


def submit(**facts):
    payload = Registry(**facts).model_dump()
    return SimpleNamespace(type="tool_use", name="submit_registry", id="t1", input=payload)


def fact(value, quote, src=SRC):
    return {"value": value, "src": src, "quote": quote}


def test_keeps_only_facts_quoted_from_an_api_citation():
    text = "Die TEST_ Prüf GmbH ist beim **Amtsgericht Regensburg** unter HRB 1 eingetragen. Gründung 01.01.2007"
    block = submit(legal_form=fact("GmbH", "TEST_ Prüf GmbH"),
                   register_entry=fact("Amtsgericht Regensburg, HRB 1", "Amtsgericht Regensburg unter HRB 1"),
                   founded=fact("2007", "gegründet 2007"),  # not in the cited text
                   managers=[{"name": "TEST_ Max", "role": "Geschäftsführer", "src": "https://other.example", "quote": "TEST_ Max"}])
    client = FakeClient([msg("pause_turn", [], 1), msg("end_turn", [cited_text(text)], 1), msg("tool_use", [block])])
    offered = []
    stream = client.messages.stream
    client.messages.stream = lambda **kw: offered.append([t["name"] for t in kw["tools"]]) or stream(**kw)
    outcome = research_company("TEST_ Prüf GmbH", "https://test.example", client=client)
    assert offered == [["web_search"], ["web_search"], ["web_search", "submit_registry"]]
    assert outcome.result.legal_form.value == "GmbH" and outcome.result.register_entry.value.endswith("HRB 1")
    assert outcome.result.founded is None and outcome.result.managers == []
    assert len(outcome.notes) == 2 and outcome.searches == 2


def test_end_turn_without_submit_is_reminded_once_then_stops():
    text = SimpleNamespace(type="text", text="TEST_", citations=None)
    outcome = research_company("TEST_ GmbH", "", client=FakeClient([msg("end_turn", [text]), msg("end_turn", [text])]))
    assert outcome.result is None and "without submit_registry" in outcome.notes[0]


def test_apply_updates_company_rows_and_adds_new_managers_once():
    rows = [{"row_type": "station", "company_id": "TEST_c", "notes": "old\nregistry: dropped 'TEST_stale'"},
            {"row_type": "station", "company_id": "TEST_other", "notes": ""},
            {"row_type": "person", "company_id": "TEST_c", "person_name": "TEST_ Anna"}]
    result = Registry(register_entry=fact("AG Regensburg, HRB 1", "HRB 1"),
                      managers=[{"name": "TEST_ Anna", "role": "GF", "src": SRC, "quote": "q"},
                                {"name": "TEST_ Ben", "role": "GF", "src": SRC, "quote": "q"}])
    outcome = SimpleNamespace(result=result, notes=["registry: TEST_note"])
    out = apply(rows, "TEST_c", outcome, run_id="r", collected_at="t")
    assert out[0]["register_entry"] == "AG Regensburg, HRB 1" and "legal_form" not in out[0] and out[0]["notes"] == "old\nregistry: TEST_note"
    assert "register_entry" not in out[1]
    assert [r["person_name"] for r in out if r["row_type"] == "person"] == ["TEST_ Anna", "TEST_ Ben"]


def test_needs_registry_only_for_registered_forms():
    assert needs_registry("TEST_ Prüf GmbH") and needs_registry("TEST_ Ertl & Mally Ingenieure Partnerschaft")
    assert needs_registry("TEST_ GmbH & Co. KG") and not needs_registry("Ingenieurbüro TEST_ Schaller")
    assert not needs_registry("TEST_ Agentur") and not needs_registry("")


def test_apply_keeps_facts_found_before():
    rows = [{"row_type": "station", "company_id": "TEST_c", "notes": "", "register_entry": "HRB 42, Amtsgericht TEST",
             "register_entry_src": "OpenRegister TEST"}]
    outcome = SimpleNamespace(result=Registry(register_entry=fact("TEST other", "HRB 9")), notes=[])
    out = apply(rows, "TEST_c", outcome, run_id="r", collected_at="t")
    assert out[0]["register_entry"] == "HRB 42, Amtsgericht TEST" and out[0]["register_entry_src"] == "OpenRegister TEST"
