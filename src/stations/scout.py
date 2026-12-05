"""AI-discovery: агент із web_search знаходить станції, код перевіряє й додає координати через Google.

Станція потрапляє в seed лише з адресою, баченою в результатах пошуку, і координатами
від Google Places із збігом назви та номера будинку. Інакше її відкинуто з причиною.
"""

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import anthropic
from pydantic import BaseModel, Field, ValidationError

from stations import config
from stations.discovery import CENTER, ORG_IDS, haversine, make_seed
from stations.google import GoogleError

SEARCH_USD = 0.01
SAME_PLACE_KM = 0.05


class Candidate(BaseModel):
    organization: Literal["GTÜ", "KÜS", "FSP", "TÜV NORD"]
    company_name: str
    street_address: str
    postcode_city: str
    website: str | None
    source_url: str
    quote: str = Field(max_length=200)


class Candidates(BaseModel):
    candidates: list[Candidate]


@dataclass
class ScoutOutcome:
    candidates: list[Candidate] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    searches: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def estimated_usd(self) -> float:
        tokens = (self.input_tokens * config.INPUT_USD_PER_MILLION
                  + self.output_tokens * config.OUTPUT_USD_PER_MILLION) / 1_000_000
        return tokens + self.searches * SEARCH_USD


def scout_tools(max_searches: int) -> list[dict]:
    return [
        {"type": "web_search_20260318", "name": "web_search", "max_uses": max_searches, "allowed_callers": ["direct"],
         "user_location": {"type": "approximate", "country": "DE", "region": "Bayern", "city": "Regensburg"}},
        {"name": "submit_candidates", "description": "Finish: submit all verified stations (may be empty).",
         "strict": True, "input_schema": anthropic.transform_schema(Candidates.model_json_schema())},
    ]


def scout(*, client=None, radius_km: float = 50, max_searches: int = 20, max_turns: int = 12,
          max_tokens: int = 120_000) -> ScoutOutcome:
    """Один цикл агента-розвідника; результат лише через submit_candidates."""
    client = client or anthropic.Anthropic()
    prompt = (Path(__file__).resolve().parents[2] / "prompts" / "scout_v1.md").read_text(encoding="utf-8")
    task = {"center": {"city": "Regensburg", "lat": CENTER[0], "lon": CENTER[1]}, "radius_km": radius_km,
            "max_searches": max_searches, "organisations": list(ORG_IDS)}
    messages = [{"role": "user", "content": json.dumps(task, ensure_ascii=False)}]
    outcome, reminded = ScoutOutcome(), False
    for turn in range(max_turns):
        if outcome.input_tokens + outcome.output_tokens >= max_tokens:
            outcome.notes.append("Token limit reached before submit_candidates.")
            break
        try:
            with client.messages.stream(model=config.MODEL, max_tokens=config.MAX_OUTPUT_TOKENS, system=prompt,
                                        output_config={"effort": "medium"}, tools=scout_tools(max_searches),
                                        messages=messages) as stream:
                response = stream.get_final_message()
        except anthropic.APIError as error:
            outcome.notes.append(f"API error: {error}")
            break
        usage = response.usage
        outcome.input_tokens += usage.input_tokens + (usage.cache_creation_input_tokens or 0) + (usage.cache_read_input_tokens or 0)
        outcome.output_tokens += usage.output_tokens
        # Some gateways omit usage.server_tool_use; then count the search blocks themselves.
        outcome.searches += (getattr(getattr(usage, "server_tool_use", None), "web_search_requests", 0)
                             or sum(b.type == "server_tool_use" for b in response.content))
        messages.append({"role": "assistant", "content": response.content})
        if response.stop_reason == "pause_turn":
            continue
        if response.stop_reason == "tool_use":
            block = next(b for b in response.content if b.type == "tool_use" and b.name == "submit_candidates")
            try:
                outcome.candidates = Candidates.model_validate(block.input).candidates
                return outcome
            except ValidationError as error:
                outcome.notes.append(f"Invalid submit_candidates: {error}")
                messages.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": block.id,
                                                              "content": str(error), "is_error": True}]})
                continue
        if response.stop_reason != "end_turn" or reminded:
            outcome.notes.append(f"Stopped without submit_candidates (stop_reason={response.stop_reason}).")
            break
        messages.append({"role": "user", "content": "Finish now: call submit_candidates with the verified stations."})
        reminded = True
    else:
        outcome.notes.append("Turn limit reached before submit_candidates.")
    return outcome


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower().replace("ß", "ss").replace("ü", "ue").replace("ö", "oe").replace("ä", "ae"))


def _website(url: str | None) -> str:
    """Web search may return a site without a scheme ("www.x.de"); add https so it has a host."""
    url = (url or "").strip()
    return url if not url or "://" in url else f"https://{url}"


def _domain(url: str | None) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.") if url else ""


def to_seeds(candidates: list[Candidate], google, known: list[dict], *, radius_km: float,
             center: tuple[float, float] = CENTER) -> tuple[list[dict], list[str]]:
    """Кандидати -> seed-рядки; повертає (seeds, повідомлення про відхилені)."""
    seeds, notes = [], []
    seen_domains = {_domain(s.get("website")) for s in known} - {""}
    seen_addresses = {_norm(s["address"]) for s in known}
    for c in candidates:
        label = f"{c.organization} {c.company_name}"
        address = f"{c.street_address}, {c.postcode_city}"
        website = _website(c.website)
        site = _domain(website)
        if _norm(address) in seen_addresses or (site and site in seen_domains and _norm(c.street_address) in " ".join(seen_addresses)):
            notes.append(f"{label}: already known, skipped")
            continue
        try:
            found = google.locate(c.company_name, address, center, radius_km * 1000)
        except GoogleError as error:
            notes.append(f"{label}: Google unavailable ({error}), not added")
            continue
        if isinstance(found, str):
            notes.append(f"{label} ({address}): {found}, not added")
            continue
        lat, lon, how = found
        # Spelling differs between runs ("Str." / "Straße"); the Google point does not.
        twin = next((s for s in [*known, *seeds] if s.get("organization") == c.organization
                     and haversine(lat, lon, (float(s["lat"]), float(s["lon"]))) < SAME_PLACE_KM), None)
        if twin:
            notes.append(f"{label}: same place as {twin['location_id']}, skipped")
            continue
        km = haversine(lat, lon, center)
        if km > radius_km:
            notes.append(f"{label}: {km:.1f} km from center, outside {radius_km:g} km")
            continue
        ident = "ai" + hashlib.sha1(_norm(address).encode()).hexdigest()[:8]
        seed = make_seed(c.organization, ident, c.source_url, c.company_name, address, lat, lon, website)
        seed.update(coord_source="google_places", distance_to_center_km=km,
                    notes=f"AI discovery from web search; source quote: {c.quote} | coordinates: {how}. "
                          + ("No operator website found." if not website else "Website not verified."))
        seeds.append(seed)
        seen_addresses.add(_norm(address))
        if site:
            seen_domains.add(site)
    return seeds, notes


def find_seeds(google, *, radius_km: float = 50, max_searches: int = 20, client=None,
               known: list[dict] = ()) -> tuple[list[dict], ScoutOutcome, list[str]]:
    """Повний discovery: розвідник -> перевірка й координати Google -> seeds, найближчі першими.

    ``known`` are stations already in the CSV; candidates at the same place are skipped.
    """
    outcome = scout(client=client, radius_km=radius_km, max_searches=max_searches)
    seeds, rejected = to_seeds(outcome.candidates, google, list(known), radius_km=radius_km)
    return sorted(seeds, key=lambda s: s["distance_to_center_km"]), outcome, rejected


def max_cost(max_searches: int, max_tokens: int = 120_000) -> float:
    """Орієнтовна стеля вартості розвідника: пошуки + токени за ціною виводу."""
    return max_searches * SEARCH_USD + max_tokens * config.OUTPUT_USD_PER_MILLION / 1_000_000
