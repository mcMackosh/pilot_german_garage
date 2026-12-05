"""Читання, потокобезпечний запис і відновлення єдиного CSV."""

import csv
import re
import shutil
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
            # An older header (columns added since) is upgraded: new columns read as empty.
            if not set(reader.fieldnames or ()) <= set(COLUMNS):
                raise ValueError("Заголовок CSV не відповідає поточній схемі.")
            return [{column: row.get(column) or "" for column in COLUMNS} for row in reader]


def _header_current(path: Path) -> bool:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return next(csv.reader(stream), []) == list(COLUMNS)


def write_rows(rows: list[dict], path: Path = CSV_PATH) -> None:
    """Rewrite the whole CSV with the current header."""
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
            stream.flush()


def append_rows(rows: list[dict], path: Path = CSV_PATH) -> None:
    """Додати завершений результат сайту й одразу скинути буфер."""
    if not rows:
        return
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        has_header = path.exists() and path.stat().st_size > 0
        if has_header and not _header_current(path):
            write_rows(read_rows(path) + rows, path)
            return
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
            and not (row["row_type"] == "photo" and row["location_id"] in location_ids)
        ]
        if len(remaining) == len(rows):
            return
        write_rows(remaining, path)
        for row in rows:
            if row["row_type"] == "photo" and row["location_id"] in location_ids and row["photo_file"]:
                (path.parent / row["photo_file"]).unlink(missing_ok=True)


def check_collect(resume: bool, path: Path = CSV_PATH) -> None:
    """Заборонити випадковий повтор збору поверх існуючих даних."""
    if path.exists() and not resume:
        raise FileExistsError("CSV уже існує. Виконайте stations clean або collect --resume.")
    if path.exists():
        read_rows(path)


def photos_dir(path: Path = CSV_PATH) -> Path:
    return path.parent / "photos"


def save_photo_files(photos: list, path: Path = CSV_PATH) -> dict[str, str]:
    """Записати JPEG у photos/{location_id}/{photo_id}.jpg; повернути відносні шляхи за photo_id."""
    saved = {}
    for photo in photos:
        safe = lambda text: re.sub(r"[^\w.-]", "_", text)
        relative = f"photos/{safe(photo.location_id)}/{safe(photo.photo_id)}.jpg"
        target = path.parent / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(photo.jpeg)
        saved[photo.photo_id] = relative
    return saved


def clean(path: Path = CSV_PATH) -> None:
    """Видалити лише CSV, теку photos та порожню батьківську теку."""
    with _LOCK:
        path.unlink(missing_ok=True)
        shutil.rmtree(photos_dir(path), ignore_errors=True)
        if path.parent.exists() and not any(path.parent.iterdir()):
            path.parent.rmdir()
