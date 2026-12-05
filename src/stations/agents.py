"""Обмежений цикл субагента Messages API без файлових кешів."""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import dataclasses

import anthropic
from pydantic import ValidationError

from stations import config
from stations.google import GoogleError, PlaceMatch
from stations.schema import Extras, SiteResult
from stations.web import ARCHIVE_HOST, Photo, SiteReader, WebError, image_blocks, keyword_hits, to_jpeg


@dataclass
class ResearchOutcome:
    result: SiteResult | None = None
    extras: Extras | None = None
    photos: list[Photo] = field(default_factory=list)
    places: dict[str, PlaceMatch] = field(default_factory=dict)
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


# A strict SiteResult schema plus the other tools exceeds the API grammar limit (HTTP 400), and a JSON
# string parameter invites escaping errors. Result tools are therefore plain (non-strict) object schemas,
# validated locally with pydantic; errors go back to the agent as tool errors.
RESULT_SCHEMA = SiteResult.model_json_schema()
EXTRAS_SCHEMA = Extras.model_json_schema()


def tools(google: bool = False) -> list[dict]:
    """Simple tools are strict; result tools are plain schemas validated locally (see above)."""
    optional = [
        {"name": "google_photos", "description": "Google photos of one seed location, in two batches. more=false: the first 5 Google Places photos plus up to 3 Street View shots. more=true (only after more=false, and only if no photo so far shows the inspection hall interior): Places photos 6-10. Returns images with photo_ids. Hard-limited and billed: each batch at most once per location.",
         "strict": True, "input_schema": {"type": "object", "properties": {"location_id": {"type": "string"}, "more": {"type": "boolean"}},
                                          "required": ["location_id", "more"], "additionalProperties": False}},
    ] if google else []
    return optional + [
        {"name": "submit_extras", "description": "Save contacts, named people, photo notes and photo evidence ids. Call before submit_result; later calls replace earlier ones. Inputs are validated locally. phone, email and opening_hours are objects {value, src, quote}, never plain strings.",
         "input_schema": EXTRAS_SCHEMA},
        {"name": "fetch_page", "description": "Read a page on this operator's site. Returns text, internal links and image metadata, not image contents. Respect robots and page limits.",
         "strict": True, "input_schema": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"], "additionalProperties": False}},
        {"name": "view_image", "description": "View a photo discovered by fetch_page. Returns resized image content and source URL. At most six attempts per site; only this site's images are allowed.",
         "strict": True, "input_schema": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"], "additionalProperties": False}},
        {"name": "save_progress", "description": "Save a validated full snapshot of facts found so far, same schema as submit_result; unknown fields null. Call every 3-4 pages read and before photos; it may share a turn with fetch_page. Does not finish research. Inputs are validated locally.",
         "input_schema": RESULT_SCHEMA},
        {"name": "submit_result", "description": "Finish research with sourced company facts and one entry per seed location. Use null for unknown values. Never infer facts from prior knowledge. Inputs are validated locally.",
         "input_schema": RESULT_SCHEMA},
    ]


def quote_feedback(notes: list[str]) -> str:
    """Tell the agent which values were left empty, so it can resubmit them with verbatim quotes."""
    unverified = [note for note in notes if note.startswith("Unverified")]
    if not unverified:
        return ""
    return ("\nThese values were left empty because their quotes were not found verbatim on the cited page:\n- "
            + "\n- ".join(unverified) + "\nIf you can, submit again with exact quotes copied from the page text "
            "(no '...', no translation); otherwise submit unchanged.")


def clear(record, name: str) -> None:
    """Empty a field and its evidence: an unverified value is not shown as data (quality over quantity)."""
    for suffix in ("", "_src", "_quote", "_confidence", "_note"):
        if hasattr(record, name + suffix):
            setattr(record, name + suffix, None)
    if hasattr(record, name + "_basis"):
        setattr(record, name + "_basis", "not_found")


def validate_evidence(result: SiteResult, reader: SiteReader, ids: set[str]) -> list[str]:
    """Перевірити прив'язку до seed і фактично прочитаних джерел."""
    actual = [location.location_id for location in result.locations]
    if len(actual) != len(ids) or set(actual) != ids:
        raise ValueError("Потрібен рівно один результат для кожного seed location_id.")
    notes = []
    for record in [result.company, *result.locations]:
        values = record.model_dump()
        # A location's note goes only to that location's row (see station_rows).
        tag = f"[{values['location_id']}] " if "location_id" in values else ""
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
                    name = key.removesuffix("_quote")
                    notes.append(f"{tag}Unverified, left empty: {name} = {values.get(name)!r} "
                                 f"(quote not found verbatim on {source})")
                    clear(record, name)
                    values = record.model_dump()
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


def validate_extras(extras: Extras, reader: SiteReader, ids: set[str]) -> list[str]:
    """Джерела контактів і людей мають бути прочитаними сторінками; фото - переглянутими."""
    notes = []
    photo_ids = {photo.photo_id for photo in reader.photos}
    if not {item.location_id for item in extras.locations} <= ids:
        raise ValueError("extras: невідомий location_id.")
    records = [(f"{item.location_id}.{name}", contact) for item in extras.locations
               for name in ("phone", "email", "opening_hours") if (contact := getattr(item, name))]
    records += [(f"person {person.name}", person) for person in extras.people]
    for label, record in records:
        if record.src not in reader.fetched_text:
            raise ValueError(f"extras: непрочитане джерело: {label}")
        if not reader.quote_found(record.src, record.quote):
            notes.append(f"Unverified, left out: {label} = {getattr(record, 'value', None) or record.name!r} "
                         f"(quote not found verbatim on {record.src})")
            for item in extras.locations:
                for name in ("phone", "email", "opening_hours"):
                    if getattr(item, name) is record:
                        setattr(item, name, None)
            extras.people = [person for person in extras.people if person is not record]
    referenced = set(extras.employees_photo_ids) | {pid for item in extras.locations for pid in item.lanes_photo_ids}
    referenced |= {note.photo_id for note in extras.photos}
    if not referenced <= photo_ids:
        raise ValueError(f"extras: невідомі photo_id: {sorted(referenced - photo_ids)}")
    if not {note.location_id for note in extras.photos if note.location_id} <= ids:
        raise ValueError("extras: photos[].location_id невідомий.")
    return notes


def archived_sources(rows: list[dict], website: str, stamp: str) -> list[dict]:
    """Point the operator's own source URLs at the snapshot they came from; Google links stay as they are."""
    root = (urlsplit(website).hostname or "").removeprefix("www.")
    for row in rows:
        for key, value in row.items():
            if not (key.endswith("_src") or key == "photo_src_url") or not str(value).startswith("http"):
                continue
            host = urlsplit(value).hostname or ""
            if host == root or host.endswith("." + root):
                row[key] = f"https://{ARCHIVE_HOST}/web/{stamp}/{value}"
    return rows


def site_unreachable(website: str) -> str | None:
    """Free check before paid research: robots.txt and the start page must load; returns the reason if not."""
    try:
        SiteReader(website, max_pages=1, max_images=0).fetch_page(website)
    except WebError as error:
        return str(error)
    return None


def google_photos_result(google, reader, outcome: ResearchOutcome, seeds: dict[str, dict], location_id: str,
                         done: set[tuple[str, bool]], more: bool = False):
    """Виконати google_photos: фото додаються в reader, а місце - у outcome."""
    if location_id not in seeds:
        raise ValueError("Невідомий location_id.")
    if more and (location_id, False) not in done:
        raise ValueError("Call google_photos with more=false for this location first.")
    if (location_id, more) in done:
        return "Already provided for this location; reuse the earlier photo_ids."
    done.add((location_id, more))
    try:
        match, raws = google.photos_for(seeds[location_id], more=more)
    except GoogleError as error:
        outcome.notes.append(f"google_photos: {error}")
        raise ValueError(f"Google photos unavailable: {error}") from None
    outcome.places[location_id] = match
    if not raws:
        return match.note + " No Google images were requested or available."
    blocks = []
    for raw in raws:
        photo = reader.add_photo(raw.source, to_jpeg(raw.jpeg), raw.src_url, location_id=location_id,
                                 attribution=raw.attribution, captured=raw.captured)
        label = "Google Places photo" if raw.source == "places" else f"Google Street View (captured {raw.captured or 'unknown'})"
        blocks += image_blocks(photo.jpeg, f"photo_id: {photo.photo_id}\n{label}\nImage source: {raw.src_url}\nlocation_id: {location_id}")
    return blocks + [{"type": "text", "text": match.note + " Verify the signage shows this operator before using a photo."}]


_NOT_PHOTO = re.compile(r"logo|icon|favicon|sprite|badge|siegel|banner|\.svg(?:$|\?)|/flags?/", re.IGNORECASE)


def site_photo_candidates(reader, result: SiteResult, limit: int = 12) -> list[dict]:
    """Site photos to suggest when the agent viewed none, while lanes or staff are not stated in text."""
    if getattr(reader, "_images", 1) or not getattr(reader, "max_images", 0):
        return []
    stated = (result.company.employees_basis == "stated_number"
              and all(location.lanes_basis == "stated_number" for location in result.locations))
    if stated:
        return []
    found = [{"url": url, "page": page} for url, page in getattr(reader, "discovered_images", {}).items()
             if not _NOT_PHOTO.search(url)]
    return found[:limit]


def google_unasked(google, result: SiteResult, done: set[tuple[str, bool]]) -> list[str]:
    """Locations with unknown or only weak (low confidence) lanes for which google_photos(more=false) was never called."""
    if google is None or getattr(google, "stopped", ""):
        return []
    return [location.location_id for location in result.locations
            if (location.lanes is None or location.lanes_confidence == "low")
            and (location.location_id, False) not in done]


def research_site(website: str, seeds: list[dict], *, client=None, reader=None, google=None,
                  max_turns: int = config.MAX_TURNS,
                  max_tokens: int = config.MAX_SITE_TOKENS,
                  missing_fields: list[str] | None = None) -> ResearchOutcome:
    """Дослідити один сайт; викликач сам зберігає результат після завершення."""
    client = client or anthropic.Anthropic()
    reader = reader or SiteReader(website, max_pages=config.MAX_PAGES, max_images=config.MAX_IMAGES)
    outcome = ResearchOutcome(photos=reader.photos)
    seeds_by_id = {seed["location_id"]: seed for seed in seeds}
    google_done: set[tuple[str, bool]] = set()
    prompt = (Path(__file__).resolve().parents[2] / "prompts" / config.SUBAGENT_PROMPT).read_text(encoding="utf-8")
    archive = getattr(reader, "archive", "")
    # The whole site is read first (code, free), so the agent knows where every fact is mentioned.
    crawled = reader.crawl(config.CRAWL_MAX_PAGES) if hasattr(reader, "crawl") else []
    hits = keyword_hits({url: reader.fetched_text[url] for url in crawled})
    messages = [{"role": "user", "content": json.dumps({"website": website, "seeds": seeds,
                 "site_pages": crawled, "keyword_hits": hits,
                 "unread_pages": dict(list(getattr(reader, "unread", {}).items())[:30]),
                 "archived_copy": f"{archive[:4]}-{archive[4:6]}-{archive[6:8]}" if archive else None,
                 "missing_fields": missing_fields,
                 "budgets": {"turns": max_turns, "pages": reader.max_pages if hasattr(reader, "max_pages") else config.MAX_PAGES,
                             "tokens": max_tokens},
                 "completion_rule": "Reserve a turn for submit_result. When a limit is near or a fetch fails due to limits, submit known facts immediately; unknown fields null."}, ensure_ascii=False)}]
    reminded = False
    # Verification notes of the latest submission only, so a corrected quote clears its old note.
    checked = {"evidence": [], "extras": []}
    quote_chance = True
    google_chance = True
    site_chance = True
    for _ in range(max_turns):
        remaining = max_tokens - outcome.input_tokens - outcome.output_tokens
        if remaining <= 0:
            outcome.notes.append("Досягнуто ліміт токенів сайту.")
            break
        finishing = (_ == max_turns - 1
                     or remaining <= max(config.MAX_OUTPUT_TOKENS * 2, outcome.input_tokens // max(1, _)))
        # Exhausted pages remove only fetch_page: photos (site and Google) need no pages.
        pages_done = getattr(reader, "_pages", 0) >= getattr(reader, "max_pages", config.MAX_PAGES)
        available_tools = [item for item in tools(google is not None)
                           if (not finishing or item["name"] == "submit_result")
                           and not (pages_done and item["name"] == "fetch_page")]
        if getattr(reader, "max_images", config.MAX_IMAGES) == 0:
            available_tools = [item for item in available_tools if item["name"] != "view_image"]
        try:
            with client.messages.stream(
                model=config.MODEL, max_tokens=min(config.MAX_OUTPUT_TOKENS, remaining),
                output_config={"effort": "medium"}, tools=available_tools,
                system=prompt, messages=messages,
            ) as stream:
                response = stream.get_final_message()
        except anthropic.APIStatusError as error:
            outcome.notes.append(f"API HTTP {error.status_code}: {error.message}")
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
        failed = False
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
                elif block.name == "google_photos":
                    if google is None or set(block.input) != {"location_id", "more"}:
                        raise ValueError("google_photos недоступний або потребує location_id і more.")
                    tool_result["content"] = google_photos_result(google, reader, outcome, seeds_by_id,
                                                                  block.input["location_id"], google_done,
                                                                  more=block.input["more"] is True)
                elif block.name == "submit_extras":
                    candidate_extras = Extras.model_validate(block.input)
                    checked["extras"] = validate_extras(candidate_extras, reader, set(seeds_by_id))
                    outcome.extras = candidate_extras
                    tool_result["content"] = "Прийнято." + quote_feedback(checked["extras"])
                elif block.name in {"submit_result", "save_progress"}:
                    candidate = SiteResult.model_validate(block.input)
                    checked["evidence"] = validate_evidence(candidate, reader, {s["location_id"] for s in seeds})
                    outcome.result = candidate
                    feedback = quote_feedback(checked["evidence"])
                    # One chance to fix quotes before finishing, if a turn is left for it.
                    unasked = (google_unasked(google, candidate, google_done)
                               if block.name == "submit_result" and google_chance and _ < max_turns - 2 else [])
                    photos = (site_photo_candidates(reader, candidate)
                              if block.name == "submit_result" and site_chance and _ < max_turns - 2 else [])
                    if block.name == "submit_result" and feedback and quote_chance and _ < max_turns - 1:
                        quote_chance = False
                    elif photos:
                        site_chance = False
                        feedback += (" Not finished yet: you viewed no photo of the operator's website. Site photos rank "
                                     "above Google photos. View up to 6 that may show the inspection hall, gates or the "
                                     "team (view_image), update lanes/employees and photo notes, then call submit_result "
                                     "again. Candidates (image, page): " + json.dumps(photos, ensure_ascii=False))
                    elif unasked:
                        google_chance = False
                        feedback += (" Not finished yet: call google_photos with more=false for "
                                     f"{', '.join(unasked)} (lanes unknown or only a weak estimate), then call submit_result again.")
                    elif block.name == "submit_result":
                        submitted = candidate
                    tool_result["content"] = "Прийнято." + feedback
                else:
                    raise ValueError("Невідомий інструмент.")
            except (WebError, ValueError, ValidationError) as error:
                failed = True
                tool_result.update(content=str(error), is_error=True)
                outcome.notes.append(f"{block.name}: {error}")
            results.append(tool_result)
        # Finish only when every tool call of this turn succeeded, so the agent can fix a failed one.
        if submitted is not None and not failed:
            outcome.result = submitted
            outcome.notes += checked["evidence"] + checked["extras"]
            outcome.status = "partial" if outcome.notes or submitted.notes else "ok"
            if not reader.fetched_text:
                outcome.status = "error"
                outcome.notes.append("No page of the website could be read.")
            return outcome
        results.append({"type": "text", "text": f"Remaining turns: {max_turns - _ - 1}. If pages are exhausted or only one turn remains, call submit_result now with known facts and nulls; do not fetch more."})
        messages.append({"role": "user", "content": results})
    outcome.notes += checked["evidence"] + checked["extras"]
    if outcome.result is not None and reader.fetched_text:
        outcome.status = "partial"
        outcome.notes.append("Збережено валідний проміжний результат; фінальне завершення не отримано.")
    else:
        outcome.notes.append("Субагент не передав валідний результат у межах лімітів.")
    return outcome


def own_notes(notes: list[str], location_id: str) -> list[str]:
    """Site notes plus this location's tagged notes, without the tag."""
    tag = f"[{location_id}] "
    return [note.removeprefix(tag) for note in notes if not re.match(r"\[[^\]]+\] ", note) or note.startswith(tag)]


def station_rows(seeds: list[dict], outcome: ResearchOutcome, *, run_id: str,
                 collected_at: str) -> list[dict]:
    """Перетворити лише валідний submit_result на station-рядки."""
    rows = []
    _, mapping = finalize_photos(seeds, outcome)
    locations = {loc.location_id: loc for loc in outcome.result.locations} if outcome.result else {}
    company = outcome.result.company.model_dump() if outcome.result else {}
    for seed in seeds:
        row = {**{k: v for k, v in seed.items() if k not in SEED_ONLY}, "row_type": "station", "run_id": run_id,
               "collected_at": collected_at, "model": outcome.model,
               "collection_status": outcome.status,
               "notes": "\n".join(own_notes(outcome.notes, seed["location_id"]) + ([outcome.result.notes] if outcome.result else []))}
        row["error"] = row["notes"] if outcome.status == "error" else ""
        for key, value in company.items():
            row["company_" + key if key.startswith("name") else key] = value
        if seed["location_id"] in locations:
            values = locations[seed["location_id"]].model_dump()
            if values["address"] is None:
                values.pop("address")
                values.pop("address_src")
            row.update(values)
        row.update(extras_fields(seed["location_id"], outcome, mapping))
        if match := outcome.places.get(seed["location_id"]):
            row.update(place_id=match.place_id, place_lat=match.lat, place_lon=match.lon, place_match_note=match.note)
        apply_catalog(row, seed)
        rows.append(row)
    return rows


SEED_ONLY = {"unreachable", "archive", "catalog", "catalog_note"}


def apply_catalog(row: dict, seed: dict) -> None:
    """Official catalog facts win over the website; a different website value is kept in notes only."""
    notes = [seed["catalog_note"]] if seed.get("catalog_note") else []
    for name, item in (seed.get("catalog") or {}).items():
        if item is None:
            continue
        found = str(row.get(name) or "")
        if found and found.strip().casefold() != item["value"].strip().casefold():
            notes.append(f"Website gives {name} '{found}', catalog '{item['value']}'; catalog value kept.")
        row.update({name: item["value"], f"{name}_src": item["src"], f"{name}_quote": item["quote"]})
    # The catalog search is regional, so its count is only a lower bound (n_locations_catalog_seen), never n_locations.
    seen = seed.get("n_locations_catalog_seen")
    if seen and str(row.get("n_locations") or "").isdigit() and int(row["n_locations"]) < seen:
        notes.append(f"Website gives {row['n_locations']} locations, but the regional {seed['organization']} catalog alone lists {seen}.")
    if notes:
        row["notes"] = "\n".join(filter(None, [*notes, row.get("notes", "")]))


def finalize_photos(seeds: list[dict], outcome: ResearchOutcome) -> tuple[list[Photo], dict[str, str]]:
    """Дати кожному фото локацію й стабільний id `{location_id}-{id}`; мапа тимчасовий id -> фінальний."""
    notes = {note.photo_id: note for note in outcome.extras.photos} if outcome.extras else {}
    photos, mapping = [], {}
    for photo in outcome.photos:
        location = (notes[photo.photo_id].location_id if photo.photo_id in notes else None) or photo.location_id or seeds[0]["location_id"]
        final = dataclasses.replace(photo, photo_id=f"{location}-{photo.photo_id}", location_id=location)
        photos.append(final)
        mapping[photo.photo_id] = final.photo_id
    return photos, mapping


def extras_fields(location_id: str, outcome: ResearchOutcome, mapping: dict[str, str]) -> dict:
    """Контакти локації й id фото-доказів із submit_extras."""
    if outcome.extras is None:
        return {}
    fields = {"employees_photo_ids": ";".join(mapping[pid] for pid in outcome.extras.employees_photo_ids)}
    for item in outcome.extras.locations:
        if item.location_id != location_id:
            continue
        fields["lanes_photo_ids"] = ";".join(mapping[pid] for pid in item.lanes_photo_ids)
        for name in ("phone", "email", "opening_hours"):
            if contact := getattr(item, name):
                fields.update({name: contact.value, f"{name}_src": contact.src, f"{name}_quote": contact.quote})
    return fields


def photo_rows(outcome: ResearchOutcome, photos: list[Photo], mapping: dict[str, str], files: dict[str, str], *,
               run_id: str, collected_at: str) -> list[dict]:
    """Один рядок `photo` на кожне переглянуте фото (зберігаються всі)."""
    notes = {mapping[n.photo_id]: n for n in outcome.extras.photos} if outcome.extras else {}
    return [{"row_type": "photo", "run_id": run_id, "collected_at": collected_at, "model": outcome.model,
             "location_id": photo.location_id, "photo_id": photo.photo_id,
             "photo_source": "website" if photo.source == "web" else photo.source,
             "photo_file": files[photo.photo_id], "photo_src_url": photo.src_url,
             "photo_attribution": photo.attribution, "photo_captured": photo.captured,
             "photo_role": notes[photo.photo_id].role if photo.photo_id in notes else "other",
             "photo_description": notes[photo.photo_id].description if photo.photo_id in notes else "",
             "photo_retrieved_at": photo.retrieved_at} for photo in photos]


def person_rows(seeds: list[dict], outcome: ResearchOutcome, *, run_id: str, collected_at: str) -> list[dict]:
    """Люди, названі в тексті сторінок (лише з цитатою й джерелом)."""
    if not outcome.extras:
        return []
    return [{"row_type": "person", "run_id": run_id, "collected_at": collected_at, "model": outcome.model,
             "company_id": seeds[0]["company_id"], "person_name": person.name, "person_role": person.role,
             "person_src": person.src, "person_quote": person.quote, "person_confidence": person.confidence}
            for person in outcome.extras.people]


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


def orchestrate(seeds: list[dict], *, client=None, research=None, site_client=None, google=None,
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
        site = groups[site_id]
        stamp = site[0].get("archive", "")
        if stamp:
            outcome.notes.insert(0, f"Archived copy of {stamp[:4]}-{stamp[4:6]}-{stamp[6:8]} (web.archive.org); "
                                    "the live website was unreachable, data may be outdated.")
        rows = station_rows(site, outcome, run_id=run_id, collected_at=collected_at)
        photos, mapping = finalize_photos(site, outcome)
        with storage._LOCK:
            previous = [row for row in storage.read_rows(path)
                        if row["row_type"] == "station" and row["company_id"] == site_id]
            if outcome.result is None and any(row["collection_status"] in {"ok", "partial"} for row in previous):
                outcome.notes.append("Попередні корисні рядки збережено: повтор не повернув валідних фактів.")
            else:
                # Files are written only together with their photo rows (CLAUDE.md, section 4.3a).
                storage.remove_company(site_id, path)
                files = storage.save_photo_files(photos, path)
                rows += photo_rows(outcome, photos, mapping, files, run_id=run_id, collected_at=collected_at)
                rows += person_rows(site, outcome, run_id=run_id, collected_at=collected_at)
                storage.append_rows(archived_sources(rows, site[0]["website"], stamp) if stamp else rows, path)
        outcomes[site_id] = outcome
        result.statuses[site_id] = outcome.status

    for site_id, site_seeds in groups.items():
        if not site_seeds[0].get("website"):
            persist(site_id, ResearchOutcome(status="no_website"))
        elif site_seeds[0].get("unreachable"):
            persist(site_id, ResearchOutcome(notes=[f"Website unreachable, not researched: {site_seeds[0]['unreachable']}"]))
    pending = {key: value for key, value in groups.items() if key not in outcomes}
    if not pending:
        result.report = "No pending operator websites."
        return result
    client = client or anthropic.Anthropic(max_retries=0)
    if research is None:
        site_client = site_client or anthropic.Anthropic(max_retries=0)

        def research(website, site_seeds, *, hint=""):
            reader = SiteReader(website, max_pages=max_pages, max_images=max_images,
                                archive=site_seeds[0].get("archive", ""))
            # Hints are task context, not modifications to the subagent's rules.
            context = [dict(seed, notes=(seed.get("notes", "") + "\nRetry hint: " + hint))
                       for seed in site_seeds] if hint else site_seeds
            return research_site(website, context, client=site_client, reader=reader, google=google,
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
