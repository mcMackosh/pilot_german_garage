"""In-memory, site-scoped HTTP reader; website content is untrusted data.

Use ``reader = SiteReader(site_url)`` then ``reader.fetch_page(url)``. Pages are
JSON-ready dictionaries containing text, links and image URL/alt/context records.
``view_image(url)`` returns an in-memory resized image and its source as API blocks.
``fetched_text`` and ``quote_found`` support citation checks without disk storage.
Network, policy and limit failures raise ``WebError``. Calls are synchronous.
"""

import base64
import http.client
from io import BytesIO
import ipaddress
import re
import socket
import ssl
import threading
import time
import unicodedata
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

from bs4 import BeautifulSoup
from PIL import Image, ImageOps, UnidentifiedImageError

USER_AGENT = "StationResearchBot/1.0"
_HOST_LOCK = threading.Lock()
_HOST_REQUESTS: dict[str, tuple[threading.Lock, float]] = {}
_REDIRECTS = {301, 302, 303, 307, 308}


class WebError(ValueError):
    """A request was blocked, failed or exceeded a configured limit."""


def _pace(host: str) -> None:
    with _HOST_LOCK:
        lock, _ = _HOST_REQUESTS.setdefault(host, (threading.Lock(), 0.0))
    with lock:
        previous = _HOST_REQUESTS[host][1]
        time.sleep(max(0.0, 1.0 - (time.monotonic() - previous)))
        _HOST_REQUESTS[host] = (lock, time.monotonic())


def _connect(address: tuple, timeout: float) -> socket.socket:
    """Connect to a previously validated numeric sockaddr, without another lookup."""
    family, socktype, protocol, _, sockaddr = address
    sock = socket.socket(family, socktype, protocol)
    try:
        sock.settimeout(timeout)
        sock.connect(sockaddr)
    except OSError:
        sock.close()
        raise
    return sock


def _public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return ip.is_global and not ip.is_multicast


def _normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).translate(str.maketrans("“”„‘’", '\"\"\"\'\''))
    return " ".join(text.casefold().split())


class SiteReader:
    """Read only the exact starting hostname and its subdomains, not its parent.

    Each HTTP hop resolves and validates *all* DNS answers, then connects to one
    numeric address. HTTPS retains the original hostname for SNI/certificate
    verification. No environment proxies, cookies, credentials or retries are used.
    The timeout bounds connection and streamed body I/O; OS DNS lookup time is
    controlled by the system resolver, not Python's socket timeout.
    """

    def __init__(
        self,
        site_url: str,
        *,
        max_pages: int = 30,
        max_text_length: int = 30_000,
        max_page_bytes: int = 2_000_000,
        max_image_bytes: int = 5_000_000,
        max_images: int = 6,
        timeout: float = 15,
        max_redirects: int = 5,
    ) -> None:
        if min(max_pages, max_text_length, max_page_bytes, max_image_bytes, timeout) <= 0:
            raise ValueError("Reader limits must be positive")
        if max_redirects < 0 or not 0 <= max_images <= 6:
            raise ValueError("Redirect limit cannot be negative; image limit must be 0–6")
        self.root_host = self._host(site_url)
        self.site_url = self._url(site_url)
        self.max_pages = max_pages
        self.max_text_length = max_text_length
        self.max_page_bytes = max_page_bytes
        self.max_image_bytes = max_image_bytes
        self.timeout = timeout
        self.max_redirects = max_redirects
        self.fetched_text: dict[str, str] = {}
        self.discovered_images: dict[str, str] = {}
        self.viewed_images: set[str] = set()
        self.max_images = max_images
        self._images = 0
        self._pages = 0
        self._robots: dict[str, RobotFileParser | None] = {}

    @staticmethod
    def _host(url: str) -> str:
        try:
            parts = urlsplit(url)
            host = (parts.hostname or "").encode("idna").decode("ascii").lower().rstrip(".")
            port = parts.port
        except (ValueError, UnicodeError) as exc:
            raise WebError("Invalid URL") from exc
        if (
            parts.scheme not in {"http", "https"}
            or not host
            or parts.username is not None
            or parts.password is not None
            or port not in {None, 80 if parts.scheme == "http" else 443}
            or any(character.isspace() or ord(character) < 32 for character in url)
            or "\\" in url
        ):
            raise WebError("Only credential-free HTTP(S) URLs on standard ports are allowed")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*", host):
                raise WebError("Invalid hostname")
        else:
            if not _public(host):
                raise WebError("Non-public IP address")
        return host

    def _url(self, url: str) -> str:
        host = self._host(url)
        if host != self.root_host and not host.endswith("." + self.root_host):
            raise WebError("URL is outside the starting hostname and its subdomains")
        parts = urlsplit(url)
        authority = f"[{host}]" if ":" in host else host
        return urlunsplit((parts.scheme, authority, quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~"), quote(parts.query, safe="%/:?@!$&'()*+,;=-._~"), ""))

    def _request(self, url: str, limit: int) -> tuple[int, dict[str, str], bytes]:
        parts = urlsplit(url)
        host = parts.hostname
        port = 443 if parts.scheme == "https" else 80
        connection = None
        response = None
        try:
            addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            if not addresses or any(not _public(item[4][0]) for item in addresses):
                raise WebError("DNS returned a non-public address")
            _pace(host)
            deadline = time.monotonic() + self.timeout
            if parts.scheme == "https":
                connection = http.client.HTTPSConnection(host, port, timeout=self.timeout, context=ssl.create_default_context())
            else:
                connection = http.client.HTTPConnection(host, port, timeout=self.timeout)
            # The standard HTTPS implementation still uses connection.host for SNI.
            connection._create_connection = lambda address, timeout, source_address=None: _connect(addresses[0], timeout)
            target = urlunsplit(("", "", parts.path, parts.query, ""))
            connection.request("GET", target, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"})
            transport_socket = connection.sock
            transport_socket.settimeout(max(0.001, deadline - time.monotonic()))
            response = connection.getresponse()
            headers = {key.lower(): value for key, value in response.getheaders()}
            if response.status in _REDIRECTS or response.status != 200:
                return response.status, headers, b""
            if headers.get("content-encoding", "identity").lower() != "identity":
                raise WebError("Compressed responses are not accepted")
            if "content-length" in headers and int(headers["content-length"]) > limit:
                raise WebError("Response exceeds byte limit")
            body = bytearray()
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise WebError("Response timed out")
                transport_socket.settimeout(remaining)
                chunk = response.read1(min(65_536, limit + 1 - len(body)))
                if not chunk:
                    break
                body.extend(chunk)
                if len(body) > limit:
                    raise WebError("Response exceeds byte limit")
            return response.status, headers, bytes(body)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            if isinstance(exc, WebError):
                raise
            raise WebError(f"HTTP request failed: {exc}") from exc
        finally:
            if response is not None:
                response.close()
            if connection is not None:
                connection.close()

    def _allowed(self, url: str) -> None:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            self._robots[origin] = None  # Any failure remains denied in memory.
            _, status, headers, body = self._download(origin + "/robots.txt", 256_000, robots=False)
            parser = RobotFileParser()
            if status == 404:
                parser.parse(["User-agent: *", "Disallow:"])
            elif status == 200 and headers.get("content-type", "").split(";")[0].strip().lower() == "text/plain":
                parser.parse(body.decode("utf-8-sig", errors="replace").splitlines())
            else:
                raise WebError(f"robots.txt unavailable or denied (HTTP {status})")
            self._robots[origin] = parser
        parser = self._robots[origin]
        if parser is None or not parser.can_fetch(USER_AGENT, url):
            raise WebError("Request denied by robots.txt")

    def _download(self, url: str, limit: int, *, robots: bool = True) -> tuple[str, int, dict[str, str], bytes]:
        for hop in range(self.max_redirects + 1):
            url = self._url(url)
            if robots:
                self._allowed(url)
            status, headers, body = self._request(url, limit)
            if status not in _REDIRECTS:
                return url, status, headers, body
            if hop == self.max_redirects or not headers.get("location"):
                raise WebError("Redirect limit exceeded or missing Location")
            url = urljoin(url, headers["location"])
        raise WebError("Redirect limit exceeded")

    def _discovered_url(self, base: str, value: str) -> str | None:
        try:
            return self._url(urljoin(base, value))
        except WebError:
            return None

    def fetch_page(self, url: str) -> dict:
        """Fetch one HTML page, counting attempts against the page budget."""
        url = self._url(url)
        if self._pages >= self.max_pages:
            raise WebError("Page limit exceeded")
        self._pages += 1
        final, status, headers, body = self._download(url, self.max_page_bytes)
        if status != 200:
            raise WebError(f"Page returned HTTP {status}")
        if headers.get("content-type", "").split(";")[0].strip().lower() not in {"text/html", "application/xhtml+xml"}:
            raise WebError("Response is not HTML")
        soup = BeautifulSoup(body, "html.parser")
        links = list(dict.fromkeys(
            found for tag in soup.find_all("a", href=True)
            if (found := self._discovered_url(final, tag["href"]))
        ))[:200]
        images = []
        for tag in soup.find_all("img", src=True):
            image_url = self._discovered_url(final, tag["src"])
            if image_url and len(images) < 100:
                images.append({"url": image_url, "alt": tag.get("alt", "")[:500], "context": tag.parent.get_text(" ", strip=True)[:500]})
        for tag in soup(["script", "style", "nav", "header", "footer", "noscript", "template"]):
            tag.decompose()
        text = " ".join(soup.get_text(" ", strip=True).split())[:self.max_text_length]
        self.fetched_text[url] = self.fetched_text[final] = text
        for image in images:
            self.discovered_images[image["url"]] = final
        return {"url": final, "text": text, "links": links, "images": images}

    def fetch_image(self, url: str) -> bytes:
        """Fetch discovered image bytes under the same URL, DNS and robots rules."""
        url = self._url(url)
        if url not in self.discovered_images:
            raise WebError("Image was not discovered on a fetched page")
        _, status, headers, body = self._download(url, self.max_image_bytes)
        media_type = headers.get("content-type", "").split(";")[0].strip().lower()
        if status != 200 or media_type not in {"image/jpeg", "image/png", "image/gif", "image/webp"}:
            raise WebError("Response is not a supported image")
        return body

    def view_image(self, url: str) -> list[dict]:
        """Return a JPEG (at most 1568 px per side), counting every viewing attempt."""
        if self._images >= self.max_images:
            raise WebError("Image limit exceeded")
        self._images += 1
        url = self._url(url)
        body = self.fetch_image(url)
        try:
            with Image.open(BytesIO(body)) as original:
                if original.width * original.height > 20_000_000:
                    raise WebError("Image exceeds pixel limit")
                image = ImageOps.exif_transpose(original)
                image.thumbnail((1568, 1568), Image.Resampling.LANCZOS)
                output = BytesIO()
                image.convert("RGB").save(output, format="JPEG", quality=85)
        except (OSError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
            raise WebError("Image could not be decoded") from exc
        self.viewed_images.add(url)
        return [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                         "data": base64.standard_b64encode(output.getvalue()).decode("ascii")}},
            {"type": "text", "text": f"Image source: {url}\nDiscovered on: {self.discovered_images[url]}"},
        ]

    def quote_found(self, url: str, quote_text: str) -> bool:
        """Match a nonempty quote only against text actually returned for this URL."""
        text = self.fetched_text.get(self._url(url))
        quote_text = _normalize_text(quote_text)
        return text is not None and bool(quote_text) and quote_text in _normalize_text(text)
