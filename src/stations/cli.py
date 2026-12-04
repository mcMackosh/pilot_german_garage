"""Каркас трьох команд; бізнес-логіка додається в наступних фазах."""

import argparse
import os
from urllib.parse import urlsplit

from dotenv import load_dotenv

from stations import config, discovery, storage
from stations.schema import COMPLETED_STATUSES
from collections import Counter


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
    collect.add_argument("--resume", action="store_true", help="Продовжити збір.")
    collect.add_argument("--nearby-only", action="store_true", help="Лише оточення наявних станцій, без Claude.")
    collect.add_argument("--skip-nearby", action="store_true", help="Не завантажувати оточення.")
    collect.add_argument("--nearby-radius-km", type=float, default=config.NEARBY_RADIUS_KM)
    collect.add_argument("--max-drive-minutes", type=float, default=config.MAX_DRIVE_MINUTES)
    collect.add_argument("--osrm-url", default=config.OSRM_URL)
    collect.add_argument("--overpass-url", default=config.OVERPASS_URL)
    collect.add_argument("--website", help="Явний сайт оператора замість автоматичного discovery.")
    collect.add_argument("--location-id", help="ID станції з каталогу.")
    collect.add_argument("--organization", choices=["GTÜ", "KÜS", "FSP", "TÜV NORD"])
    collect.add_argument("--catalog-url", help="URL запису каталогу.")
    collect.add_argument("--address", help="Адреса з каталогу.")
    collect.add_argument("--lat", type=float)
    collect.add_argument("--lon", type=float)
    collect.add_argument("--yes", action="store_true", help="Підтвердити показані ліміти й платний запуск.")
    commands.add_parser("clean", help="Видалити лише CSV.")
    serve = commands.add_parser("serve", help="Локальний сайт (ще не реалізовано).")
    serve.add_argument("--port", type=int, default=8000, help="Порт (типово 8000).")
    return parser


def main() -> None:
    """Показати довідку або явно повідомити про нереалізовану команду."""
    parser = build_parser()
    args = parser.parse_args()
    if args.command == "clean":
        storage.clean()
        print("CSV видалено або вже відсутній.")
        return
    if args.command == "collect":
        if args.nearby_only:
            collect_nearby(args)
            return
        load_dotenv(storage.CSV_PATH.parent.parent / ".env")
        if not os.environ.get("ANTHROPIC_API_KEY"):
            parser.exit(2, "Потрібен ANTHROPIC_API_KEY у середовищі або .env.\n")
        try:
            storage.check_collect(args.resume, storage.CSV_PATH)
        except (FileExistsError, ValueError) as error:
            parser.exit(2, f"{error}\n")
        collect_one(args, parser)
        return
    parser.exit(2, f"Команда '{args.command}' ще не реалізована.\n")


def reconcile_seeds(seeds: list[dict], rows: list[dict]) -> list[dict]:
    """Reuse known catalog identities and completed, verified operator websites."""
    known = {row["catalog_url"].rstrip("/"): row for row in rows
             if row["row_type"] == "station" and row.get("catalog_url")}
    aliases = {}
    for seed in seeds:
        previous = known.get(seed["catalog_url"].rstrip("/"))
        if previous and previous.get("website") and previous["collection_status"] in COMPLETED_STATUSES:
            host = urlsplit(seed.get("website", "")).hostname
            if host:
                aliases[host.removeprefix("www.")] = previous["website"]
    reconciled = []
    for seed in seeds:
        seed = dict(seed)
        previous = known.get(seed["catalog_url"].rstrip("/"))
        if previous:
            seed["location_id"] = previous["location_id"]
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


def collect_one(args, parser: argparse.ArgumentParser) -> None:
    """Discover automatically, or retain the explicit one-site entry point."""
    from stations.agents import orchestrate

    if not 1 <= args.limit <= 20 or min(args.max_turns, args.max_pages, args.max_tokens) <= 0 or args.max_images < 0:
        parser.error("Require --limit 1–20, positive turn/page/token budgets and nonnegative images.")
    if args.website:
        required = (args.location_id, args.organization, args.catalog_url, args.address)
        domain = urlsplit(args.website).hostname
        if not all(required) or args.lat is None or args.lon is None or args.limit != 1:
            parser.error("Explicit site requires --limit 1 and all catalog seed arguments.")
        if not domain or urlsplit(args.website).scheme not in {"http", "https"} or not (-90 <= args.lat <= 90 and -180 <= args.lon <= 180):
            parser.error("Потрібні коректні URL сайту та координати каталогу.")
        seeds = [{"location_id": args.location_id, "organization": args.organization,
                  "catalog_url": args.catalog_url, "website": args.website,
                  "address": args.address, "address_src": args.catalog_url,
                  "lat": args.lat, "lon": args.lon, "coord_source": "catalog"}]
    else:
        if any(value is not None for value in (args.location_id, args.organization, args.catalog_url, args.address, args.lat, args.lon)):
            parser.error("Catalog seed arguments require --website.")
        # Select the requested pending slice after reconciliation/resume filtering.
        seeds = discovery.discover(limit=20)
    seeds = reconcile_seeds(seeds, storage.read_rows(storage.CSV_PATH))
    completed = storage.completed_companies(storage.CSV_PATH) if args.resume else set()
    seeds = [seed for seed in seeds if seed["company_id"] not in completed][:args.limit]
    sites = sum(bool(group[0].get("website")) for group in discovery.group_sites(seeds).values())
    estimate = (2 * sites * args.max_tokens * config.OUTPUT_USD_PER_MILLION
                + args.max_turns * config.MAX_OUTPUT_TOKENS * config.OUTPUT_USD_PER_MILLION) / 1_000_000
    print(f"{sites} sites; {len(seeds)} pending locations; {config.MODEL}; per attempt: "
          f"{args.max_turns} turns, {args.max_pages} pages, {args.max_images} images, {args.max_tokens} tokens; "
          f"one optional retry/site. Estimated budget ~${estimate:.2f} plus orchestrator input; "
          "not a price cap (input overshoot/proxy rates may differ). SDK retries disabled.")
    if sites and not args.yes:
        parser.exit(2, "Платний виклик НЕ виконано. Після погодження повторіть із --yes.\n")
    outcome = orchestrate(seeds, path=storage.CSV_PATH, resume=args.resume,
                          max_turns=args.max_turns, site_max_turns=args.max_turns,
                          max_pages=args.max_pages, max_images=args.max_images, max_tokens=args.max_tokens)
    print(outcome.report or "Collection stopped before a final report.")
    print(f"Statuses: {outcome.statuses}; estimated ${outcome.estimated_usd:.4f}")
    for note in outcome.notes:
        print(note)
    if not args.skip_nearby:
        collect_nearby(args)
    if outcome.notes or "error" in outcome.statuses.values():
        parser.exit(1, "Collection incomplete; saved completed work.\n")


def collect_nearby(args) -> None:
    """Додати лише відсутнє оточення; наявні рядки ніколи не дублювати."""
    from stations.nearby import enrich_nearby

    rows = storage.read_rows(storage.CSV_PATH)
    enriched = {row["target_id"] for row in rows if row["row_type"] == "nearby"}
    targets = [row for row in rows if row["row_type"] == "station"
               and row["location_id"] not in enriched][:args.limit]
    if not targets:
        print("No targets need nearby enrichment.")
        return
    nearby = enrich_nearby(targets, radius_km=args.nearby_radius_km,
                           max_drive_minutes=args.max_drive_minutes,
                           osrm_url=args.osrm_url, overpass_url=args.overpass_url)
    storage.append_rows(nearby, storage.CSV_PATH)
    print(f"Saved {len(nearby)} nearby rows.")
