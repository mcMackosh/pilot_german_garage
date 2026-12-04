"""Каркас трьох команд; бізнес-логіка додається в наступних фазах."""

import argparse
import os
from datetime import UTC, datetime
from urllib.parse import urlsplit
from uuid import uuid4

from dotenv import load_dotenv

from stations import storage


def build_parser() -> argparse.ArgumentParser:
    """Побудувати CLI без мережевих викликів і змін даних."""
    parser = argparse.ArgumentParser(
        prog="stations", description="Збір станцій техогляду біля Regensburg."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("collect", help="Зібрати один сайт оператора.")
    collect.add_argument("--limit", type=int, metavar="N", help="Ліміт збору.")
    collect.add_argument("--resume", action="store_true", help="Продовжити збір.")
    collect.add_argument("--website", help="Один сайт оператора до готовності discovery.")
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


def collect_one(args, parser: argparse.ArgumentParser) -> None:
    """Запуск одного явного seed до реалізації discovery у Фазі 4."""
    from stations import config
    from stations.agents import research_site, station_rows

    required = (args.website, args.location_id, args.organization, args.catalog_url, args.address)
    if not all(required) or args.lat is None or args.lon is None or args.limit != 1:
        parser.error("До Фази 4 потрібні --limit 1, --website, --location-id, --organization, --catalog-url, --address, --lat, --lon.")
    domain = urlsplit(args.website).hostname
    if not domain or not (-90 <= args.lat <= 90 and -180 <= args.lon <= 180):
        parser.error("Потрібні коректні URL сайту та координати каталогу.")
    company_id = f"dom-{domain.lower()}"
    if args.resume and company_id in storage.completed_companies(storage.CSV_PATH):
        print("Сайт уже зібрано; пропущено.")
        return
    estimate = (config.MAX_SITE_TOKENS * config.INPUT_USD_PER_MILLION
                + config.MAX_TURNS * config.MAX_OUTPUT_TOKENS * config.OUTPUT_USD_PER_MILLION) / 1_000_000
    print(f"1 сайт; {config.MODEL}; до {config.MAX_TURNS} ходів, {config.MAX_PAGES} сторінок, {config.MAX_SITE_TOKENS} сумарних токенів. Орієнтовний запас вартості ${estimate:.2f}; retry/проксі можуть коштувати більше.")
    if not args.yes:
        parser.exit(2, "Платний виклик НЕ виконано. Після погодження повторіть із --yes.\n")
    seed = {"location_id": args.location_id, "company_id": company_id,
            "organization": args.organization, "catalog_url": args.catalog_url,
            "website": args.website, "address": args.address, "address_src": args.catalog_url,
            "lat": args.lat, "lon": args.lon, "coord_source": "catalog",
            "n_locations_catalog_seen": 1}
    outcome = research_site(args.website, [seed])
    if args.resume:
        storage.remove_company(company_id, storage.CSV_PATH)
    storage.append_rows(station_rows([seed], outcome, run_id=str(uuid4()),
                        collected_at=datetime.now(UTC).isoformat()), storage.CSV_PATH)
    print(f"Статус: {outcome.status}; орієнтовно ${outcome.estimated_usd:.4f}")
    if outcome.status == "error":
        parser.exit(1, "\n".join(outcome.notes) + "\n")
