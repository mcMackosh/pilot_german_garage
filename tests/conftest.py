import pytest


@pytest.fixture(autouse=True)
def no_busy_wait(monkeypatch):
    """Tests never wait for a busy public server."""
    monkeypatch.setattr("stations.web.BUSY_WAIT", 0)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Tests never reach a real website; a test that needs pages routes _request itself."""
    from stations.web import SiteReader, WebError

    def offline(self, url, limit):
        raise WebError("TEST_network disabled")

    monkeypatch.setattr(SiteReader, "_request", offline)


@pytest.fixture(autouse=True)
def no_map_services(monkeypatch):
    """Tests never call Overpass or OSRM; a test that needs answers passes request_json itself."""
    def offline(*args, **kwargs):
        raise OSError("TEST_network disabled")

    monkeypatch.setattr("stations.nearby.urlopen", offline)


@pytest.fixture(autouse=True)
def no_register_key(monkeypatch):
    """Tests never spend OpenRegister credits."""
    monkeypatch.delenv("OPENREGISTER_API_KEY", raising=False)
