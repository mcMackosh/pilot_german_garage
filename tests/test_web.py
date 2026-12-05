"""Synthetic TEST_ HTTP/DNS fixtures only; no live network requests."""

import socket
from unittest.mock import Mock

import pytest

from stations import web
from stations.web import SiteReader, WebError

ROOT = "https://test.example"
_REAL_PACE = web._pace
TEST_HTML = b"""<html><header>TEST_header</header><nav>TEST_nav</nav>
<script>TEST_script</script><style>TEST_style</style><main>
<h1>TEST_Pruefstelle</h1><p>TEST_team has 5 people.</p>
<a href='/team#people'>Team</a><a href='/team'>duplicate</a>
<a href='https://sub.test.example/info'>subdomain</a>
<a href='https://example/'>parent</a><a href='javascript:alert(1)'>bad</a>
<figure><img src='/team.png' alt='TEST_team photo'>TEST_photo context</figure>
<img src='https://evil.example/image.png'></main></html>"""


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", Mock(side_effect=AssertionError("Unexpected DNS")))
    monkeypatch.setattr(socket, "socket", Mock(side_effect=AssertionError("Unexpected connection")))
    monkeypatch.setattr(web, "_pace", Mock())


@pytest.fixture
def responses(monkeypatch):
    routes = {ROOT + "/robots.txt": (200, {"content-type": "text/plain"}, b"User-agent: *\nDisallow: /private\n")}
    calls = []

    def request(self, url, limit):
        calls.append(url)
        result = routes[url]
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(SiteReader, "_request", request)
    return routes, calls


def test_page_text_links_images_and_citations(responses):
    routes, calls = responses
    routes[ROOT + "/"] = (200, {"content-type": "text/html; charset=utf-8"}, TEST_HTML)
    reader = SiteReader(ROOT)
    page = reader.fetch_page(ROOT)
    assert "TEST_Pruefstelle" in page["text"]
    assert all(item not in page["text"] for item in ("TEST_script", "TEST_nav", "TEST_style", "TEST_header"))
    assert page["links"] == [ROOT + "/team", "https://sub.test.example/info"]
    assert page["images"][0] == {"url": ROOT + "/team.png", "alt": "TEST_team photo", "context": "TEST_photo context"}
    # An image the page embeds from another public HTTPS host (a CDN) is listed; its host serves images only.
    assert page["images"][1]["url"] == "https://evil.example/image.png" and reader.image_hosts == {"evil.example"}
    assert reader.quote_found(ROOT, "test_TEAM  HAS 5 PEOPLE.")
    assert not reader.quote_found(ROOT, "TEST_invented")
    assert not reader.quote_found(ROOT + "/unread", "TEST_team")
    assert not reader.quote_found(ROOT, "")
    reader.fetched_text[ROOT + "/quotes"] = "TEST_„Team“ has ＦＩＶＥ people"
    assert reader.quote_found(ROOT + "/quotes", 'test_"team" has five people')
    reader.fetch_page(ROOT)
    assert calls.count(ROOT + "/robots.txt") == 1


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://test.example/", "https://user:test@test.example/",
    "https://test.example:444/", "http://test.example:443/", "https://test.example:80/",
    "https://test.example.evil.example/", "https://example/", "https://eviltest.example/",
    "https://test.example\\@evil.example/", "https://test.example/\nheader",
    "https://127.0.0.1/", "https://[::1]/", "https://169.254.169.254/",
])
def test_url_boundary(url):
    with pytest.raises(WebError):
        SiteReader(ROOT).fetch_page(url)


def test_starting_subdomain_other_than_www_does_not_widen_to_parent():
    reader = SiteReader("https://shop.test.example")
    with pytest.raises(WebError, match="outside"):
        reader._url("https://test.example/")
    assert reader._url("https://sub.shop.test.example/") == "https://sub.shop.test.example/"


@pytest.mark.parametrize("status", [401, 403, 429, 500])
def test_robots_errors_fail_closed_and_are_cached(responses, status):
    routes, calls = responses
    routes[ROOT + "/robots.txt"] = (status, {}, b"")
    reader = SiteReader(ROOT)
    for _ in range(2):
        with pytest.raises(WebError, match="robots"):
            reader.fetch_page(ROOT)
    assert calls == [ROOT + "/robots.txt"]


def test_robots_network_failure_stays_denied(responses):
    routes, calls = responses
    routes[ROOT + "/robots.txt"] = WebError("TEST_timeout")
    reader = SiteReader(ROOT)
    with pytest.raises(WebError, match="robots.txt unavailable.*TEST_timeout"):
        reader.fetch_page(ROOT)
    # Cached, and reported as unavailable, never as a robots.txt denial.
    with pytest.raises(WebError, match="robots.txt unavailable.*TEST_timeout"):
        reader.fetch_page(ROOT)
    assert len(calls) == 1


def test_robots_404_allows_and_disallow_blocks(responses):
    routes, calls = responses
    reader = SiteReader(ROOT)
    with pytest.raises(WebError, match="robots"):
        reader.fetch_page(ROOT + "/private")
    assert calls == [ROOT + "/robots.txt"]
    routes[ROOT + "/robots.txt"] = (404, {}, b"")
    routes[ROOT + "/private"] = (200, {"content-type": "text/html"}, TEST_HTML)
    assert SiteReader(ROOT).fetch_page(ROOT + "/private")["text"]


def test_robots_html_error_page_denied(responses):
    routes, _ = responses
    routes[ROOT + "/robots.txt"] = (200, {"content-type": "text/html"}, TEST_HTML)
    with pytest.raises(WebError, match="robots"):
        SiteReader(ROOT).fetch_page(ROOT)


@pytest.mark.parametrize("location", ["https://evil.example/", "http://127.0.0.1/", "/private"])
def test_redirect_policy_checked_before_target_request(responses, location):
    routes, calls = responses
    routes[ROOT + "/"] = (302, {"location": location}, b"")
    with pytest.raises(WebError):
        SiteReader(ROOT).fetch_page(ROOT)
    assert calls == [ROOT + "/robots.txt", ROOT + "/"]


def test_redirects_subdomain_robots_and_original_citation_url(responses):
    routes, _ = responses
    routes[ROOT + "/"] = (302, {"location": "https://sub.test.example/team"}, b"")
    routes["https://sub.test.example/robots.txt"] = (404, {}, b"")
    routes["https://sub.test.example/team"] = (200, {"content-type": "text/html"}, TEST_HTML)
    reader = SiteReader(ROOT)
    assert reader.fetch_page(ROOT)["url"] == "https://sub.test.example/team"
    assert reader.quote_found(ROOT, "TEST_team has 5 people")


def test_redirect_limit_including_robots(responses):
    routes, calls = responses
    routes[ROOT + "/robots.txt"] = (302, {"location": "/robots.txt"}, b"")
    with pytest.raises(WebError, match="Redirect"):
        SiteReader(ROOT, max_redirects=2).fetch_page(ROOT)
    assert len(calls) == 3


def test_page_and_text_limits(responses):
    routes, calls = responses
    routes[ROOT + "/"] = (200, {"content-type": "text/html"}, TEST_HTML)
    reader = SiteReader(ROOT, max_pages=1, max_text_length=10)
    page = reader.fetch_page(ROOT)
    assert len(page["text"]) == 10
    assert reader.fetch_page(ROOT) == page
    with pytest.raises(WebError, match="Page limit"):
        reader.fetch_page(ROOT + "/uncached")
    assert calls == [ROOT + "/robots.txt", ROOT + "/"]


def test_repeated_normalized_page_is_cached_and_returns_fresh_copies(responses):
    routes, calls = responses
    routes[ROOT + "/"] = (200, {"content-type": "text/html"}, TEST_HTML)
    reader = SiteReader(ROOT)
    page = reader.fetch_page("https://TEST.example:443#first")
    expected = reader.fetch_page(ROOT + "/#second")
    assert page == expected
    assert page is not expected
    page["text"] = "TEST_changed"
    page["links"].clear()
    page["images"][0]["alt"] = "TEST_changed"
    page["images"].append({"url": "TEST_changed"})
    cached = reader.fetch_page(ROOT)
    assert cached == expected
    cached["links"].append("TEST_changed")
    cached["images"][0]["context"] = "TEST_changed"
    assert reader.fetch_page(ROOT) == expected
    assert reader._pages == 1
    assert calls == [ROOT + "/robots.txt", ROOT + "/"]
    with pytest.raises(WebError, match="outside"):
        reader.fetch_page("https://external.example/")
    assert len(calls) == 2


def test_redirect_original_and_final_urls_share_cached_page(responses):
    routes, calls = responses
    final = "https://sub.test.example/team"
    routes[ROOT + "/"] = (302, {"location": final}, b"")
    routes["https://sub.test.example/robots.txt"] = (404, {}, b"")
    routes[final] = (200, {"content-type": "text/html"}, TEST_HTML)
    reader = SiteReader(ROOT, max_pages=1)
    page = reader.fetch_page(ROOT)
    assert page["url"] == final
    assert reader.fetch_page(ROOT + "/#again") == page
    assert reader.fetch_page(final + "#people") == page
    assert reader.quote_found(ROOT, "TEST_team has 5 people")
    assert reader.quote_found(final, "TEST_team has 5 people")
    assert reader._pages == 1
    assert calls == [ROOT + "/robots.txt", ROOT + "/", "https://sub.test.example/robots.txt", final]


@pytest.mark.parametrize("labels", [
    ("IMPRESSUM", "KONTAKT", "STANDORTE", "FILIALEN", "LEISTUNGEN", "DIENSTLEISTUNGEN", "TEAM", "ÜBER UNS"),
    ("Anbieterkennzeichnung", "Kontaktinformationen", "Niederlassungen", "Prüfstellen", "Service", "Angebote", "Mitarbeiter", "Über-uns"),
    ("Impressum", "Kontakt", "Standort", "Filiale", "Leistung", "Dienstleistung", "Unser Team", "Ueber uns"),
    ("Impressum", "Contact", "Niederlassung", "Pruefstellen", "Service", "Angebot", "Belegschaft", "Uber-uns"),
    ("Impressum", "Kontakt", "Standorte", "Filialen", "Leistungen", "Dienstleistungen", "Mitarbeiter", "Über uns"),
])
@pytest.mark.parametrize("source", ["label", "url"])
def test_links_prioritize_german_categories_stably(responses, labels, source):
    routes, calls = responses
    order = [8, 6, 4, 2, 0, 7, 5, 3, 1, 9]
    labels = [*labels, "TEST_Nachrichten", "TEST_Datenschutz"]
    paths = [f"/TEST_{i}" if source == "label" else "/" + label.replace(" ", "-") for i, label in enumerate(labels)]
    html = "<nav>" + "".join(
        f'<a href="{paths[i]}">{labels[i] if source == "label" else "TEST_link"}</a>' for i in order
    ) + '<a href="https://external.example/impressum">Impressum</a></nav><p>TEST_page</p>'
    routes[ROOT + "/"] = (200, {"content-type": "text/html"}, html.encode())
    page = SiteReader(ROOT).fetch_page(ROOT)
    assert page["links"] == [ROOT + paths[i] if source == "label" else SiteReader(ROOT)._url(ROOT + paths[i])
                             for i in [0, 1, 2, 3, 4, 5, 6, 7, 8, 9]]
    assert calls == [ROOT + "/robots.txt", ROOT + "/"]


def test_links_are_prioritized_before_limit_and_duplicates_use_best_label(responses):
    routes, _ = responses
    html = '<a href="/TEST_legal">TEST_generic</a>'
    html += "".join(f'<a href="/TEST_news/{i}">TEST_news</a>' for i in range(205))
    html += '<a href="/TEST_legal#legal">Impressum</a><a href="/kontakt">Kontakt</a>'
    routes[ROOT + "/"] = (200, {"content-type": "text/html"}, html.encode())
    links = SiteReader(ROOT).fetch_page(ROOT)["links"]
    assert len(links) == 200
    assert links[:3] == [ROOT + "/TEST_legal", ROOT + "/kontakt", ROOT + "/TEST_news/0"]
    assert links.count(ROOT + "/TEST_legal") == 1


def test_image_transport_and_robots(responses):
    routes, calls = responses
    routes[ROOT + "/team.png"] = (200, {"content-type": "image/png"}, b"TEST_image_bytes")
    reader = SiteReader(ROOT)
    reader.discovered_images.update({ROOT + "/team.png": ROOT, ROOT + "/private/photo.png": ROOT})
    assert reader.fetch_image(ROOT + "/team.png") == b"TEST_image_bytes"
    with pytest.raises(WebError, match="robots"):
        reader.fetch_image(ROOT + "/private/photo.png")
    assert len(calls) == 2
    routes[ROOT + "/team.png"] = (200, {"content-type": "image/svg+xml"}, b"TEST_svg")
    with pytest.raises(WebError, match="image"):
        reader.fetch_image(ROOT + "/team.png")


def address(ip):
    return (socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "fc00::1", "0.0.0.0", "224.0.0.1", "192.0.2.1", "::ffff:127.0.0.1"])
def test_dns_all_answers_must_be_global(monkeypatch, ip):
    monkeypatch.setattr(socket, "getaddrinfo", Mock(return_value=[address("8.8.8.8"), address(ip)]))
    with pytest.raises(WebError, match="non-public"):
        SiteReader(ROOT)._request(ROOT, 100)
    socket.socket.assert_not_called()


@pytest.fixture
def transport(monkeypatch):
    resolver = Mock(return_value=[address("8.8.8.8")])
    monkeypatch.setattr(socket, "getaddrinfo", resolver)
    response = Mock(status=200)
    response.getheaders.return_value = [("Content-Type", "text/html")]
    response.read1.side_effect = [b"TEST_html", b""]
    connection = Mock()
    connection.getresponse.return_value = response
    factory = Mock(return_value=connection)
    monkeypatch.setattr(web.http.client, "HTTPSConnection", factory)
    return resolver, response, connection, factory


def test_transport_bounded_reads_and_original_tls_host(transport):
    resolver, response, connection, factory = transport
    assert SiteReader(ROOT)._request(ROOT, 100)[2] == b"TEST_html"
    assert factory.call_args.args[0] == "test.example"
    assert factory.call_args.kwargs["context"].check_hostname
    assert factory.call_args.kwargs["context"].verify_mode == web.ssl.CERT_REQUIRED
    assert resolver.call_count == 1
    assert response.read1.call_args_list[0].args == (101,)
    assert connection.request.call_args.kwargs["headers"]["User-Agent"] == web.USER_AGENT
    connection.close.assert_called_once()


def test_standard_https_connection_pins_ip_and_retains_sni(monkeypatch):
    resolver = Mock(return_value=[address("8.8.8.8")])
    monkeypatch.setattr(socket, "getaddrinfo", resolver)
    sock = Mock()
    monkeypatch.setattr(socket, "socket", Mock(return_value=sock))
    context = Mock()
    context.wrap_socket.return_value = sock
    monkeypatch.setattr(web.ssl, "create_default_context", Mock(return_value=context))
    response = Mock(status=200)
    response.getheaders.return_value = []
    response.read1.side_effect = [b"TEST_body", b""]
    monkeypatch.setattr(web.http.client.HTTPConnection, "getresponse", Mock(return_value=response))
    assert SiteReader(ROOT)._request(ROOT, 100)[2] == b"TEST_body"
    sock.connect.assert_called_once_with(("8.8.8.8", 443))
    context.wrap_socket.assert_called_once_with(sock, server_hostname="test.example")
    assert resolver.call_count == 1
    response.close.assert_called_once()
    sock.close.assert_called_once()


def test_connection_uses_validated_numeric_address_no_reresolution(transport, monkeypatch):
    resolver, _, connection, _ = transport
    reader = SiteReader(ROOT)
    reader._request(ROOT, 100)
    pinned = Mock()
    monkeypatch.setattr(socket, "socket", Mock(return_value=pinned))
    assert connection._create_connection(("test.example", 443), 10) is pinned
    pinned.connect.assert_called_once_with(("8.8.8.8", 443))
    assert resolver.call_count == 1


@pytest.mark.parametrize("headers,chunks,match", [
    ([("Content-Length", "101")], [], "byte limit"),
    ([], [b"x" * 101], "byte limit"),
    ([("Content-Encoding", "gzip")], [], "Compressed"),
    ([("Content-Length", "bad")], [], "HTTP request failed"),
])
def test_transport_rejects_unbounded_responses(transport, headers, chunks, match):
    _, response, connection, _ = transport
    response.getheaders.return_value = headers
    response.read1.side_effect = chunks
    with pytest.raises(WebError, match=match):
        SiteReader(ROOT)._request(ROOT, 100)
    connection.close.assert_called_once()


def test_transport_timeout_is_wrapped_and_closed(transport):
    _, response, connection, _ = transport
    response.read1.side_effect = TimeoutError("TEST_timeout")
    with pytest.raises(WebError, match="TEST_timeout"):
        SiteReader(ROOT)._request(ROOT, 100)
    connection.close.assert_called_once()


def test_body_deadline_prevents_endless_small_chunks(transport, monkeypatch):
    _, response, _, _ = transport
    monkeypatch.setattr(web.time, "monotonic", Mock(side_effect=[0.0, 0.1, 0.2, 16.0]))
    response.read1.side_effect = [b"T", b"E", b"S", b"T"]
    with pytest.raises(WebError, match="timed out"):
        SiteReader(ROOT)._request(ROOT, 100)
    assert response.read1.call_count == 1


def test_dns_revalidated_on_each_hop(monkeypatch, transport):
    resolver, _, _, _ = transport
    resolver.side_effect = [[address("8.8.8.8")], [address("127.0.0.1")]]
    reader = SiteReader(ROOT)
    reader._request(ROOT, 100)
    with pytest.raises(WebError, match="non-public"):
        reader._request(ROOT + "/next", 100)


def test_pacing_is_per_hostname(monkeypatch):
    monkeypatch.setattr(web, "_pace", _REAL_PACE)
    web._HOST_REQUESTS.clear()
    clock = Mock(side_effect=[10.0, 10.0, 10.25, 11.0, 11.0, 11.0])
    sleep = Mock()
    monkeypatch.setattr(web.time, "monotonic", clock)
    monkeypatch.setattr(web.time, "sleep", sleep)
    web._pace("test.example")
    web._pace("test.example")
    web._pace("sub.test.example")
    assert [call.args[0] for call in sleep.call_args_list] == [0.0, 0.75, 0.0]
    web._HOST_REQUESTS.clear()


def test_robots_octet_stream_is_parsed(responses):
    routes, _ = responses
    routes[ROOT + "/robots.txt"] = (200, {"content-type": "application/octet-stream"}, b"User-agent: *\nDisallow: /private\n")
    routes[ROOT + "/open"] = (200, {"content-type": "text/html"}, TEST_HTML)
    reader = SiteReader(ROOT)
    assert reader.fetch_page(ROOT + "/open")["text"]
    with pytest.raises(WebError, match="denied by robots"):
        reader.fetch_page(ROOT + "/private")


def test_www_site_may_redirect_to_bare_domain():
    reader = SiteReader("https://www.test.example/")
    assert reader.root_host == "test.example"
    assert reader._url("https://test.example/impressum").startswith("https://test.example/")
    with pytest.raises(WebError, match="outside"):
        reader._url("https://other.example/")


ARCHIVE = "https://web.archive.org/web/20260412033319id_/"


def test_archive_mode_reads_snapshot_without_live_robots(responses):
    routes, calls = responses
    html = {"content-type": "text/html"}
    # Wayback redirects to the nearest capture; the original URL stays on the operator's domain.
    routes[ARCHIVE + ROOT + "/"] = (302, {"location": "/web/20260412040000id_/https://test.example/"}, b"")
    routes["https://web.archive.org/web/20260412040000id_/https://test.example/"] = (200, html, TEST_HTML)
    reader = SiteReader(ROOT, archive="20260412033319")
    page = reader.fetch_page(ROOT)
    assert page["url"] == ROOT + "/" and "TEST_Pruefstelle" in page["text"]
    assert ROOT + "/robots.txt" not in calls and reader.quote_found(ROOT, "TEST_team has 5 people.")


def test_archive_redirect_off_domain_or_outside_archive_is_refused(responses):
    routes, _ = responses
    routes[ARCHIVE + ROOT + "/"] = (302, {"location": "/web/20260412040000id_/https://evil.example/"}, b"")
    with pytest.raises(WebError, match="outside"):
        SiteReader(ROOT, archive="20260412033319").fetch_page(ROOT)
    routes[ARCHIVE + ROOT + "/"] = (302, {"location": "https://evil.example/x"}, b"")
    with pytest.raises(WebError, match="outside web.archive.org"):
        SiteReader(ROOT, archive="20260412033319").fetch_page(ROOT)


def test_latest_snapshot_picks_newest_and_rejects_old_or_missing():
    from datetime import UTC, datetime
    recent = datetime.now(UTC).strftime("%Y%m%d") + "000000"
    seen = []
    fetch = lambda url: seen.append(url) or f'[["timestamp"],["20200101000000"],["{recent}"]]'
    assert web.latest_snapshot(ROOT, fetch=fetch) == recent
    assert "statuscode%3A200" in seen[0] and "test.example%2F" in seen[0]
    assert web.latest_snapshot(ROOT, fetch=lambda url: '[["timestamp"],["20200101000000"]]') == ""
    assert web.latest_snapshot(ROOT, fetch=lambda url: "[]") == ""
    assert web.latest_snapshot(ROOT, fetch=Mock(side_effect=OSError("TEST_down"))) == ""


def test_gunzip_decompresses_archive_body_within_limit():
    import gzip
    body = gzip.compress(b"TEST_" * 1000)
    assert web._gunzip(body, 10_000) == b"TEST_" * 1000
    with pytest.raises(WebError, match="byte limit"):
        web._gunzip(body, 100)


def test_crawl_reads_site_once_outside_page_budget(responses):
    from stations.web import keyword_hits
    routes, calls = responses
    html = lambda body: (200, {"content-type": "text/html"}, body.encode())
    routes[ROOT + "/"] = html('<a href="/karriere">K</a><a href="/karriere/">K2</a><a href="/doc.pdf">P</a>'
                              '<a href="https://other.example/x">X</a> TEST_Start')
    routes[ROOT + "/karriere"] = html("TEST_ Soeben haben wir unsere neue zweispurige Prüfstelle eröffnet")
    routes[ROOT + "/karriere/"] = html("TEST_ Soeben haben wir unsere neue zweispurige Prüfstelle eröffnet")
    reader = SiteReader(ROOT, max_pages=1)
    read = reader.crawl(10)
    assert read == [ROOT + "/", ROOT + "/karriere"] and reader._pages == 0
    assert ROOT + "/doc.pdf" not in calls and reader.unread[ROOT + "/doc.pdf"].startswith("file")
    reader.fetch_page(ROOT + "/karriere")  # cached: free
    assert reader._pages == 0 and reader.quote_found(ROOT + "/karriere", "neue zweispurige Prüfstelle")
    hits = keyword_hits({url: reader.fetched_text[url] for url in read})
    assert hits["lanes"][0]["url"] == ROOT + "/karriere" and "zweispurige" in hits["lanes"][0]["snippet"]


def test_quote_matches_despite_dashes_and_soft_hyphens(responses):
    routes, _ = responses
    routes[ROOT + "/"] = (200, {"content-type": "text/html"}, "TEST_ Mo–Fr 08–12 Uhr, Prüf­ingenieur".encode())
    reader = SiteReader(ROOT)
    reader.fetch_page(ROOT)
    assert reader.quote_found(ROOT, "Mo-Fr 08-12 Uhr, Prüfingenieur")


def test_keyword_hits_skip_repeated_menu_and_legal_pages():
    from stations.web import keyword_hits
    menu = "TEST_Menü Home Standorte Prüfungen Gutachten Schadengutachten Wertgutachten Oldtimer Kontakt Datenschutz Impressum "
    pages = {ROOT + "/": menu + "Start", ROOT + "/a": menu + "Wir erstellen jedes Schadengutachten neutral.",
             ROOT + "/agb": "TEST_ gerichtlich bestellt Sachverständiger", ROOT + "/b": menu + "nichts"}
    hits = keyword_hits(pages)
    assert [hit["url"] for hit in hits["sga"]] == [ROOT + "/a"]  # the menu on every page is no evidence
    assert "gga" not in hits


def test_image_from_embedded_cdn_is_viewable_but_pages_stay_on_site(responses):
    from io import BytesIO

    from PIL import Image
    routes, calls = responses
    cdn = "https://cdn.test-builder.example/TEST_hall.png"
    routes[ROOT + "/"] = (200, {"content-type": "text/html"}, f'<img src="{cdn}" alt="TEST_Halle"><a href="https://cdn.test-builder.example/page">x</a>'.encode())
    routes["https://cdn.test-builder.example/robots.txt"] = (404, {}, b"")
    out = BytesIO()
    Image.new("RGB", (10, 10)).save(out, format="PNG")
    routes[cdn] = (200, {"content-type": "image/png"}, out.getvalue())
    reader = SiteReader(ROOT)
    page = reader.fetch_page(ROOT)
    assert page["images"][0]["url"] == cdn and page["links"] == []
    assert reader.view_image(cdn)[0]["type"] == "image"
    with pytest.raises(WebError):
        reader.fetch_page("https://cdn.test-builder.example/page")


def test_quote_matches_non_breaking_hyphen():
    from stations.web import _normalize_text
    assert _normalize_text("Unfall‑ & Schadensgutachten") == _normalize_text("Unfall- & Schadensgutachten")
