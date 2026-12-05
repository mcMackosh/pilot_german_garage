"""TEST_: синтетичні рядки; усі файли лише у тимчасовій теці pytest."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from stations.schema import COLUMNS
from stations.storage import (
    append_rows, check_collect, clean, completed_companies, read_rows, remove_company,
)


def station(number=1, status="ok"):
    return {
        "row_type": "station", "company_id": "TEST_company",
        "location_id": f"TEST_{number}", "collection_status": status,
        "company_name": 'TEST_Prüfstelle, "Süd"\nBüro', "employees": None,
    }


def test_roundtrip_bom_header_and_empty(tmp_path):
    path = tmp_path / "TEST_stations.csv"
    append_rows([station()], path)
    append_rows([station(2)], path)
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    assert raw.count(b"\xef\xbb\xbf") == 1
    assert raw.count(",".join(COLUMNS).encode()) == 1
    rows = read_rows(path)
    assert len(rows) == 2
    assert rows[0]["company_name"] == station()["company_name"]
    assert rows[0]["employees"] == ""


def test_parallel_appends(tmp_path):
    path = tmp_path / "TEST_stations.csv"
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda i: append_rows([station(i)], path), range(20)))
    assert len(read_rows(path)) == 20
    assert len({row["location_id"] for row in read_rows(path)}) == 20


def test_resume_replaces_failed_company_and_linked_nearby(tmp_path):
    path = tmp_path / "TEST_stations.csv"
    append_rows([
        station(1), station(2, "error"),
        {"row_type": "nearby", "target_id": "TEST_2", "nb_name": "TEST_shop"},
        {**station(3), "company_id": "TEST_other"},
    ], path)
    assert completed_companies(path) == {"TEST_other"}
    with pytest.raises(FileExistsError, match="clean"):
        check_collect(False, path)
    check_collect(True, path)
    remove_company("TEST_company", path)
    assert [row["location_id"] for row in read_rows(path)] == ["TEST_3"]
    append_rows([station()], path)
    assert completed_companies(path) == {"TEST_company", "TEST_other"}


@pytest.mark.parametrize("status", ["ok", "partial", "no_website"])
def test_completed_statuses(tmp_path, status):
    path = tmp_path / "TEST_stations.csv"
    append_rows([station(status=status)], path)
    assert completed_companies(path) == {"TEST_company"}


def test_clean_only_csv_and_empty_parent(tmp_path):
    path = tmp_path / "TEST_data" / "stations.csv"
    clean(path)
    append_rows([station()], path)
    other = path.parent / "TEST_keep.txt"
    other.write_text("TEST", encoding="utf-8")
    clean(path)
    assert other.read_text(encoding="utf-8") == "TEST"
    assert not path.exists()
    other.unlink()
    clean(path)
    assert not path.parent.exists()


def test_invalid_header_refused(tmp_path):
    path = tmp_path / "TEST_invalid.csv"
    path.write_text("TEST_wrong\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Заголовок"):
        read_rows(path)


def test_older_header_is_upgraded_on_next_write(tmp_path):
    import csv
    from stations import storage
    from stations.schema import COLUMNS
    path = tmp_path / "TEST_data" / "stations.csv"
    path.parent.mkdir()
    old = [c for c in COLUMNS if c != "person_confidence"]
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=old)
        writer.writeheader()
        writer.writerow({"row_type": "station", "location_id": "TEST_old"})
    assert storage.read_rows(path)[0]["person_confidence"] == ""
    storage.append_rows([{"row_type": "person", "person_confidence": "high"}], path)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        assert next(csv.reader(stream)) == list(COLUMNS)
    assert [r["location_id"] for r in storage.read_rows(path)] == ["TEST_old", ""]


def test_remove_company_deletes_its_photo_files(tmp_path):
    path = tmp_path / "TEST_stations.csv"
    photo_file = tmp_path / "photos" / "TEST_1" / "TEST_1-places1.jpg"
    photo_file.parent.mkdir(parents=True)
    photo_file.write_bytes(b"TEST_jpeg")
    append_rows([station(1), {"row_type": "photo", "location_id": "TEST_1",
                              "photo_file": "photos/TEST_1/TEST_1-places1.jpg"}], path)
    remove_company("TEST_company", path)
    assert read_rows(path) == [] and not photo_file.exists()
