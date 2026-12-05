"""In-memory, site-scoped HTTP reader; website content is untrusted data.

Use ``reader = SiteReader(site_url)`` then ``reader.fetch_page(url)``. Pages are
JSON-ready dictionaries containing text, links and image URL/alt/context records.
``view_image(url)`` returns an in-memory resized image and its source as API blocks.
``fetched_text`` and ``quote_found`` support citation checks without disk storage.
Network, policy and limit failures raise ``WebError``. Calls are synchronous.
"""

import base64
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import http.client
from io import BytesIO
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
import unicodedata
import urllib.error
import urllib.request
import zlib
from urllib.parse import quote, unquote, urlencode, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

from bs4 import BeautifulSoup
from PIL import Image, ImageOps, UnidentifiedImageError

USER_AGENT = "StationResearchBot/1.0"
ARCHIVE_HOST = "web.archive.org"
# Wayback asks for ~24 requests per minute; other hosts get one per second.
_INTERVAL = {ARCHIVE_HOST: 2.5}
_ARCHIVED = re.compile(r"/web/\d{14}[a-z_]*/(.+)")
# Files and feeds are not pages worth reading for facts.
_SKIP_CRAWL = re.compile(r"\.(?:pdf|jpe?g|png|gif|webp|svg|zip|docx?|xlsx?|mp4|mp3)$|/(?:feed|wp-json|wp-admin)/?", re.IGNORECASE)
# Words that point at a fact of the PDF table; the agent gets every hit with its page URL.
KEYWORDS = {
    "lanes": r"spurig|prüfgasse|prüfstraße|prüfbahn|prüfspur|prüfhalle|prüfplätze|prüflinie",
    "gga": r"gerichtsgutacht|gerichtlich (?:bestellt|vereidigt)|gerichtssachverst|unfallrekonstruktion|unfallanalyse|forensi",
    "sga": r"schadens?gutachten|unfallgutachten|wertgutachten|fahrzeugbewertung|kaskogutachten|haftpflichtgutachten",
    "pti": r"hauptuntersuchung|\bhu\b|abgasuntersuchung",
    "employees": r"\d+\s*(?:mitarbeiter|beschäftigte|kollegen|köpfe)|unser team|geschäftsführ|inhaber|vertretungsberechtigt",
    "locations": r"standort|niederlassung|filiale|zweigstelle|prüfstelle in",
    "register": r"\bhrb\b|\bhra\b|handelsregister|registergericht",
}
_NOT_EVIDENCE = re.compile(r"agb|datenschutz|privacy|cookie|/blog/|/en/", re.IGNORECASE)
_HOST_LOCK = threading.Lock()
_HOST_REQUESTS: dict[str, tuple[threading.Lock, float]] = {}
_REDIRECTS = {301, 302, 303, 307, 308}
_LINK_PRIORITIES = (
    re.compile(r"impressum|kontakt|anbieterkennzeichnung|contact"),
    re.compile(r"standort|filial|niederlassung|pr[uü](?:e)?fstell|location"),
    re.compile(r"leistung|service|angebot"),
    re.compile(r"team|(?:u|ue|ü)ber[\W_]*uns|mitarbeiter|belegschaft|unternehmen"),
)


@dataclass
class Photo:
    """Фото, яке бачив агент; код зберігає кожне (розділ 5.6)."""

    photo_id: str
    source: str
    jpeg: bytes
    src_url: str
    location_id: str = ""
    attribution: str = ""
    captured: str = ""
    retrieved_at: str = ""


def to_jpeg(body: bytes) -> bytes:
    """Зменшити зображення до 1568 px на сторону й перекодувати в JPEG."""
    try:
        with Image.open(BytesIO(body)) as original:
            if original.width * original.height > 20_000_000:
                raise WebError("Image exceeds pixel limit")
            image = ImageOps.exif_transpose(original)
            image.thumbnail((1568, 1568), Image.Resampling.LANCZOS)
            output = BytesIO()
            image.convert("RGB").save(output, format="JPEG", quality=85)
            return output.getvalue()
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
        raise WebError("Image could not be decoded") from exc


def image_blocks(jpeg: bytes, caption: str) -> list[dict]:
    """JPEG як image-блок tool_result плюс підпис."""
    return [
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                     "data": base64.standard_b64encode(jpeg).decode("ascii")}},
        {"type": "text", "text": caption},
    ]


class WebError(ValueError):
    """A request was blocked, failed or exceeded a configured limit."""


def _pace(host: str) -> None:
    with _HOST_LOCK:
        lock, _ = _HOST_REQUESTS.setdefault(host, (threading.Lock(), 0.0))
    with lock:
        previous = _HOST_REQUESTS[host][1]
        time.sleep(max(0.0, _INTERVAL.get(host, 1.0) - (time.monotonic() - previous)))
        _HOST_REQUESTS[host] = (lock, time.monotonic())


BUSY_WAIT = 15


def when_not_busy(call):
    """Run call; on 502/503/504 (a public server "at capacity") wait and try again, at most 3 times."""
    for attempt in range(3):
        try:
            return call()
        except urllib.error.HTTPError as error:
            if error.code not in {502, 503, 504} or attempt == 2:
                raise
            time.sleep(BUSY_WAIT)


def _gunzip(body: bytes, limit: int) -> bytes:
    """Decompress gzip, refusing output above ``limit`` bytes."""
    output = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(body, limit + 1)
    if len(output) > limit:
        raise WebError("Response exceeds byte limit")
    return output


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


# Typographic quotes and every dash or hyphen variant compare equal to ASCII; soft hyphens vanish.
_QUOTE_MAP = str.maketrans({"“": '"', "”": '"', "„": '"', "‘": "'", "’": "'", "–": "-", "—": "-",
                            "‐": "-", "‑": "-", "‒": "-", "−": "-", "­": None})


def _normalize_text(text: str) -> str:
    # Soft hyphens vanish and dashes become "-", so a retyped quote still matches the page.
    text = unicodedata.normalize("NFKC", text).translate(_QUOTE_MAP)
    return " ".join(text.casefold().split())


def _link_priority(url: str, label: str) -> int:
    """Rank German research links by label and decoded path, preserving ties."""
    text = _normalize_text(unquote(urlsplit(url).path) + " " + label)
    return next((rank for rank, pattern in enumerate(_LINK_PRIORITIES) if pattern.search(text)), len(_LINK_PRIORITIES))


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
        archive: str = "",
    ) -> None:
        """``archive`` is a Wayback timestamp: pages are then read from that snapshot, same domain only."""
        if min(max_pages, max_text_length, max_page_bytes, max_image_bytes, timeout) <= 0:
            raise ValueError("Reader limits must be positive")
        if max_redirects < 0 or not 0 <= max_images <= 6:
            raise ValueError("Redirect limit cannot be negative; image limit must be 0–6")
        # The bare domain is the root, so a www -> bare-domain redirect stays on the operator's site.
        self.root_host = self._host(site_url).removeprefix("www.")
        self.site_url = self._url(site_url)
        self.max_pages = max_pages
        self.max_text_length = max_text_length
        self.max_page_bytes = max_page_bytes
        self.max_image_bytes = max_image_bytes
        self.timeout = timeout
        self.max_redirects = max_redirects
        self.archive = archive
        self.fetched_text: dict[str, str] = {}
        self.discovered_images: dict[str, str] = {}
        self.viewed_images: set[str] = set()
        self.photos: list[Photo] = []
        self.max_images = max_images
        self._images = 0
        self._pages = 0
        self._page_cache: dict[str, dict] = {}
        self.image_hosts: set[str] = set()
        self.unread: dict[str, str] = {}
        self._robots: dict[str, RobotFileParser | str] = {}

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

    def _url(self, url: str, image: bool = False) -> str:
        """Normalise a URL of this site; an image may also come from a host the site's pages embed (CDN)."""
        host = self._host(url)
        if image and host in self.image_hosts:
            pass
        elif host != self.root_host and not host.endswith("." + self.root_host):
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
            encoding = headers.get("content-encoding", "identity").lower()
            # Wayback replays the stored bytes, gzip included, whatever Accept-Encoding says.
            gzipped = encoding == "gzip" and host == ARCHIVE_HOST
            if encoding != "identity" and not gzipped:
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
            return response.status, headers, _gunzip(bytes(body), limit) if gzipped else bytes(body)
        except (OSError, ValueError, http.client.HTTPException, zlib.error) as exc:
            if isinstance(exc, WebError):
                raise
            raise WebError(f"HTTP request failed: {exc}") from exc
        finally:
            if response is not None:
                response.close()
            if connection is not None:
                connection.close()

    def _allowed(self, url: str, image: bool = False) -> None:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            # Any failure is remembered: the site stays unread, reported with its real cause.
            self._robots[origin] = "robots.txt unavailable (request failed)"
            try:
                _, status, headers, body = self._download(origin + "/robots.txt", 256_000, robots=False, image=image)
            except WebError as error:
                self._robots[origin] = f"robots.txt unavailable, site not read: {error}"
                raise WebError(self._robots[origin]) from None
            parser = RobotFileParser()
            # An image host (CDN) answering 4xx has no rules (RFC 9309, 2.3.1.3); pages keep the stricter 404-only rule.
            if status == 404 or (image and 400 <= status < 500 and status != 429):
                parser.parse(["User-agent: *", "Disallow:"])
            # Some servers (e.g. Joomla's robots.txt.dist) send a valid file as octet-stream; HTML stays rejected.
            elif status == 200 and headers.get("content-type", "").split(";")[0].strip().lower() in {"text/plain", "application/octet-stream"}:
                parser.parse(body.decode("utf-8-sig", errors="replace").splitlines())
            else:
                self._robots[origin] = f"robots.txt unavailable or denied (HTTP {status})"
                raise WebError(self._robots[origin])
            self._robots[origin] = parser
        parser = self._robots[origin]
        if isinstance(parser, str):
            raise WebError(parser)
        if not parser.can_fetch(USER_AGENT, url):
            raise WebError("Request denied by robots.txt")

    def _download(self, url: str, limit: int, *, robots: bool = True, image: bool = False) -> tuple[str, int, dict[str, str], bytes]:
        """Return (original-site URL, status, headers, body); archive mode requests the snapshot instead."""
        url = self._url(url, image)
        target = f"https://{ARCHIVE_HOST}/web/{self.archive}id_/{url}" if self.archive else url
        for hop in range(self.max_redirects + 1):
            if robots and not self.archive:
                self._allowed(url, image)
            status, headers, body = self._request(target, limit)
            if status not in _REDIRECTS:
                return url, status, headers, body
            if hop == self.max_redirects or not headers.get("location"):
                raise WebError("Redirect limit exceeded or missing Location")
            target = urljoin(target, headers["location"])
            url = self._url(self._original(target) if self.archive else target, image)
            if not self.archive:
                target = url
        raise WebError("Redirect limit exceeded")

    @staticmethod
    def _original(archived: str) -> str:
        """Original URL inside a Wayback redirect; anything else leaves the archive and is refused."""
        parts = urlsplit(archived)
        match = _ARCHIVED.fullmatch(parts.path)
        if parts.hostname != ARCHIVE_HOST or not match:
            raise WebError("Archive redirected outside web.archive.org")
        return match.group(1) + (f"?{parts.query}" if parts.query else "")

    def _image_url(self, base: str, value: str) -> str | None:
        """An image of this site or of a public host the page embeds it from (e.g. a website builder's CDN)."""
        found = self._discovered_url(base, value)
        if found or urlsplit(urljoin(base, value)).scheme != "https":
            return found
        try:
            self.image_hosts.add(self._host(urljoin(base, value)))
            return self._url(urljoin(base, value), image=True)
        except WebError:
            return None

    def _discovered_url(self, base: str, value: str) -> str | None:
        try:
            return self._url(urljoin(base, value))
        except WebError:
            return None

    def fetch_page(self, url: str) -> dict:
        """Return a fresh page copy; only uncached attempts use network/page budget."""
        url = self._url(url)
        if url in self._page_cache:
            return deepcopy(self._page_cache[url])
        if self._pages >= self.max_pages:
            raise WebError("Page limit exceeded")
        self._pages += 1
        return deepcopy(self._load(url))

    def crawl(self, max_pages: int) -> list[str]:
        """Read the site breadth-first from its start page, outside the agent's page budget.

        Pages land in the same cache, so the agent re-reads them for free and quotes verify against them.
        Returns the URLs read; unreadable pages and non-HTML links are skipped.
        """
        queue, later, seen, read, texts = [self.site_url], [], {self.site_url}, [], set()
        while queue and len(read) < max_pages:
            url = queue.pop(0)
            if url.rstrip("/") in {u.rstrip("/") for u in read}:
                continue
            try:
                page = self._page_cache.get(url) or self._load(url)
            except WebError as error:
                self.unread[url] = str(error)[:120]
                continue
            # The same page under another URL (trailing slash, www, redirect) is read once.
            if page["text"] in texts:
                continue
            texts.add(page["text"])
            read.append(page["url"])
            for link in page["links"]:
                if link not in seen and _SKIP_CRAWL.search(urlsplit(link).path):
                    seen.add(link)
                    self.unread[link] = "file, not a page (not read)"
                elif link not in seen:
                    seen.add(link)
                    (later if _NOT_EVIDENCE.search(urlsplit(link).path) else queue).append(link)
            if not queue:
                queue, later = later, []
        return read

    def _load(self, url: str) -> dict:
        final, status, headers, body = self._download(url, self.max_page_bytes)
        if status != 200:
            raise WebError(f"Page returned HTTP {status}")
        if headers.get("content-type", "").split(";")[0].strip().lower() not in {"text/html", "application/xhtml+xml"}:
            raise WebError("Response is not HTML")
        soup = BeautifulSoup(body, "html.parser")
        priorities = {}
        for tag in soup.find_all("a", href=True):
            found = self._discovered_url(final, tag["href"])
            if found:
                priority = _link_priority(found, tag.get_text(" ", strip=True))
                priorities[found] = min(priorities.get(found, priority), priority)
        links = sorted(priorities, key=priorities.get)[:200]
        images = []
        for tag in soup.find_all("img", src=True):
            image_url = self._image_url(final, tag["src"])
            if image_url and len(images) < 100:
                images.append({"url": image_url, "alt": tag.get("alt", "")[:500], "context": tag.parent.get_text(" ", strip=True)[:500]})
        for tag in soup(["script", "style", "nav", "header", "footer", "noscript", "template"]):
            tag.decompose()
        text = " ".join(soup.get_text(" ", strip=True).split())[:self.max_text_length]
        self.fetched_text[url] = self.fetched_text[final] = text
        for image in images:
            self.discovered_images[image["url"]] = final
        page = {"url": final, "text": text, "links": links, "images": images}
        self._page_cache[url] = self._page_cache[final] = page
        return page

    def fetch_image(self, url: str) -> bytes:
        """Fetch discovered image bytes under the same URL, DNS and robots rules."""
        url = self._url(url, image=True)
        if url not in self.discovered_images:
            raise WebError("Image was not discovered on a fetched page")
        _, status, headers, body = self._download(url, self.max_image_bytes, image=True)
        media_type = headers.get("content-type", "").split(";")[0].strip().lower()
        if status != 200 or media_type not in {"image/jpeg", "image/png", "image/gif", "image/webp", "image/avif"}:
            raise WebError("Response is not a supported image")
        return body

    def view_image(self, url: str) -> list[dict]:
        """Return a JPEG (at most 1568 px per side), counting every viewing attempt."""
        if self._images >= self.max_images:
            raise WebError("Image limit exceeded")
        self._images += 1
        url = self._url(url, image=True)
        body = self.fetch_image(url)
        jpeg = to_jpeg(body)
        photo = self.add_photo("web", jpeg, url)
        caption = f"photo_id: {photo.photo_id}\nImage source: {url}\nDiscovered on: {self.discovered_images[url]}"
        return image_blocks(jpeg, caption)

    def add_photo(self, source: str, jpeg: bytes, src_url: str, **extra) -> Photo:
        """Запам'ятати переглянуте фото; id короткий і унікальний у межах сайту."""
        photo = Photo(f"{source}{sum(p.source == source for p in self.photos) + 1}", source, jpeg, src_url,
                      retrieved_at=datetime.now(UTC).isoformat(), **extra)
        self.photos.append(photo)
        self.viewed_images.add(src_url)
        return photo

    def quote_found(self, url: str, quote_text: str) -> bool:
        """Match a nonempty quote only against text actually returned for this URL."""
        text = self.fetched_text.get(self._url(url))
        quote_text = _normalize_text(quote_text)
        return text is not None and bool(quote_text) and quote_text in _normalize_text(text)


def latest_snapshot(website: str, *, max_age_days: int = 3 * 365, fetch=None) -> str:
    """Newest Wayback timestamp of the start page with HTTP 200 and HTML, or "" if none or too old."""
    query = urlencode({"url": urlsplit(website).hostname + "/", "output": "json", "limit": "-1", "fl": "timestamp",
                       "filter": ["statuscode:200", "mimetype:text/html"]}, doseq=True)
    _pace(ARCHIVE_HOST)
    try:
        rows = json.loads((fetch or _get)(f"https://{ARCHIVE_HOST}/cdx/search/cdx?{query}") or "[]")
    except (OSError, ValueError):
        return ""
    stamp = rows[-1][0] if len(rows) > 1 else ""
    if not stamp or datetime.strptime(stamp[:8], "%Y%m%d").replace(tzinfo=UTC) < datetime.now(UTC) - timedelta(days=max_age_days):
        return ""
    return stamp


def _get(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8")


def keyword_hits(pages: dict[str, str], per_field: int = 8, width: int = 160) -> dict[str, list[dict]]:
    """Where each fact of the PDF table is mentioned: up to ``per_field`` hits with URL and a short snippet.

    Text repeated on many pages (menu, footer, reviews) is skipped by keeping each snippet once;
    AGB, privacy, blog and English copies are not searched.
    """
    hits: dict[str, list[dict]] = {field: [] for field in KEYWORDS}
    seen: set[str] = set()
    normalized = [_normalize_text(text) for text in pages.values()]
    # Text found on several pages is a menu, footer or review block, not a fact of one page.
    shared = max(2, len(pages) // 3)
    for url, text in pages.items():
        if _NOT_EVIDENCE.search(urlsplit(url).path):
            continue
        for field, pattern in KEYWORDS.items():
            for found in re.finditer(pattern, text, re.IGNORECASE):
                start = max(0, found.start() - width // 2)
                snippet = text[start:start + width]
                key = _normalize_text(text[max(0, found.start() - 30):found.end() + 30])
                if key in seen or len(hits[field]) >= per_field:
                    continue
                if sum(key in other for other in normalized) > shared:
                    seen.add(key)
                    continue
                seen.add(key)
                hits[field].append({"url": url, "snippet": snippet})
                break
    return {field: found for field, found in hits.items() if found}
