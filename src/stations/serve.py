"""Локальний сервер для site/ і даних; слухає лише loopback."""

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[2]


class Handler(SimpleHTTPRequestHandler):
    """Віддає site/, а з data/ лише stations.csv і photos/."""

    data_dir = ROOT / "data"

    def translate_path(self, path: str) -> str:
        url = unquote(urlsplit(path).path)
        if not url.startswith("/data/"):
            return super().translate_path(path)
        target = (self.data_dir / url.removeprefix("/data/")).resolve()
        allowed = target == (self.data_dir / "stations.csv").resolve() or (self.data_dir / "photos").resolve() in target.parents
        return str(target) if allowed else str(self.data_dir / "_forbidden")

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, format: str, *args) -> None:
        pass


def make_server(port: int, site_dir: Path = ROOT / "site", data_dir: Path = ROOT / "data") -> ThreadingHTTPServer:
    handler = type("SiteHandler", (Handler,), {"data_dir": data_dir})
    return ThreadingHTTPServer(("127.0.0.1", port), partial(handler, directory=str(site_dir)))


def serve(port: int, data_dir: Path = ROOT / "data") -> None:
    with make_server(port, data_dir=data_dir) as server:
        print(f"http://127.0.0.1:{port}/  (Ctrl+C to stop)")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("Stopped.")
