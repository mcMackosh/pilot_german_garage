"""Каркас трьох команд; бізнес-логіка додається в наступних фазах."""

import argparse
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

from stations import config, discovery, storage
from stations.schema import COMPLETED_STATUSES
from collections import Counter


def load_env() -> None:
    """Завантажити .env; STATIONS_MODEL задає назву моделі для шлюзу (напр. bwt-opus-1m)."""
    load_dotenv(storage.CSV_PATH.parent.parent / ".env")
    config.MODEL = os.environ.get("STATIONS_MODEL") or config.MODEL


def has_claude_credentials() -> bool:
    """SDK приймає ключ API або токен шлюзу (ANTHROPIC_AUTH_TOKEN + ANTHROPIC_BASE_URL)."""
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


def build_parser() -> argparse.ArgumentParser:
    """Побудувати CLI без мережевих викликів і змін даних."""
    parser = argparse.ArgumentParser(
        prog="stations", description="Збір станцій техогляду біля Regensburg."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("collect", help="Знайти станції та дослідити сайти операторів.")
    collect.add_argument("--limit", type=int, default=20, metavar="N", help="Ліміт локацій (типово 20).")
    collect.add_argument("--max-turns", type=int, default=config.MAX_TURNS)
    collect.add_argument("--max-pages", type=int, default=config.MAX_PAGES)
    collect.add_argument("--max-images", type=int, default=config.MAX_IMAGES)
    collect.add_argument("--max-tokens", type=int, default=config.MAX_SITE_TOKENS)
    collect.add_argument("--no-google", action="store_true", help="Не використовувати Google-фото.")
    collect.add_argument("--max-google-images", type=int, default=config.GOOGLE_MAX_IMAGE_REQUESTS,
                         help="Стеля зображень Google на весь запуск.")
    collect.add_argument("--resume", action="store_true", help="Продовжити збір.")
    collect.add_argument("--redo", metavar="COMPANY_IDS",
                         help="З --resume: зібрати заново лише ці компанії (company_id через кому), замінивши їхні рядки.")
    collect.add_argument("--nearby-only", action="store_true", help="Лише оточення наявних станцій, без Claude.")
    collect.add_argument("--skip-nearby", action="store_true", help="Не завантажувати оточення.")
    collect.add_argument("--refresh-nearby", action="store_true",
                         help="З --nearby-only: перерахувати оточення всіх станцій заново (замінює старі рядки).")
    collect.add_argument("--nearby-radius-km", type=float, default=config.NEARBY_RADIUS_KM)
    collect.add_argument("--max-drive-minutes", type=float, default=config.MAX_DRIVE_MINUTES)
    collect.add_argument("--routing-url", default=config.ROUTING_URL, help="Valhalla server for drive times.")
    collect.add_argument("--overpass-url", default=config.OVERPASS_URL)
    collect.add_argument("--website", help="Явний сайт оператора замість автоматичного discovery.")
    collect.add_argument("--location-id", help="ID станції з каталогу.")
    collect.add_argument("--organization", choices=["GTÜ", "KÜS", "FSP", "TÜV NORD"])
    collect.add_argument("--catalog-url", help="URL запису каталогу.")
    collect.add_argument("--address", help="Адреса з каталогу.")
    collect.add_argument("--lat", type=float)
    collect.add_argument("--lon", type=float)
    collect.add_argument("--yes", action="store_true", help="Підтвердити показані ліміти й платний запуск.")
    collect.add_argument("--discovery", choices=["catalog", "ai", "all"], default="catalog",
                         help="catalog: офіційні каталоги KÜS і GTÜ (типово, безкоштовно); ai: ШІ-розвідник.")
    run = commands.add_parser("run", help="Увесь конвеєр однією командою: каталоги, розвідник, сайти, реєстри, оточення.")
    run.add_argument("--limit", type=int, default=20, help="Скільки станцій зібрати, найближчі першими (1-30).")
    run.add_argument("--radius-km", type=float, default=50, help="Радіус пошуку станцій від Regensburg, км.")
    run.add_argument("--yes", action="store_true", help="Виконати платні кроки після перегляду плану.")
    scout = commands.add_parser("scout", help="AI-пошук станцій (web search) і перегляд знайденого; CSV не змінює.")
    scout.add_argument("--yes", action="store_true", help="Підтвердити платний запуск.")
    for command in (collect, scout):
        command.add_argument("--radius-km", type=float, default=50, help="Радіус пошуку станцій від Regensburg.")
        command.add_argument("--max-searches", type=int, default=20, help="Стеля web-пошуків розвідника.")
    registry = commands.add_parser("registry", help="Реєстрові факти компаній (web search) у наявний CSV.")
    registry.add_argument("--limit", type=int, default=20, help="Максимум компаній.")
    registry.add_argument("--max-searches", type=int, default=3, help="Стеля web-пошуків на компанію.")
    registry.add_argument("--yes", action="store_true", help="Підтвердити платний запуск.")
    registry.add_argument("--openregister", action="store_true",
                          help="Лише OpenRegister (кредити, без Claude): юрформа, HRB і працівники зі звіту.")
    commands.add_parser("clean", help="Видалити CSV і теку photos.")
    serve = commands.add_parser("serve", help="Локальний сайт з даних CSV.")
    serve.add_argument("--port", type=int, default=8000, help="Порт (типово 8000).")
    serve.add_argument("--data", type=Path, default=None, help="Тека з stations.csv і photos/ (типово data/).")
    return parser


def main() -> None:
    """Показати довідку або явно повідомити про нереалізовану команду."""
    sys.stdout.reconfigure(encoding="utf-8")
    parser = build_parser()
    args = parser.parse_args()
    if args.command == "clean":
        storage.clean()
        print("CSV видалено або вже відсутній.")
        return
    if args.command == "scout":
        scout_preview(args, parser)
        return
    if args.command == "registry":
        load_env()
        if args.openregister:
            collect_openregister()
            return
        if not has_claude_credentials():
            parser.exit(2, "Потрібен ANTHROPIC_API_KEY або ANTHROPIC_AUTH_TOKEN у середовищі чи .env.\n")
        collect_registry(args, parser)
        return
    if args.command == "run":
        run_pipeline(args, parser)
        return
    if args.command == "collect":
        if args.nearby_only:
            collect_nearby(args)
            return
        load_env()
        if not has_claude_credentials():
            parser.exit(2, "Потрібен ANTHROPIC_API_KEY або ANTHROPIC_AUTH_TOKEN (шлюз, разом з ANTHROPIC_BASE_URL) у середовищі чи .env.\n")
        if args.redo and not args.resume:
            parser.error("--redo потребує --resume.")
        try:
            storage.check_collect(args.resume, storage.CSV_PATH)
        except (FileExistsError, ValueError) as error:
            parser.exit(2, f"{error}\n")
        collect_one(args, parser)
        return
    from stations.serve import serve

    serve(args.port, **({"data_dir": args.data.resolve()} if args.data else {}))


def reconcile_seeds(seeds: list[dict], rows: list[dict]) -> list[dict]:
    """Reuse known catalog identities and completed, verified operator websites."""
    known = {row["catalog_url"].rstrip("/"): row for row in rows
             if row["row_type"] == "station" and row.get("catalog_url")}
    known.update({row["location_id"]: row for row in rows if row["row_type"] == "station"})
    aliases = {}
    for seed in seeds:
        previous = known.get(seed["catalog_url"].rstrip("/")) or known.get(seed["location_id"])
        if previous and previous.get("website") and previous["collection_status"] in COMPLETED_STATUSES:
            host = urlsplit(seed.get("website", "")).hostname
            if host:
                aliases[host.removeprefix("www.")] = previous["website"]
    reconciled = []
    for seed in seeds:
        seed = dict(seed)
        previous = known.get(seed["catalog_url"].rstrip("/")) or known.get(seed["location_id"])
        if previous:
            seed["location_id"] = previous["location_id"]
            seed["company_name"] = seed.get("company_name") or previous.get("company_name", "")
            if previous.get("website") and previous["collection_status"] in COMPLETED_STATUSES:
                seed["website"] = previous["website"]
        domain = urlsplit(seed.get("website", "")).hostname
        if domain and domain.removeprefix("www.") in aliases:
            seed["website"] = aliases[domain.removeprefix("www.")]
            domain = urlsplit(seed["website"]).hostname
        seed["company_id"] = (f"dom-{domain.lower().removeprefix('www.')}" if domain
                              else f"no-website-{seed['location_id']}")
        # Existing company IDs remain stable even if an older run retained www.
        if previous and previous.get("website") == seed.get("website"):
            seed["company_id"] = previous["company_id"]
        reconciled.append(seed)
    counts = Counter(seed["company_id"] for seed in reconciled)
    for seed in reconciled:
        seed["n_locations_catalog_seen"] = max(int(seed.get("n_locations_catalog_seen") or 0), counts[seed["company_id"]])
    return reconciled


def all_seeds(args, parser: argparse.ArgumentParser) -> list[dict]:
    """Official catalogs first, then the scout for what they miss (FSP, stations outside the catalogs); paid part only with --yes."""
    seeds = catalog_seeds(args)
    if not args.yes:
        print("Scout (web search, finds FSP and stations outside the catalogs) runs only with --yes.")
        return seeds
    return seeds + ai_seeds(args, parser, known=seeds)


def ai_seeds(args, parser: argparse.ArgumentParser, known: list[dict] = ()) -> list[dict]:
    """ШІ-discovery: потрібен --yes (пошук платний) і ключ Google для координат."""
    from stations import scout
    from stations.google import CACHE_DIR as GOOGLE_CACHE, GoogleClient

    key = os.environ.get("GOOGLE_MAPS_API_KEY")
    if not key or args.no_google:
        parser.exit(2, "AI-discovery потребує GOOGLE_MAPS_API_KEY (координати станцій із Google Places) і без --no-google.\n")
    per_site = (2 * args.max_tokens * config.OUTPUT_USD_PER_MILLION) / 1_000_000
    print(f"Scout: <= {args.max_searches} web searches, <= 120000 tokens (~${scout.max_cost(args.max_searches):.2f} ceiling), "
          f"+ 1 Google Text Search per candidate; then up to {args.limit} sites, worst case ~${args.limit * per_site:.2f} "
          "(not a price cap; real cost is usually far lower).")
    if not args.yes:
        parser.exit(2, "Платний виклик НЕ виконано. Після погодження повторіть із --yes.\n")
    seeds, outcome, rejected = scout.find_seeds(GoogleClient(key, max_image_requests=args.max_google_images, cache_dir=GOOGLE_CACHE),
                                                radius_km=args.radius_km, max_searches=args.max_searches,
                                                known=[*known, *(row for row in storage.read_rows(storage.CSV_PATH) if row["row_type"] == "station")])
    print(f"Scout found {len(outcome.candidates)} candidates, accepted {len(seeds)}; "
          f"searches {outcome.searches}; estimated ${outcome.estimated_usd:.4f}")
    for note in outcome.notes + rejected:
        print("  ", note)
    return seeds


def catalog_seeds(args) -> list[dict]:
    """Stations confirmed by an official network catalog (free; no Claude, no Google)."""
    from stations import catalogs

    seeds, notes = catalogs.catalog_seeds(discovery.CENTER, args.radius_km, args.limit,
                                          plz=config.CENTER_PLZ, overpass_url=args.overpass_url)
    for note in notes:
        print("  ", note)
    print(f"Catalog discovery: {len(seeds)} stations within {args.radius_km:g} km")
    return seeds


def collect_one(args, parser: argparse.ArgumentParser) -> None:
    """Discover automatically, or retain the explicit one-site entry point."""
    from stations.agents import orchestrate

    if not 1 <= args.limit <= 30 or min(args.max_turns, args.max_pages, args.max_tokens) <= 0 or args.max_images < 0:
        parser.error("Require --limit 1–30, positive turn/page/token budgets and nonnegative images.")
    if args.website:
        required = (args.location_id, args.organization, args.catalog_url, args.address)
        domain = urlsplit(args.website).hostname
        if not all(required) or args.lat is None or args.lon is None or args.limit != 1:
            parser.error("Explicit site requires --limit 1 and all catalog seed arguments.")
        if not domain or urlsplit(args.website).scheme not in {"http", "https"} or not (-90 <= args.lat <= 90 and -180 <= args.lon <= 180):
            parser.error("Потрібні коректні URL сайту та координати каталогу.")
        seeds = [{"location_id": args.location_id, "organization": args.organization,
                  "catalog_url": args.catalog_url, "website": args.website,
                  "address": args.address, "address_src": args.catalog_url, "company_name": "",
                  "lat": args.lat, "lon": args.lon, "coord_source": "catalog"}]
    else:
        if any(value is not None for value in (args.location_id, args.organization, args.catalog_url, args.address, args.lat, args.lon)):
            parser.error("Catalog seed arguments require --website.")
        seeds = (catalog_seeds(args) if args.discovery == "catalog" else ai_seeds(args, parser)
                 if args.discovery == "ai" else all_seeds(args, parser))
    seeds = reconcile_seeds(seeds, storage.read_rows(storage.CSV_PATH))
    if args.resume:
        seeds = error_seeds(storage.read_rows(storage.CSV_PATH), seeds) + seeds
    if args.redo:
        seeds = redo_seeds(seeds, set(args.redo.split(",")), parser)
    completed = storage.completed_companies(storage.CSV_PATH) if args.resume and not args.redo else set()
    seeds = pick_reachable([seed for seed in seeds if seed["company_id"] not in completed], args.limit)
    sites = sum(bool(group[0].get("website")) for group in discovery.group_sites(seeds).values())
    estimate = (2 * sites * args.max_tokens * config.OUTPUT_USD_PER_MILLION
                + args.max_turns * config.MAX_OUTPUT_TOKENS * config.OUTPUT_USD_PER_MILLION) / 1_000_000
    print(f"{sites} sites; {len(seeds)} pending locations; {config.MODEL}; per attempt: "
          f"{args.max_turns} turns, {args.max_pages} pages, {args.max_images} images, {args.max_tokens} tokens; "
          f"one optional retry/site. Estimated budget ~${estimate:.2f} plus orchestrator input; "
          "not a price cap (input overshoot/proxy rates may differ). SDK retries disabled.")
    google = make_google(args)
    if google:
        n = len(seeds)
        print(f"Google (only when the agent asks, per location): <= {n} Text Search + <= {n * config.GOOGLE_PLACES_MAX} Places photos + "
              f"<= {n * config.GOOGLE_STREETVIEW_MAX} Street View images (+ metadata); run ceiling {args.max_google_images} images; "
              "cached answers in cache/google/ are free.")
    if not args.yes:  # without --yes nothing is written, free steps included
        parser.exit(2, "Платний виклик НЕ виконано. Після погодження повторіть із --yes.\n")
    outcome = orchestrate(seeds, path=storage.CSV_PATH, resume=args.resume, refresh=bool(args.redo), google=google,
                          max_turns=args.max_turns, site_max_turns=args.max_turns,
                          max_pages=args.max_pages, max_images=args.max_images, max_tokens=args.max_tokens)
    print(outcome.report or "Collection stopped before a final report.")
    print(f"Statuses: {outcome.statuses}; estimated ${outcome.estimated_usd:.4f}")
    for note in outcome.notes:
        print(note)
    collect_openregister()
    if not args.skip_nearby:
        collect_nearby(args)
    if outcome.notes or "error" in outcome.statuses.values():
        parser.exit(1, "Collection incomplete; saved completed work.\n")


def redo_seeds(seeds: list[dict], companies: set[str], parser) -> list[dict]:
    """Only the seeds of the named companies; every name must be found by discovery."""
    picked = [seed for seed in seeds if seed["company_id"] in companies]
    missing = companies - {seed["company_id"] for seed in picked}
    if missing:
        parser.error(f"--redo: not found by discovery: {', '.join(sorted(missing))}")
    return picked


SEED_KEYS = ("location_id", "company_id", "organization", "catalog_url", "website", "company_name", "company_name_src",
             "address", "address_src", "lat", "lon", "coord_source", "distance_to_center_km", "n_locations_catalog_seen")


def error_seeds(rows: list[dict], seeds: list[dict]) -> list[dict]:
    """--resume re-collects stations saved with status error, even if discovery did not return them again."""
    known = {seed["location_id"] for seed in seeds}
    # CSV values are text; numbers go back to numbers, as discovery gives them.
    return [{**{key: row[key] for key in SEED_KEYS}, "lat": float(row["lat"]), "lon": float(row["lon"]),
             "n_locations_catalog_seen": int(row["n_locations_catalog_seen"] or 0)} for row in rows
            if row["row_type"] == "station" and row["collection_status"] == "error" and row["location_id"] not in known]


def pick_reachable(seeds: list[dict], limit: int, check=None, snapshot=None) -> list[dict]:
    """Nearest seeds whose website loads (free check) or has a recent archived copy, up to limit.

    A dead site with a snapshot gets ``archive`` (Wayback timestamp); one without is kept as an error.
    """
    from stations.agents import site_unreachable
    from stations.web import latest_snapshot

    check, snapshot = check or site_unreachable, snapshot or latest_snapshot
    picked, failed, reasons, archives = [], [], {}, {}
    for seed in seeds:
        website = seed.get("website")
        if website and website not in reasons:
            reasons[website] = check(website)
            archives[website] = snapshot(website) if reasons[website] else ""
            if archives[website]:
                print(f"Unreachable, using archived copy {archives[website][:8]}: {website} ({reasons[website]})")
            elif reasons[website]:
                print(f"Unreachable, recorded as error without AI: {website} ({reasons[website]})")
        if website and reasons[website] and not archives[website]:
            failed.append(dict(seed, unreachable=reasons[website]))
        elif len(picked) < limit:
            picked.append(dict(seed, archive=archives[website]) if website and archives[website] else seed)
    return picked + failed


def registry_companies(rows: list[dict]) -> dict[str, dict]:
    """Companies with a registered legal form in their name and no named person yet (managers come from the register)."""
    from stations.registry import needs_registry

    named = {row["company_id"] for row in rows if row["row_type"] == "person"}
    return {row["company_id"]: row for row in rows if row["row_type"] == "station"
            and needs_registry(row["company_name"]) and row["company_id"] not in named}


def collect_openregister() -> None:
    """Register facts from OpenRegister for companies with a legal form; skipped without OPENREGISTER_API_KEY."""
    from stations import openregister
    from stations.registry import needs_registry

    key = os.environ.get("OPENREGISTER_API_KEY")
    if not key:
        print("OPENREGISTER_API_KEY не задано: реєстрові факти не зібрано.")
        return
    client = openregister.OpenRegister(key)
    with storage._LOCK:
        rows = openregister.apply(storage.read_rows(storage.CSV_PATH), client, needs_registry)
        storage.write_rows(rows, storage.CSV_PATH)
    print(f"OpenRegister: {client.paid_calls} paid requests (search 1 credit, financials 10); cached answers are free.")


def collect_registry(args, parser: argparse.ArgumentParser) -> None:
    """Search register facts per company; each result is written at once, under the storage lock."""
    from datetime import UTC, datetime
    from uuid import uuid4

    from stations import registry

    companies = list(registry_companies(storage.read_rows(storage.CSV_PATH)).items())[:args.limit]
    ceiling = len(companies) * (args.max_searches * registry.SEARCH_USD
                                + 4 * config.MAX_OUTPUT_TOKENS * config.OUTPUT_USD_PER_MILLION / 1_000_000)
    print(f"{len(companies)} companies; <= {args.max_searches} web searches each; ceiling ~${ceiling:.2f} "
          "(usually far lower).")
    if companies and not args.yes:
        parser.exit(2, "Платний виклик НЕ виконано. Після погодження повторіть із --yes.\n")
    run_id, collected_at, total = str(uuid4()), datetime.now(UTC).isoformat(), 0.0
    for company_id, row in companies:
        outcome = registry.research_company(row["company_name"], row["website"], max_searches=args.max_searches)
        total += outcome.estimated_usd
        with storage._LOCK:
            rows = registry.apply(storage.read_rows(storage.CSV_PATH), company_id, outcome,
                                  run_id=run_id, collected_at=collected_at)
            storage.write_rows(rows, storage.CSV_PATH)
        found = [name for name in registry.FACTS if outcome.result and getattr(outcome.result, name)]
        managers = len(outcome.result.managers) if outcome.result else 0
        print(f"{row['company_name']}: {', '.join(found) or 'no facts'}; managers {managers}; "
              f"~${outcome.estimated_usd:.4f}" + "".join(f"\n   {note}" for note in outcome.notes))
    print(f"Registry done; estimated ${total:.4f}")


def scout_preview(args, parser: argparse.ArgumentParser) -> None:
    """Запустити розвідника й надрукувати кандидатів та результат перевірки; нічого не записувати."""
    from stations import scout
    from stations.google import CACHE_DIR as GOOGLE_CACHE, GoogleClient

    load_env()
    if not has_claude_credentials() or not os.environ.get("GOOGLE_MAPS_API_KEY"):
        parser.exit(2, "Потрібні ANTHROPIC_API_KEY (або ANTHROPIC_AUTH_TOKEN) і GOOGLE_MAPS_API_KEY (координати станцій беруться з Google Places).\n")
    ceiling = scout.max_cost(args.max_searches)
    print(f"Scout: <= {args.max_searches} web searches ($0.01 each), <= 12 turns, <= 120000 tokens; "
          f"{config.MODEL}; budget ceiling ~${ceiling:.2f}; then 1 Google Text Search per candidate.")
    if not args.yes:
        parser.exit(2, "Платний виклик НЕ виконано. Після погодження повторіть із --yes.\n")
    outcome = scout.scout(radius_km=args.radius_km, max_searches=args.max_searches)
    print(f"Candidates: {len(outcome.candidates)}; searches {outcome.searches}; estimated ${outcome.estimated_usd:.4f}")
    for note in outcome.notes:
        print("NOTE:", note)
    seeds, rejected = scout.to_seeds(outcome.candidates, GoogleClient(os.environ["GOOGLE_MAPS_API_KEY"], cache_dir=GOOGLE_CACHE), [], radius_km=args.radius_km)
    for seed in seeds:
        print(f"ADDED {seed['organization']} | {seed['company_name']} | {seed['distance_to_center_km']:.1f} km | {seed['address']} | {seed['website'] or 'NO WEBSITE'}")
    for note in rejected:
        print("SKIPPED", note)


def make_google(args):
    """Клієнт Google, якщо є ключ і не вимкнено; інакше явне повідомлення."""
    from stations.google import CACHE_DIR as GOOGLE_CACHE, GoogleClient

    if args.no_google:
        print("Google-фото вимкнено (--no-google).")
        return None
    key = os.environ.get("GOOGLE_MAPS_API_KEY")
    if not key:
        print("GOOGLE_MAPS_API_KEY не задано: збір без Google-фото.")
        return None
    return GoogleClient(key, max_image_requests=args.max_google_images, cache_dir=GOOGLE_CACHE,
                        places_batch=config.GOOGLE_PLACES_BATCH, places_max=config.GOOGLE_PLACES_MAX,
                        streetview_max=config.GOOGLE_STREETVIEW_MAX)


def collect_nearby(args) -> None:
    """Додати лише відсутнє оточення; наявні рядки ніколи не дублювати."""
    from stations.nearby import enrich_nearby

    rows = storage.read_rows(storage.CSV_PATH)
    if getattr(args, "refresh_nearby", False):
        rows = [row for row in rows if row["row_type"] != "nearby"]
        storage.write_rows(rows, storage.CSV_PATH)
    # Rows rebuilt by collect_network do not mean the per-target OSM surroundings were collected.
    enriched = {row["target_id"] for row in rows if row["row_type"] == "nearby"
                and row["nb_category"] not in {"network_station", "tuev_sued_osm"}}
    targets = [row for row in rows if row["row_type"] == "station"
               and row["location_id"] not in enriched][:args.limit]
    if targets:
        nearby = enrich_nearby(targets, radius_km=args.nearby_radius_km,
                               max_drive_minutes=args.max_drive_minutes,
                               routing_url=args.routing_url, overpass_url=args.overpass_url)
        storage.append_rows(nearby, storage.CSV_PATH)
        print(f"Saved {len(nearby)} nearby rows.")
    else:
        print("No targets need nearby enrichment.")
    collect_network(args)


def collect_network(args) -> None:
    """Rebuild drive times to our other stations and to TÜV SÜD stations (OSM), so new stations are included."""
    from stations.nearby import drive_rows, network_rows, tuev_sued_sites

    rows = storage.read_rows(storage.CSV_PATH)
    rebuilt = {"network_station", "tuev_sued_osm"}
    kept = [row for row in rows if not (row["row_type"] == "nearby" and row["nb_category"] in rebuilt)]
    stations = [row for row in rows if row["row_type"] == "station"]
    network = network_rows(stations, max_drive_minutes=args.max_drive_minutes, routing_url=args.routing_url)
    try:
        sites = tuev_sued_sites(*discovery.CENTER, args.radius_km + config.TUEV_SUED_MARGIN_KM, overpass_url=args.overpass_url)
    except (OSError, ValueError, TypeError) as exc:  # network or Overpass failure: keep the old TÜV SÜD rows instead of losing them
        print(f"TÜV SÜD stations (OSM) unavailable, old rows kept: {exc}")
        kept += [row for row in rows if row["row_type"] == "nearby" and row["nb_category"] == "tuev_sued_osm"]
        sites = []
    tuev = drive_rows(stations, sites, "tuev_sued_osm", max_drive_minutes=args.max_drive_minutes, routing_url=args.routing_url)
    storage.write_rows(kept + network + tuev, storage.CSV_PATH)
    print(f"Saved {len(network)} drive times between our stations, {len(tuev)} to {len(sites)} TÜV SÜD stations (OSM).")


PIPELINE = """Pipeline (stations run):
  1. Official catalogs KÜS, GTÜ, TÜV NORD (free); stations without a website are kept with catalog data only.
  2. Scout: web search for FSP and stations outside the catalogs, confirmed by Google Places (paid, ~$1.40 ceiling).
  3. Agents research each new operator website: full crawl, site photos, Google photos, quotes (paid, ~$0.3 per site).
  4. OpenRegister: legal form, HRB and employees from annual reports (free credits, cached).
  5. Registry web search: managers for companies with a legal form and no named person (paid, ~$0.2 per company).
  6. Surroundings (OSM), drive times (Valhalla), TÜV SÜD stations from OSM (free).
  Not included: FSP catalog (no verified source), TÜV SÜD stations from Google, contacts from Google Places,
  PDF and JavaScript pages. Already collected companies are kept (resume); errors are collected again."""


def run_pipeline(args, parser: argparse.ArgumentParser) -> None:
    """Every available step for up to --limit stations; without --yes only the plan and free discovery run."""
    print(PIPELINE)
    argv = ["collect", "--limit", str(args.limit), "--discovery", "all", "--radius-km", f"{args.radius_km:g}"]
    argv += ["--resume"] if storage.CSV_PATH.exists() else []
    argv += ["--yes"] if args.yes else []
    collect_args = parser.parse_args(argv)
    load_env()
    if not has_claude_credentials():
        parser.exit(2, "Потрібен ANTHROPIC_API_KEY або ANTHROPIC_AUTH_TOKEN у середовищі чи .env.\n")
    collect_one(collect_args, parser)
    if args.yes:
        collect_registry(parser.parse_args(["registry", "--yes"]), parser)
    else:
        print("Registry web search skipped: runs only with --yes.")
