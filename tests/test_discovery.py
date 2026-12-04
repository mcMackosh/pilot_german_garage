"""TEST_ synthetic catalog fragments; only the HTTP boundary is mocked."""

import json

import pytest

from stations.discovery import CATALOGS, CENTER, discover, group_sites, haversine
from stations.schema import COLUMNS
from stations.web import SiteReader

TEST_GTU = "https://www.gtue.de/standorte/TEST_station-regensburg/100"
TEST_GTU_TWO = "https://www.gtue.de/standorte/TEST_station-regenstauf/101"
TEST_NORD = "https://www.tuev-nord.de/de/stationen/TEST_station-cham/"


def TEST_gtu_page(*, lat=49.02, website="https://www.test-operator.example/", service="Hauptuntersuchung Pkw"):
    item = {"@type": "ProfessionalService", "name": "TEST_Operator",
            "address": {"streetAddress": "TEST_Straße 13", "postalCode": "TEST_92421",
                        "addressLocality": "TEST_Ort"},
            "geo": {"latitude": lat, "longitude": 12.1},
            "hasOfferCatalog": {"itemListElement": [{"name": service}]}}
    link = f'<a href="{website}">{website.removeprefix("https://").strip("/")}</a>' if website else ""
    return f'<script type="application/ld+json">{json.dumps({"@graph": [item]})}</script>{link}'


def TEST_sitemap(*urls):
    return '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + ''.join(
        f'<url><loc>{url}</loc></url>' for url in urls) + '</urlset>'


def TEST_nord_page(lat=49.20638, lon=12.67842, partner=True):
    places = json.dumps([{"name": "TEST_Nord", "coords": {"lat": lat, "lng": lon}}])
    return (f"<div data-googlemap-locations='{places}'></div>"
            '<div><div>TEST_Straße 5</div><div>93413 TEST_Cham</div></div>'
            + ('<h2>TÜV NORD-Partner</h2>' if partner else '')
            + '<a href="https://test-nord.example/">Weitere Informationen zum TEST_Büro</a>')


@pytest.fixture
def TEST_network(monkeypatch):
    responses = {
        CATALOGS["GTÜ"]: TEST_sitemap(TEST_GTU), TEST_GTU: TEST_gtu_page(),
        CATALOGS["TÜV NORD"]: f'<a data-list-teaser data-id="TEST_hash/pages/519/0/0/0" href="{TEST_NORD}">TEST_Cham</a>',
        TEST_NORD: TEST_nord_page(),
        CATALOGS["KÜS"]: (503, {}, b""),
        CATALOGS["FSP"]: '<h1>TEST_Locator</h1>',
    }
    calls = []

    def request(self, url, limit):
        calls.append(url)
        if url.endswith('/robots.txt'):
            return 200, {"content-type": "text/plain"}, b"User-agent: *\nDisallow:\n"
        result = responses[url]
        if isinstance(result, tuple):
            return result
        return 200, {"content-type": "text/xml" if url.endswith(".xml") else "text/html"}, result.encode()

    monkeypatch.setattr(SiteReader, "_request", request)
    return responses, calls


def test_TEST_csv_seeds_and_partial_reports(TEST_network, capsys):
    seeds = discover()
    assert len(seeds) == 1
    seed = seeds[0]
    assert set(seed) <= set(COLUMNS)
    assert seed["location_id"] == "gtue-100"
    assert seed["company_id"] == "dom-test-operator.example"
    assert seed["website"] == "https://www.test-operator.example/"
    assert seed["coord_source"] == "catalog"
    assert seed["address"] == "TEST_Straße 13, TEST_92421 TEST_Ort"
    output = capsys.readouterr().out
    assert "GTÜ: found=1 selected=1 errors=0" in output
    assert "TÜV NORD: found=1 selected=0 errors=0" in output
    assert "KÜS: found=0 selected=0 errors=1" in output
    assert "HTTP 503" in output
    assert "FSP: found=0 selected=0 errors=1" in output
    assert "unsupported" in output and "partial coverage" in output


def test_TEST_town_tokens_skip_substrings_and_deduplicate(TEST_network):
    responses, calls = TEST_network
    unrelated = 'https://www.gtue.de/standorte/TEST_hicham-aachen/900'
    responses[CATALOGS["GTÜ"]] = TEST_sitemap(TEST_GTU, TEST_GTU, unrelated)
    assert len(discover()) == 1
    assert calls.count(TEST_GTU) == 1
    assert unrelated not in calls


def test_TEST_nonautomotive_filtered(TEST_network):
    responses, _ = TEST_network
    responses[TEST_GTU] = TEST_gtu_page(service="Anlagen mit entzündlichen Flüssigkeiten")
    assert discover() == []


def test_TEST_catalog_seen_before_radius_and_limit(TEST_network):
    responses, _ = TEST_network
    responses[CATALOGS["GTÜ"]] = TEST_sitemap(TEST_GTU_TWO, TEST_GTU)
    responses[TEST_GTU_TWO] = TEST_gtu_page(lat=50)
    seeds = discover(limit=1)
    assert seeds[0]["n_locations_catalog_seen"] == 2
    assert seeds[0]["location_id"] == "gtue-100"


def test_TEST_missing_websites_are_distinct(TEST_network):
    responses, _ = TEST_network
    responses[CATALOGS["GTÜ"]] = TEST_sitemap(TEST_GTU, TEST_GTU_TWO)
    responses[TEST_GTU] = TEST_gtu_page(website="")
    responses[TEST_GTU_TWO] = TEST_gtu_page(website="", lat=49.03)
    seeds = discover()
    assert len(group_sites(seeds)) == 2
    assert all(s["collection_status"] == "no_website" for s in seeds)
    assert all(s["n_locations_catalog_seen"] == 1 for s in seeds)


def test_TEST_group_domain_www_paths_and_orgs(TEST_network):
    responses, _ = TEST_network
    responses[TEST_NORD] = TEST_nord_page(lat=49.04, lon=12.1).replace(
        'https://test-nord.example/', 'https://test-operator.example/TEST_branch')
    seeds = discover()
    assert len(seeds) == 2
    assert list(group_sites(seeds)) == ["dom-test-operator.example"]
    assert all(s["n_locations_catalog_seen"] == 2 for s in seeds)
    assert seeds[1]["location_id"] == "tuev-nord-519"


def test_TEST_sort_raw_distance_and_radius_boundary(TEST_network):
    responses, _ = TEST_network
    responses[TEST_NORD] = TEST_nord_page(lat=CENTER[0], lon=CENTER[1])
    assert discover(limit=1)[0]["location_id"] == "tuev-nord-519"
    assert len(discover(radius_km=0)) == 1
    boundary = haversine(49.02, 12.1)
    assert len(discover(radius_km=boundary)) == 2
    assert len(discover(radius_km=boundary - 1e-8)) == 1
    assert discover(limit=0) == []


@pytest.mark.parametrize('bad', ['<urlset>', '<urlset/>'])
def test_TEST_bad_catalog_is_explicit(TEST_network, capsys, bad):
    TEST_network[0][CATALOGS["GTÜ"]] = bad
    assert discover() == []
    assert "GTÜ: Catalog failed:" in capsys.readouterr().out


@pytest.mark.parametrize('body', ['<p>TEST_missing JSONLD</p>', '<script type="application/ld+json">TEST_invalid</script>', TEST_gtu_page(lat="nan")])
def test_TEST_bad_detail_is_explicit(TEST_network, capsys, body):
    TEST_network[0][TEST_GTU] = body
    assert discover() == []
    assert "GTÜ: found=0 selected=0 errors=1" in capsys.readouterr().out


def test_TEST_robots_denial_and_cross_domain_redirect_not_followed(TEST_network, monkeypatch, capsys):
    original = SiteReader._request

    def request(self, url, limit):
        if url == TEST_GTU:
            return 302, {"location": "https://test-other.example/TEST_redirect"}, b""
        if url == 'https://www.tuev-nord.de/robots.txt':
            return 200, {"content-type": "text/plain"}, b'User-agent: *\nDisallow: /\n'
        return original(self, url, limit)

    monkeypatch.setattr(SiteReader, '_request', request)
    assert discover() == []
    output = capsys.readouterr().out
    assert "outside the starting hostname" in output
    assert "denied by robots.txt" in output


def test_TEST_operator_not_fetched_or_canonicalized(TEST_network):
    responses, calls = TEST_network
    responses[TEST_GTU] += '<link rel="canonical" href="https://test-other.example/TEST_fake">'
    seeds = discover()
    assert seeds[0]["company_id"] == 'dom-test-operator.example'
    assert not any('test-operator.example' in url for url in calls)
    assert 'cross-domain' in seeds[0]["notes"]


def test_TEST_budget_and_injected_reader(TEST_network, capsys):
    readers = []

    def factory(url):
        readers.append(url)
        return SiteReader(url)

    assert discover(reader_factory=factory, max_detail_pages=0) == []
    assert readers == list(CATALOGS.values())
    assert 'budget exhausted' in capsys.readouterr().out


def test_TEST_nonpartner_nord_not_a_target(TEST_network):
    TEST_network[0][TEST_NORD] = TEST_nord_page(lat=49.01, partner=False)
    assert len(discover()) == 1


@pytest.mark.parametrize('kwargs', [{'limit': 21}, {'limit': -1}, {'radius_km': -1}, {'radius_km': float('nan')}, {'max_detail_pages': -1}])
def test_TEST_invalid_limits(kwargs):
    with pytest.raises(ValueError):
        discover(**kwargs)


def test_TEST_haversine_plausibility():
    assert haversine(*CENTER) == 0
    assert 33 < haversine(49.31333, 12.10314) < 34
    assert 46 < haversine(49.20638, 12.67842) < 49
