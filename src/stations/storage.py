"""Читання, потокобезпечний запис і відновлення єдиного CSV."""

import csv
from pathlib import Path
from threading import RLock

from stations.schema import COLUMNS, COMPLETED_STATUSES

CSV_PATH = Path(__file__).resolve().parents[2] / "data" / "stations.csv"
_LOCK = RLock()


def read_rows(path: Path = CSV_PATH) -> list[dict[str, str]]:
    """Прочитати CSV; відсутній файл означає відсутність даних."""
    with _LOCK:
        if not path.exists():
            return []
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            if reader.fieldnames != list(COLUMNS):
                raise ValueError("Заголовок CSV не відповідає поточній схемі.")
            return list(reader)


def append_rows(rows: list[dict], path: Path = CSV_PATH) -> None:
    """Додати завершений результат сайту й одразу скинути буфер."""
    if not rows:
        return
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        has_header = path.exists() and path.stat().st_size > 0
        if has_header:
            read_rows(path)
        with path.open("a", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=COLUMNS)
            if not has_header:
                writer.writeheader()
            writer.writerows(rows)
            stream.flush()


def completed_companies(path: Path = CSV_PATH) -> set[str]:
    """Пропускати лише компанії, у яких усі локації завершені."""
    statuses: dict[str, set[str]] = {}
    for row in read_rows(path):
        if row["row_type"] == "station":
            statuses.setdefault(row["company_id"], set()).add(row["collection_status"])
    return {company for company, values in statuses.items() if values <= COMPLETED_STATUSES}


def remove_company(company_id: str, path: Path = CSV_PATH) -> None:
    """Перед повтором прибрати старі локації компанії та пов'язане оточення."""
    with _LOCK:
        rows = read_rows(path)
        location_ids = {
            row["location_id"] for row in rows
            if row["row_type"] == "station" and row["company_id"] == company_id
        }
        remaining = [
            row for row in rows
            if row["company_id"] != company_id and row["target_id"] not in location_ids
        ]
        if len(remaining) == len(rows):
            return
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerows(remaining)
            stream.flush()


def check_collect(resume: bool, path: Path = CSV_PATH) -> None:
    """Заборонити випадковий повтор збору поверх існуючих даних."""
    if path.exists() and not resume:
        raise FileExistsError("CSV уже існує. Виконайте stations clean або collect --resume.")
    if path.exists():
        read_rows(path)


def clean(path: Path = CSV_PATH) -> None:
    """Видалити лише CSV та його порожню батьківську теку."""
    with _LOCK:
        path.unlink(missing_ok=True)
        if path.parent.exists() and not any(path.parent.iterdir()):
            path.parent.rmdir()
