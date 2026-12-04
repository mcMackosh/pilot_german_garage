"""TEST_ synthetic images in memory and mocked HTTP/API only."""

import base64
from io import BytesIO
from unittest.mock import Mock

import pytest
from PIL import Image

from stations.agents import research_site, station_rows, tools, validate_evidence
from stations.schema import SiteResult
from stations.web import SiteReader, WebError
from test_agents import FakeClient, SEEDS, payload, response, tool

ROOT = "https://test.example"
PHOTO = ROOT + "/TEST_team.png"


def image_bytes(size=(2400, 1200), format="PNG", mode="RGB"):
    output = BytesIO()
    Image.new(mode, size).save(output, format=format)
    return output.getvalue()


@pytest.fixture
def reader(monkeypatch):
    monkeypatch.setattr("socket.getaddrinfo", Mock(side_effect=AssertionError("Unexpected DNS")))
    monkeypatch.setattr("socket.socket", Mock(side_effect=AssertionError("Unexpected network")))
    routes = {
        ROOT + "/robots.txt": (200, {"content-type": "text/plain"}, b"User-agent: *\nDisallow: /private\n"),
        ROOT + "/": (200, {"content-type": "text/html"}, b'<p>TEST_Pr\xc3\xbcfb\xc3\xbcro Hauptuntersuchung</p><img src="/TEST_team.png">'),
        PHOTO: (200, {"content-type": "image/png"}, image_bytes()),
    }
    request = Mock(side_effect=lambda url, limit: routes[url])
    value = SiteReader(ROOT)
    monkeypatch.setattr(value, "_request", request)
    value.fetch_page(ROOT)
    return value, routes, request


def photo_payload():
    data = payload()
    data["company"]["name_src"] = ROOT + "/"
    data["locations"][0]["pti_src"] = ROOT + "/"
    data["company"].update(employees=4, employees_basis="team_photo_count",
                           employees_confidence="low", employees_src=PHOTO,
                           employees_note="TEST_four visible people; not the full workforce")
    data["locations"][0].update(lanes=2, lanes_basis="photo_estimate",
                                lanes_confidence="medium", lanes_src=PHOTO,
                                lanes_note="TEST_two visible gates at the seed address")
    return data


def test_resize_base64_source_and_tracking(reader):
    value, _, _ = reader
    blocks = value.view_image(PHOTO)
    assert blocks[0]["source"]["type"] == "base64"
    assert blocks[0]["source"]["media_type"] == "image/jpeg"
    with Image.open(BytesIO(base64.b64decode(blocks[0]["source"]["data"]))) as image:
        assert image.size == (1568, 784)
        assert image.format == "JPEG"
    assert PHOTO in blocks[1]["text"]
    assert ROOT + "/" in blocks[1]["text"]
    assert value.viewed_images == {PHOTO}


@pytest.mark.parametrize("format,mode", [("PNG", "RGBA"), ("GIF", "P"), ("WEBP", "RGB"), ("JPEG", "RGB")])
def test_supported_images_small_no_upscale(reader, format, mode):
    value, routes, _ = reader
    routes[PHOTO] = (200, {"content-type": "image/" + format.lower()}, image_bytes((20, 10), format, mode))
    with Image.open(BytesIO(base64.b64decode(value.view_image(PHOTO)[0]["source"]["data"]))) as image:
        assert image.size == (20, 10)
        assert image.mode == "RGB"


@pytest.mark.parametrize("url", [ROOT + "/TEST_unseen.png", "file:///TEST_photo.png", "https://other.example/TEST_photo.png"])
def test_only_discovered_images_before_network(reader, url):
    value, _, request = reader
    before = request.call_count
    with pytest.raises(WebError):
        value.view_image(url)
    assert request.call_count == before
    assert not value.viewed_images


def test_image_processing_never_opens_or_saves_files(reader, monkeypatch):
    value, _, _ = reader
    original_open, original_save = Image.open, Image.Image.save

    def open_memory(source, *args, **kwargs):
        assert isinstance(source, BytesIO)
        return original_open(source, *args, **kwargs)

    def save_memory(image, destination, *args, **kwargs):
        assert isinstance(destination, BytesIO)
        return original_save(image, destination, *args, **kwargs)

    monkeypatch.setattr(Image, "open", open_memory)
    monkeypatch.setattr(Image.Image, "save", save_memory)
    value.view_image(PHOTO)


def test_six_attempts_including_failures(reader):
    value, _, request = reader
    for _ in range(6):
        with pytest.raises(WebError, match="discovered"):
            value.view_image(ROOT + "/TEST_unseen.png")
    before = request.call_count
    with pytest.raises(WebError, match="Image limit"):
        value.view_image(PHOTO)
    assert request.call_count == before


def test_six_successes_then_no_network(reader):
    value, _, request = reader
    for _ in range(6):
        value.view_image(PHOTO)
    before = request.call_count
    with pytest.raises(WebError, match="Image limit"):
        value.view_image(PHOTO)
    assert request.call_count == before


@pytest.mark.parametrize("target", ["/private/TEST_photo.png", "https://other.example/TEST_photo.png", "http://127.0.0.1/TEST_photo.png"])
def test_image_redirect_rechecks_policy(reader, target):
    value, routes, request = reader
    routes[PHOTO] = (302, {"location": target}, b"")
    with pytest.raises(WebError):
        value.view_image(PHOTO)
    assert request.call_args.args[0] == PHOTO
    assert not value.viewed_images


@pytest.mark.parametrize("content_type,body", [("image/png", b"TEST_not_an_image"), ("image/svg+xml", b"TEST_svg"), ("text/html", b"TEST_html")])
def test_invalid_images_not_viewed(reader, content_type, body):
    value, routes, _ = reader
    routes[PHOTO] = (200, {"content-type": content_type}, body)
    with pytest.raises(WebError):
        value.view_image(PHOTO)
    assert not value.viewed_images


def test_decoded_pixel_limit(reader):
    value, routes, _ = reader
    routes[PHOTO] = (200, {"content-type": "image/png"}, image_bytes((5000, 4001)))
    with pytest.raises(WebError, match="pixel limit"):
        value.view_image(PHOTO)
    assert not value.viewed_images


def test_photo_requires_view_not_discovery_or_download(reader):
    value, _, _ = reader
    result = SiteResult.model_validate(photo_payload())
    value.fetch_image(PHOTO)
    with pytest.raises(ValueError, match="джерело"):
        validate_evidence(result, value, {"TEST_1"})
    value.view_image(PHOTO)
    assert validate_evidence(result, value, {"TEST_1"}) == []


@pytest.mark.parametrize("field,change", [
    ("employees_src", ROOT + "/"), ("employees_confidence", None),
    ("employees_note", "  "), ("employees_basis", "stated_number"),
])
def test_photo_evidence_cannot_use_page_or_omit_details(reader, field, change):
    value, _, _ = reader
    value.view_image(PHOTO)
    data = photo_payload()
    data["company"][field] = change
    with pytest.raises(ValueError):
        validate_evidence(SiteResult.model_validate(data), value, {"TEST_1"})


@pytest.mark.parametrize("field,change", [
    ("lanes_src", ROOT + "/"), ("lanes_confidence", None),
    ("lanes_note", "  "), ("lanes_basis", "stated_number"),
])
def test_lanes_photo_requires_viewed_source_and_details(reader, field, change):
    value, _, _ = reader
    value.view_image(PHOTO)
    data = photo_payload()
    data["locations"][0][field] = change
    with pytest.raises(ValueError):
        validate_evidence(SiteResult.model_validate(data), value, {"TEST_1"})


def test_photo_tool_result_replayed_and_estimates_in_rows(reader):
    value, _, _ = reader
    client = FakeClient([
        response([tool("view_image", {"url": PHOTO}, "TEST_photo")]),
        response([tool("submit_result", photo_payload())]),
    ])
    outcome = research_site(ROOT, SEEDS, client=client, reader=value)
    assert outcome.status == "ok"
    replay = client.calls[1]["messages"][2]["content"][0]
    assert replay["tool_use_id"] == "TEST_photo"
    assert replay["content"][0]["type"] == "image"
    assert replay["content"][1]["type"] == "text"
    row = station_rows(SEEDS, outcome, run_id="TEST_run", collected_at="TEST_date")[0]
    assert row["employees_basis"] == "team_photo_count"
    assert row["lanes_basis"] == "photo_estimate"
    assert row["employees_src"] == row["lanes_src"] == PHOTO
    assert row["employees_note"] and row["lanes_confidence"]
    definition = next(item for item in tools() if item["name"] == "view_image")
    assert definition["strict"]
    assert definition["input_schema"]["additionalProperties"] is False


def test_failed_photo_returns_tool_error(reader):
    value, _, _ = reader
    client = FakeClient([
        response([tool("view_image", {"url": ROOT + "/TEST_unseen.png"})]),
        response([tool("submit_result", photo_payload())]),
    ])
    outcome = research_site(ROOT, SEEDS, client=client, reader=value, max_turns=2)
    assert client.calls[1]["messages"][2]["content"][0]["is_error"]
    assert outcome.result is None
