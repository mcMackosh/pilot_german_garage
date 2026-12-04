"""Обмежений цикл субагента Messages API без файлових кешів."""

import json
from dataclasses import dataclass, field
from pathlib import Path

import anthropic
from pydantic import ValidationError

from stations import config
from stations.schema import SiteResult
from stations.web import SiteReader, WebError


@dataclass
class ResearchOutcome:
    result: SiteResult | None = None
    status: str = "error"
    notes: list[str] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = config.MODEL

    @property
    def estimated_usd(self) -> float:
        """Орієнтовна ціна без знижок кешу та тарифів проксі."""
        return (self.input_tokens * config.INPUT_USD_PER_MILLION
                + self.output_tokens * config.OUTPUT_USD_PER_MILLION) / 1_000_000


def tools() -> list[dict]:
    """Strict tools; eager streaming вимкнено для збереження strict-гарантій."""
    return [
        {"name": "fetch_page", "description": "Read a page on this operator's site. Returns text, internal links and image metadata, not image contents. Respect robots and page limits.",
         "strict": True, "input_schema": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"], "additionalProperties": False}},
        {"name": "submit_result", "description": "Finish research with sourced company facts and one entry per seed location. Use null for unknown values. Never infer facts from prior knowledge.",
         "strict": True, "input_schema": anthropic.transform_schema(SiteResult.model_json_schema())},
    ]


def validate_evidence(result: SiteResult, reader: SiteReader, ids: set[str]) -> list[str]:
    """Перевірити прив'язку до seed і фактично прочитаних джерел."""
    actual = [location.location_id for location in result.locations]
    if len(actual) != len(ids) or set(actual) != ids:
        raise ValueError("Потрібен рівно один результат для кожного seed location_id.")
    notes = []
    for record in [result.company, *result.locations]:
        values = record.model_dump()
        for key, source in values.items():
            if key.endswith("_src") and source and source not in reader.fetched_text:
                raise ValueError(f"Непрочитане джерело: {key}")
        for key, quote in values.items():
            if key.endswith("_quote") and quote:
                source = values.get(key.removesuffix("_quote") + "_src")
                if not source:
                    raise ValueError(f"Цитата без джерела: {key}")
                if not reader.quote_found(source, quote):
                    notes.append(f"Цитата не знайдена у прочитаному тексті: {key} ({source})")
        fields = ["name", "n_locations", "employees"] if record is result.company else ["address", "pti", "sga", "gga", "lanes"]
        for name in fields:
            value = values.get(name)
            if value is not None and not values.get(f"{name}_src"):
                raise ValueError(f"Значення без джерела: {name}")
            if value is not None and name in {"name", "n_locations", "pti", "sga", "gga"} and not values.get(f"{name}_quote"):
                raise ValueError(f"Значення без цитати: {name}")
            if name in {"employees", "lanes", "n_locations"}:
                basis = values[f"{name}_basis"]
                if (value is None) != (basis == "not_found"):
                    raise ValueError(f"Неузгоджені значення/basis: {name}")
            if value is not None and name in {"employees", "lanes"}:
                if not values.get(f"{name}_confidence") or not values.get(f"{name}_note"):
                    raise ValueError(f"Потрібні confidence і note: {name}")
                if "photo" in values[f"{name}_basis"]:
                    raise ValueError("Фото ще не підтримуються у Фазі 2.")
    return notes


def research_site(website: str, seeds: list[dict], *, client=None, reader=None,
                  max_turns: int = config.MAX_TURNS,
                  max_tokens: int = config.MAX_SITE_TOKENS) -> ResearchOutcome:
    """Дослідити один сайт; викликач сам зберігає результат після завершення."""
    client = client or anthropic.Anthropic()
    reader = reader or SiteReader(website, max_pages=config.MAX_PAGES)
    outcome = ResearchOutcome()
    prompt = (Path(__file__).resolve().parents[2] / "prompts" / config.SUBAGENT_PROMPT).read_text(encoding="utf-8")
    messages = [{"role": "user", "content": json.dumps({"website": website, "seeds": seeds}, ensure_ascii=False)}]
    reminded = False
    for _ in range(max_turns):
        remaining = max_tokens - outcome.input_tokens - outcome.output_tokens
        if remaining <= 0:
            outcome.notes.append("Досягнуто ліміт токенів сайту.")
            break
        try:
            with client.messages.stream(
                model=config.MODEL, max_tokens=min(config.MAX_OUTPUT_TOKENS, remaining),
                output_config={"effort": "medium"}, tools=tools(),
                system=prompt, messages=messages,
            ) as stream:
                response = stream.get_final_message()
        except anthropic.APIStatusError as error:
            outcome.notes.append(f"API HTTP {error.status_code}")
            break
        except anthropic.APIConnectionError:
            outcome.notes.append("Помилка з'єднання з API.")
            break
        except ValueError:
            outcome.notes.append("API повернув некоректний JSON інструмента.")
            break
        outcome.input_tokens += (response.usage.input_tokens
                                 + (getattr(response.usage, "cache_creation_input_tokens", 0) or 0)
                                 + (getattr(response.usage, "cache_read_input_tokens", 0) or 0))
        outcome.output_tokens += response.usage.output_tokens
        outcome.model = response.model
        if response.stop_reason not in {"tool_use", "end_turn"}:
            outcome.notes.append(f"API stop_reason={response.stop_reason}")
            break
        messages.append({"role": "assistant", "content": response.content})
        if response.stop_reason == "end_turn":
            if reminded:
                outcome.notes.append("Немає submit_result після нагадування.")
                break
            messages.append({"role": "user", "content": "Заверши викликом submit_result з наявними фактами; невідоме null."})
            reminded = True
            continue
        results = []
        submitted = None
        for block in response.content:
            if block.type != "tool_use":
                continue
            tool_result = {"type": "tool_result", "tool_use_id": block.id}
            try:
                if block.name == "fetch_page":
                    if set(block.input) != {"url"} or not isinstance(block.input["url"], str):
                        raise ValueError("fetch_page потребує url.")
                    tool_result["content"] = json.dumps(reader.fetch_page(block.input["url"]), ensure_ascii=False)
                elif block.name == "submit_result":
                    submitted = SiteResult.model_validate(block.input)
                    outcome.notes.extend(validate_evidence(submitted, reader, {s["location_id"] for s in seeds}))
                    tool_result["content"] = "Прийнято."
                else:
                    raise ValueError("Невідомий інструмент.")
            except (WebError, ValueError, ValidationError) as error:
                submitted = None
                tool_result.update(content=str(error), is_error=True)
                outcome.notes.append(f"{block.name}: {error}")
            results.append(tool_result)
        if submitted is not None:
            outcome.result = submitted
            outcome.status = "partial" if outcome.notes or submitted.notes else "ok"
            return outcome
        messages.append({"role": "user", "content": results})
    outcome.notes.append("Субагент не передав валідний результат у межах лімітів.")
    return outcome


def station_rows(seeds: list[dict], outcome: ResearchOutcome, *, run_id: str,
                 collected_at: str) -> list[dict]:
    """Перетворити лише валідний submit_result на station-рядки."""
    rows = []
    locations = {loc.location_id: loc for loc in outcome.result.locations} if outcome.result else {}
    company = outcome.result.company.model_dump() if outcome.result else {}
    for seed in seeds:
        row = {**seed, "row_type": "station", "run_id": run_id,
               "collected_at": collected_at, "model": outcome.model,
               "collection_status": outcome.status,
               "notes": "\n".join(outcome.notes + ([outcome.result.notes] if outcome.result else []))}
        row["error"] = row["notes"] if outcome.status == "error" else ""
        for key, value in company.items():
            row["company_" + key if key.startswith("name") else key] = value
        if seed["location_id"] in locations:
            values = locations[seed["location_id"]].model_dump()
            if values["address"] is None:
                values.pop("address")
                values.pop("address_src")
            row.update(values)
        rows.append(row)
    return rows
