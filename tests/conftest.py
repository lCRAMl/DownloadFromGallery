import io
import json
import os
import urllib.request
import random
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

# Qt-Tests ohne sichtbares Fenster. Muss vor dem ersten Qt-Import gesetzt sein.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def make_jpeg(seed: int, size: int = 48) -> bytes:
    """Ein echtes JPEG mit Rauschen – groß genug (> 1 KB) für den Skip-Check."""
    from PIL import Image

    rnd = random.Random(seed)
    img = Image.frombytes("RGB", (size, size), bytes(rnd.getrandbits(8) for _ in range(size * size * 3)))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


@dataclass
class FakeGallery:
    """Eine kleine Coppermine-Gallery unter /gallery/.

    index.php → Kategorie "Cat One" → Album 1 ("Album One") mit den Bildern
    pids, dazu die Alben aus extra_albums (id → pids, Name "Album <id>").
    images: Verhalten je pid – "ok", "404", "html", "slow", "503-once".
    """
    pids: list[int] = field(default_factory=lambda: [1, 2, 3, 4, 5, 6])
    extra_albums: dict[int, list[int]] = field(default_factory=dict)
    per_page: int = 4
    images: dict[int, str] = field(default_factory=dict)
    resolve_delay: float = 0.0
    image_delay: float = 0.0
    # Bilder nur mit dem Cookie, das der nachgebaute FlareSolverr (POST /v1)
    # ausgibt – wie Cloudflare mit cf_clearance
    images_need_cookie: bool = False
    # Anmeldung: login_users = {benutzer: passwort}. login_required: ohne
    # Anmeldung leitet jede PHP-Seite auf login.php um (Gallery nur für Mitglieder).
    login_users: dict[str, str] = field(default_factory=dict)
    login_required: bool = False
    # Theme wie morena-baccarin.org: <input type="submit"> auskommentiert,
    # abgeschickt wird mit <button name="submitted" value="OK">
    login_button_theme: bool = False
    requests: Counter = field(default_factory=Counter)
    base_url: str = ""

    def image_bytes(self, pid: int) -> bytes:
        return make_jpeg(pid)

    @property
    def album_url(self) -> str:
        return f"{self.base_url}/gallery/thumbnails.php?album=1"

    @property
    def index_url(self) -> str:
        return f"{self.base_url}/gallery/index.php"


def _handler_for(site: FakeGallery):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):   # still
            pass

        def _send(self, status: int, body: bytes, ctype: str = "text/html; charset=utf-8") -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_HEAD(self):
            self.do_GET(head=True)

        def _logged_in(self) -> bool:
            return "cpg_member=1" in (self.headers.get("Cookie") or "")

        def _login_form(self, error: str = "") -> bytes:
            if site.login_button_theme:
                submit = ('<!--<input name="submitted" type="submit" class="button" value="Login" />-->'
                          '<button type="submit" class="button" name="submitted" value="OK">OK</button>')
            else:
                submit = '<input name="submitted" type="submit" value="Anmeldung (Login)">'
            return (
                f"<p>{error}</p>"
                '<form action="login.php?referer=index.php" method="post" name="loginbox">'
                '<input type="text" name="username"><input type="password" name="password">'
                '<input name="remember_me" type="checkbox" value="1">'
                '<input type="hidden" name="form_token" value="tok123">'
                f"{submit}</form>"
            ).encode()

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if urlparse(self.path).path.endswith("/login.php"):
                return self._post_login(body)
            self._post_flaresolverr(body)

        def _post_login(self, body: bytes) -> None:
            form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
            site.requests["POST login.php"] += 1
            site.last_login_form = form
            if "submitted" not in form:
                # Wie Coppermine: ohne den Knopf ist nichts abgeschickt – Formular noch einmal
                return self._send(200, self._login_form())
            ok = (site.login_users.get(form.get("username")) == form.get("password")
                  and form.get("form_token") == "tok123")
            if not ok:
                return self._send(200, self._login_form("*** Anmeldung nicht möglich. Versuche es nochmal ***"))
            page = b'Willkommen! <a href="logout.php">Abmelden</a>'
            self.send_response(200)
            self.send_header("Set-Cookie", "cpg_member=1; Path=/")
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

        def _post_flaresolverr(self, body: bytes) -> None:
            """Nachgebauter FlareSolverr: holt die Seite und gibt ein Cookie aus."""
            payload = json.loads(body)
            site.requests["POST " + payload["cmd"]] += 1
            answer: dict = {"status": "ok", "session": "s1"}
            if payload["cmd"] == "request.get":
                with urllib.request.urlopen(payload["url"]) as page:
                    html = page.read().decode()
                answer["solution"] = {
                    "url": payload["url"], "status": 200, "response": html, "headers": {},
                    "userAgent": "Mozilla/5.0 (Windows NT 10.0) Chrome/153.0.0.0 Safari/537.36",
                    "cookies": [{"name": "cf_clearance", "value": "ok", "domain": "127.0.0.1", "path": "/"}],
                }
            self._send(200, json.dumps(answer).encode(), "application/json")

        def do_GET(self, head: bool = False):
            url = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            site.requests[self.path] += 1
            path = url.path

            if path == "/gallery/login.php":
                return self._send(200, self._login_form())
            if site.login_required and path.endswith(".php") and not self._logged_in():
                self.send_response(302)
                self.send_header("Location", f"/gallery/login.php?referer={path.rsplit('/', 1)[1]}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return None

            if path == "/gallery/index.php" and "cat" not in q:
                return self._send(200, b'<span class="catlink"><a href="index.php?cat=1">Cat One</a></span>')
            if path == "/gallery/index.php":
                names = {1: "Album One", **{a: f"Album {a}" for a in site.extra_albums}}
                rows = "".join(
                    f'<tr><td class="tableh2"><span class="alblink">'
                    f'<a href="thumbnails.php?album={a}">{name}</a></span></td></tr>'
                    for a, name in names.items()
                )
                return self._send(200, f"<table>{rows}</table>".encode())
            if path == "/gallery/thumbnails.php":
                album = int(q.get("album", 1))
                pids = site.pids if album == 1 else site.extra_albums.get(album, [])
                page = int(q.get("page", 1))
                pages = max(1, -(-len(pids) // site.per_page))
                chunk = pids[(page - 1) * site.per_page: page * site.per_page]
                cells = "".join(
                    f'<td class="thumbnails"><a href="displayimage.php?pid={p}">'
                    f'<img src="albums/a/thumb_{p}.jpg"></a></td>' for p in chunk
                )
                nav = "".join(f'<a href="thumbnails.php?album={album}&page={n}">{n}</a>'
                              for n in range(1, pages + 1))
                return self._send(200, f"<table><tr>{cells}</tr></table>{nav}".encode())
            if path == "/gallery/displayimage.php":
                if site.resolve_delay:
                    time.sleep(site.resolve_delay)
                pid = int(q["pid"])
                return self._send(200, f'<img id="fullsize_image" src="albums/a/{pid}.jpg">'.encode())
            if path.startswith("/gallery/albums/a/") and path.endswith(".jpg"):
                pid = int(path.rsplit("/", 1)[1].split(".")[0])
                behaviour = site.images.get(pid, "ok")
                if site.images_need_cookie and "cf_clearance=ok" not in (self.headers.get("Cookie") or ""):
                    self.send_response(403)
                    body = b"<html><title>Just a moment...</title></html>"
                    self.send_header("Content-Type", "text/html")
                    self.send_header("cf-mitigated", "challenge")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return None
                if behaviour == "404":
                    return self._send(404, b"not found")
                if behaviour == "html":
                    return self._send(200, b"<html>hotlink protection</html>")
                if behaviour == "503-once" and site.requests[self.path] == 1:
                    return self._send(503, b"busy")
                body = site.image_bytes(pid)
                if site.image_delay:
                    time.sleep(site.image_delay)
                if behaviour == "slow":
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body[: len(body) // 2])
                    self.wfile.flush()
                    time.sleep(5)
                    try:
                        self.wfile.write(body[len(body) // 2:])
                    except OSError:
                        pass
                    return None
                if head:
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    return None
                return self._send(200, body, "image/jpeg")
            return self._send(404, b"no route")

    return Handler


@pytest.fixture
def gallery():
    site = FakeGallery()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler_for(site))
    server.daemon_threads = True
    site.base_url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield site
    server.shutdown()
    server.server_close()


class RecordingReporter:
    """Reporter für Tests: merkt sich jede Meldung als (name, *args)."""

    def __init__(self):
        self.events: list[tuple] = []

    def __getattr__(self, name):
        def record(*args):
            self.events.append((name, *args))
        return record

    def names(self, name: str) -> list[tuple]:
        return [e for e in self.events if e[0] == name]

    def texts(self) -> str:
        return "\n".join(str(e[1]) for e in self.events if e[0] in ("info", "warning", "error", "abort"))


@pytest.fixture
def reporter():
    return RecordingReporter()
