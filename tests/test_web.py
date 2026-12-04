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
    assert page["images"] == [{"url": ROOT + "/team.png", "alt": "TEST_team photo", "context": "TEST_photo context"}]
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


def test_starting_www_does_not_widen_to_parent():
    reader = SiteReader("https://www.test.example")
    with pytest.raises(WebError):
        reader.fetch_page(ROOT)
    assert reader._url("https://sub.www.test.example/") == "https://sub.www.test.example/"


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
    with pytest.raises(WebError, match="TEST_timeout"):
        reader.fetch_page(ROOT)
    with pytest.raises(WebError, match="robots"):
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
    routes, _ = responses
    routes[ROOT + "/"] = (200, {"content-type": "text/html"}, TEST_HTML)
    reader = SiteReader(ROOT, max_pages=1, max_text_length=10)
    assert len(reader.fetch_page(ROOT)["text"]) == 10
    with pytest.raises(WebError, match="Page limit"):
        reader.fetch_page(ROOT)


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
