"""Register facts of a company (legal form, register entry, founding date, managers) via web_search.

Register portals are not automated (CLAUDE.md, section 6a). Claude searches open pages
(aggregators, the operator's Impressum) and submits facts with a source URL and quote.
A fact is kept only if its quote occurs in a citation the API itself returned for that URL.
"""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import anthropic
from pydantic import BaseModel, Field, ValidationError

from stations import config
from stations.web import _normalize_text

SEARCH_USD = 0.01
LEGAL_FORM = re.compile(r"\b(GmbH|UG|KG|AG|PartG\w*|Partnerschaft|e\.\s?K\.?)(?=\W|$)", re.IGNORECASE)
FACTS = ("legal_form", "register_entry", "founded")


class Fact(BaseModel):
    value: str = Field(max_length=120)
    src: str
    quote: str = Field(max_length=300)


class Manager(BaseModel):
    name: str = Field(max_length=120)
    role: str = Field(max_length=120)
    src: str
    quote: str = Field(max_length=300)


class Registry(BaseModel):
    legal_form: Fact | None = None
    register_entry: Fact | None = Field(None, description="Register court and number, e.g. 'Amtsgericht Regensburg, HRB 10529'.")
    founded: Fact | None = Field(None, description="Founding or first registration date as stated.")
    managers: list[Manager] = []
    notes: str = ""


@dataclass
class RegistryOutcome:
    result: Registry | None = None
    notes: list[str] = field(default_factory=list)
    searches: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def estimated_usd(self) -> float:
        tokens = (self.input_tokens * config.INPUT_USD_PER_MILLION
                  + self.output_tokens * config.OUTPUT_USD_PER_MILLION) / 1_000_000
        return tokens + self.searches * SEARCH_USD


def needs_registry(company_name: str) -> bool:
    """Only registered legal forms; sole proprietors are not in the register."""
    return bool(LEGAL_FORM.search(company_name or ""))


def tools(max_searches: int, *, submit: bool) -> list[dict]:
    """submit_registry is offered only after a text answer, so the facts are cited by the API first."""
    search = {"type": "web_search_20260318", "name": "web_search", "max_uses": max_searches, "allowed_callers": ["direct"]}
    finish = {"name": "submit_registry", "description": "Finish: submit register facts found in the search results; unknown facts null.",
              "input_schema": Registry.model_json_schema()}
    return [search, finish] if submit else [search]


def _key(url: str) -> str:
    return re.sub(r"^https?://(www\.)?", "", url or "").rstrip("/").lower()


def _clean(text: str) -> str:
    return _normalize_text(re.sub(r"[*#|]", " ", text))


def citations(content) -> dict[str, list[str]]:
    """Cited text per URL from the response's text blocks; written by the API, not the model."""
    found: dict[str, list[str]] = {}
    for block in content:
        for citation in getattr(block, "citations", None) or []:
            if getattr(citation, "url", None):
                found.setdefault(_key(citation.url), []).append(_clean(citation.cited_text))
    return found


def verify(result: Registry, cited: dict[str, list[str]]) -> tuple[Registry, list[str]]:
    """Drop every fact or manager whose quote is not in a citation of the same URL."""
    notes = []

    def ok(item) -> bool:
        quote = _clean(item.quote)
        if quote and any(quote in text for text in cited.get(_key(item.src), [])):
            return True
        notes.append(f"registry: dropped '{getattr(item, 'value', None) or item.name}' (quote not in a cited search result)")
        return False

    kept = {name: getattr(result, name) if getattr(result, name) and ok(getattr(result, name)) else None for name in FACTS}
    managers = [manager for manager in result.managers if ok(manager)]
    return Registry(**kept, managers=managers, notes=result.notes), notes


def research_company(name: str, website: str, *, client=None, max_searches: int = 3, max_turns: int = 4) -> RegistryOutcome:
    """One short web_search loop; the result comes only through submit_registry and is verified by code."""
    client = client or anthropic.Anthropic()
    prompt = (Path(__file__).resolve().parents[2] / "prompts" / "registry_v1.md").read_text(encoding="utf-8")
    messages = [{"role": "user", "content": json.dumps({"company_name": name, "website": website}, ensure_ascii=False)}]
    outcome, cited, submit = RegistryOutcome(), {}, False
    for _ in range(max_turns):
        try:
            with client.messages.stream(model=config.MODEL, max_tokens=config.MAX_OUTPUT_TOKENS, system=prompt,
                                        output_config={"effort": "low"}, tools=tools(max_searches, submit=submit),
                                        messages=messages) as stream:
                response = stream.get_final_message()
        except anthropic.APIError as error:
            outcome.notes.append(f"registry: API error: {error}")
            break
        usage = response.usage
        outcome.input_tokens += usage.input_tokens + (usage.cache_creation_input_tokens or 0) + (usage.cache_read_input_tokens or 0)
        outcome.output_tokens += usage.output_tokens
        outcome.searches += (getattr(getattr(usage, "server_tool_use", None), "web_search_requests", 0)
                             or sum(b.type == "server_tool_use" for b in response.content))
        for url, texts in citations(response.content).items():
            cited.setdefault(url, []).extend(texts)
        messages.append({"role": "assistant", "content": response.content})
        if response.stop_reason == "pause_turn":
            continue
        block = next((b for b in response.content if b.type == "tool_use" and b.name == "submit_registry"), None)
        if response.stop_reason == "tool_use" and block:
            try:
                outcome.result, dropped = verify(Registry.model_validate(block.input), cited)
                outcome.notes += dropped
                return outcome
            except ValidationError as error:
                messages.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": block.id,
                                                              "content": str(error), "is_error": True}]})
                continue
        if response.stop_reason != "end_turn" or submit:
            outcome.notes.append(f"registry: stopped without submit_registry (stop_reason={response.stop_reason})")
            break
        messages.append({"role": "user", "content": "Now call submit_registry. Each quote must be copied exactly from "
                                                    "the search result text cited in your answer above."})
        submit = True
    return outcome


def apply(rows: list[dict], company_id: str, outcome: RegistryOutcome, *, run_id: str, collected_at: str) -> list[dict]:
    """Rows with register facts on the company's station rows plus new manager person rows."""
    result = outcome.result or Registry()
    known = {row["person_name"].casefold() for row in rows if row["row_type"] == "person" and row["company_id"] == company_id}
    for row in rows:
        if row["row_type"] == "station" and row["company_id"] == company_id:
            for name in FACTS:
                fact = getattr(result, name)
                # Facts already found (OpenRegister, an earlier run) stay; web search only fills gaps.
                if fact and not row.get(name):
                    row.update({name: fact.value, f"{name}_src": fact.src, f"{name}_quote": fact.quote})
            # A rerun replaces the earlier registry notes instead of piling them up.
            kept = [line for line in row["notes"].split("\n") if line and not line.startswith("registry:")]
            row["notes"] = "\n".join(kept + outcome.notes)
    added = [{"row_type": "person", "run_id": run_id, "collected_at": collected_at, "model": config.MODEL,
              "company_id": company_id, "person_name": m.name, "person_role": m.role, "person_src": m.src,
              "person_quote": m.quote, "person_confidence": "medium"}
             for m in result.managers if m.name.casefold() not in known]
    return rows + added
