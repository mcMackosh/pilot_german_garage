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
        {"name": "view_image", "description": "View a photo discovered by fetch_page. Returns resized image content and source URL. At most six attempts per site; only this site's images are allowed.",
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
            if key.endswith("_src") and source:
                name = key.removesuffix("_src")
                photo = values.get(f"{name}_basis") in {"team_photo_count", "photo_estimate"}
                sources = reader.viewed_images if photo else reader.fetched_text
                if source not in sources:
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
                note = values.get(f"{name}_note")
                if not values.get(f"{name}_confidence") or not note or not note.strip():
                    raise ValueError(f"Потрібні confidence і note: {name}")
    return notes


def research_site(website: str, seeds: list[dict], *, client=None, reader=None,
                  max_turns: int = config.MAX_TURNS,
                  max_tokens: int = config.MAX_SITE_TOKENS) -> ResearchOutcome:
    """Дослідити один сайт; викликач сам зберігає результат після завершення."""
    client = client or anthropic.Anthropic()
    reader = reader or SiteReader(website, max_pages=config.MAX_PAGES, max_images=config.MAX_IMAGES)
    outcome = ResearchOutcome()
    prompt = (Path(__file__).resolve().parents[2] / "prompts" / config.SUBAGENT_PROMPT).read_text(encoding="utf-8")
    messages = [{"role": "user", "content": json.dumps({"website": website, "seeds": seeds,
                 "budgets": {"turns": max_turns, "pages": reader.max_pages if hasattr(reader, "max_pages") else config.MAX_PAGES,
                             "tokens": max_tokens},
                 "completion_rule": "Reserve a turn for submit_result. When a limit is near or a fetch fails due to limits, submit known facts immediately; unknown fields null."}, ensure_ascii=False)}]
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
                elif block.name == "view_image":
                    if set(block.input) != {"url"} or not isinstance(block.input["url"], str):
                        raise ValueError("view_image потребує url.")
                    tool_result["content"] = reader.view_image(block.input["url"])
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
        results.append({"type": "text", "text": f"Remaining turns: {max_turns - _ - 1}. If pages are exhausted or only one turn remains, call submit_result now with known facts and nulls; do not fetch more."})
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


# Orchestrator owns scheduling and persistence, never the extracted facts.
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from uuid import uuid4

from stations import storage
from stations.discovery import group_sites


@dataclass
class CollectionOutcome:
    statuses: dict[str, str] = field(default_factory=dict)
    report: str = ""
    notes: list[str] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    site_cost_usd: float = 0

    @property
    def estimated_usd(self) -> float:
        return self.site_cost_usd + (self.input_tokens * config.INPUT_USD_PER_MILLION
                                    + self.output_tokens * config.OUTPUT_USD_PER_MILLION) / 1_000_000


def orchestrator_tools() -> list[dict]:
    """Only scheduling tools; neither accepts extracted data."""
    return [
        {"name": name, "description": description, "strict": True,
         "input_schema": {"type": "object", "properties": properties,
                          "required": list(properties), "additionalProperties": False}}
        for name, description, properties in [
            ("research_site", "Research each pending site once. Call independent sites in parallel.",
             {"site_id": {"type": "string"}}),
            ("retry_site", "Retry an already researched error/partial site once with a focused hint.",
             {"site_id": {"type": "string"}, "hint": {"type": "string"}}),
        ]
    ]


def compact_summary(site_id: str, outcome: ResearchOutcome) -> dict:
    """Return coverage and short warnings, not rows or full evidence."""
    fields = {name: 0 for name in ("pti", "sga", "gga", "lanes")}
    company_found = []
    if outcome.result:
        for location in outcome.result.locations:
            for name in fields:
                fields[name] += getattr(location, name) is not None
        company_found = [name for name in ("name", "n_locations", "employees")
                         if getattr(outcome.result.company, name) is not None]
    return {"site_id": site_id, "status": outcome.status, "location_fields_found": fields,
            "company_fields_found": company_found,
            "company_fields_missing": [name for name in ("name", "n_locations", "employees") if name not in company_found],
            "warnings": [note[:400] for note in outcome.notes[:4]],
            "notes": outcome.result.notes[:600] if outcome.result else ""}


def orchestrate(seeds: list[dict], *, client=None, research=None, site_client=None,
                path: Path | None = None, resume: bool = False, refresh: bool = False,
                max_turns: int = config.MAX_TURNS, max_tools: int = 40,
                max_parallel: int = 4, site_max_turns: int = config.MAX_TURNS,
                max_pages: int = config.MAX_PAGES, max_images: int = config.MAX_IMAGES,
                max_tokens: int = config.MAX_SITE_TOKENS) -> CollectionOutcome:
    """Run a bounded Messages scheduler; persist each worker directly under a lock.

    Inject clients, research callable and a temporary path for offline tests.
    One retry is permitted per site. Completed companies are never overwritten.
    """
    path = storage.CSV_PATH if path is None else path
    storage.check_collect(resume, path)
    completed = storage.completed_companies(path) if resume and not refresh else set()
    groups = {key: value for key, value in group_sites(seeds).items() if key not in completed}
    result = CollectionOutcome()
    run_id, collected_at = str(uuid4()), datetime.now(UTC).isoformat()
    attempts: dict[str, int] = {}
    outcomes: dict[str, ResearchOutcome] = {}

    def persist(site_id, outcome):
        rows = station_rows(groups[site_id], outcome, run_id=run_id, collected_at=collected_at)
        with storage._LOCK:
            storage.remove_company(site_id, path)
            storage.append_rows(rows, path)
        outcomes[site_id] = outcome
        result.statuses[site_id] = outcome.status

    for site_id, site_seeds in groups.items():
        if not site_seeds[0].get("website"):
            persist(site_id, ResearchOutcome(status="no_website"))
    pending = {key: value for key, value in groups.items() if key not in outcomes}
    if not pending:
        result.report = "No pending operator websites."
        return result
    client = client or anthropic.Anthropic(max_retries=0)
    if research is None:
        site_client = site_client or anthropic.Anthropic(max_retries=0)

        def research(website, site_seeds, *, hint=""):
            reader = SiteReader(website, max_pages=max_pages, max_images=max_images)
            # Hints are task context, not modifications to the subagent's rules.
            context = [dict(seed, notes=(seed.get("notes", "") + "\nRetry hint: " + hint))
                       for seed in site_seeds] if hint else site_seeds
            return research_site(website, context, client=site_client, reader=reader,
                                 max_turns=site_max_turns, max_tokens=max_tokens)

    prompt = (Path(__file__).resolve().parents[2] / "prompts" / "orchestrator_v1.md").read_text(encoding="utf-8")
    tasks = [{"site_id": key, "website": value[0]["website"],
              "organizations": sorted({seed["organization"] for seed in value}),
              "seed_locations": len(value)} for key, value in pending.items()]
    messages = [{"role": "user", "content": json.dumps(tasks, ensure_ascii=False)}]
    used = 0

    def worker(site_id, hint):
        try:
            outcome = research(pending[site_id][0]["website"], pending[site_id], hint=hint)
        except anthropic.APIStatusError as error:
            outcome = ResearchOutcome(notes=[f"API HTTP {error.status_code}"])
        except anthropic.APIConnectionError:
            outcome = ResearchOutcome(notes=["API connection error"])
        persist(site_id, outcome)
        return outcome

    with ThreadPoolExecutor(max_workers=max_parallel) as pool:
        for _ in range(max_turns):
            try:
                with client.messages.stream(model=config.MODEL, max_tokens=config.MAX_OUTPUT_TOKENS,
                                            output_config={"effort": "low"}, system=prompt,
                                            tools=orchestrator_tools(), messages=messages) as stream:
                    response = stream.get_final_message()
            except anthropic.APIStatusError as error:
                result.notes.append(f"Orchestrator API HTTP {error.status_code}")
                break
            except anthropic.APIConnectionError:
                result.notes.append("Orchestrator API connection error")
                break
            except ValueError:
                result.notes.append("Orchestrator invalid tool JSON")
                break
            result.input_tokens += (response.usage.input_tokens
                                    + (getattr(response.usage, "cache_creation_input_tokens", 0) or 0)
                                    + (getattr(response.usage, "cache_read_input_tokens", 0) or 0))
            result.output_tokens += response.usage.output_tokens
            if response.stop_reason not in {"end_turn", "tool_use", "pause_turn"}:
                result.notes.append(f"Orchestrator stop_reason={response.stop_reason}")
                break
            messages.append({"role": "assistant", "content": response.content})
            if response.stop_reason == "end_turn":
                result.report = "\n".join(block.text for block in response.content if block.type == "text")
                break
            if response.stop_reason == "pause_turn":
                continue
            results, futures, scheduled = [], [], set()
            for block in response.content:
                if block.type != "tool_use":
                    continue
                tool_result = {"type": "tool_result", "tool_use_id": block.id}
                try:
                    used += 1
                    if used > max_tools:
                        raise ValueError("Tool budget exhausted")
                    expected = {"site_id", "hint"} if block.name == "retry_site" else {"site_id"}
                    if block.name not in {"research_site", "retry_site"}:
                        raise ValueError("Unknown tool")
                    if not isinstance(block.input, dict) or set(block.input) != expected or not all(isinstance(v, str) for v in block.input.values()):
                        raise ValueError("Invalid tool input")
                    site_id = block.input["site_id"]
                    if site_id not in pending or site_id in scheduled:
                        raise ValueError("Unknown or concurrently scheduled site")
                    count = attempts.get(site_id, 0)
                    if block.name == "research_site" and count or block.name == "retry_site" and (count != 1 or outcomes[site_id].status not in {"error", "partial"}):
                        raise ValueError("Research once; retry error/partial at most once")
                    attempts[site_id] = count + 1
                    scheduled.add(site_id)
                    futures.append((tool_result, site_id, pool.submit(worker, site_id, block.input.get("hint", ""))))
                except ValueError as error:
                    tool_result.update(content=str(error), is_error=True)
                    results.append(tool_result)
            for tool_result, site_id, future in futures:
                outcome = future.result()
                result.site_cost_usd += outcome.estimated_usd
                tool_result["content"] = json.dumps(compact_summary(site_id, outcome), ensure_ascii=False)
                if outcome.status == "error":
                    tool_result["is_error"] = True
                results.append(tool_result)
            if not results:
                result.notes.append("Orchestrator tool_use without tool calls")
                break
            messages.append({"role": "user", "content": results})
            if used >= max_tools:
                result.notes.append("Orchestrator tool budget exhausted")
                break
        else:
            result.notes.append("Orchestrator turn budget exhausted")
    for site_id in pending:
        if site_id not in outcomes:
            persist(site_id, ResearchOutcome(notes=["Not researched: " + ("; ".join(result.notes) or "orchestrator ended early")]))
    if not result.report:
        result.report = json.dumps({"statuses": result.statuses, "limits_or_errors": result.notes}, ensure_ascii=False)
    return result
