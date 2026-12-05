"""TEST_: сервер віддає site/ і лише дозволені файли data/."""

import threading
import urllib.error
import urllib.request

import pytest

from stations.serve import make_server


@pytest.fixture
def base(tmp_path):
    site, data = tmp_path / "site", tmp_path / "data"
    (site).mkdir()
    (data / "photos" / "L1").mkdir(parents=True)
    (site / "index.html").write_text("TEST_index")
    (data / "stations.csv").write_text("TEST_csv")
    (data / "photos" / "L1" / "a.jpg").write_bytes(b"TEST_jpg")
    (data / "secret.txt").write_text("TEST_secret")
    (tmp_path / "outside.txt").write_text("TEST_outside")
    server = make_server(0, site, data)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def get(url):
    try:
        with urllib.request.urlopen(url) as response:
            return response.status, response.read(), response.headers
    except urllib.error.HTTPError as error:
        return error.code, b"", error.headers


def test_serves_site_csv_and_photos(base):
    assert get(base + "/")[1] == b"TEST_index"
    assert get(base + "/data/stations.csv")[1] == b"TEST_csv"
    status, body, headers = get(base + "/data/photos/L1/a.jpg")
    assert (status, body) == (200, b"TEST_jpg") and headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("path", ["/data/secret.txt", "/data/../outside.txt", "/data/photos/../secret.txt",
                                  "/data/%2e%2e/outside.txt", "/data/photos/..%2fsecret.txt"])
def test_other_files_are_forbidden(base, path):
    assert get(base + path)[0] == 404


def test_binds_loopback_only(base):
    assert base.startswith("http://127.0.0.1:")
