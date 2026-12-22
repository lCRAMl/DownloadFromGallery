# protection.py
#
# Bot-Schutz vor einer Gallery: Erkennung von Cloudflare und RynGuard, der
# FlareSolverr-Adapter und der HybridClient, der HTML-Seiten direkt oder über
# FlareSolverr lädt.
#
# RynGuard (z.B. christina-ricci.com): Der Server leitet jede PHP-Seite auf
# /browser-check/index.html um. Dort läuft in einem Frame von *.rynguard.net
# eine Prüfung; erst wenn sie "pass" meldet, springt die Seite per JavaScript
# auf die gewünschte Adresse (…?__fg=…), und der Browser hat sein Pass-Cookie.
# FlareSolverr kennt RynGuard nicht ("Challenge not detected!") und gibt
# sofort das HTML der Prüfseite zurück.
#
# Cloudflare (z.B. margotsource.net): FlareSolverr erkennt die Prüfseite nur
# am englischen Titel "Just a moment...". Läuft sein Browser auf einem
# deutschen Windows, liefert Cloudflare "Nur einen Moment…" – wieder
# "Challenge not detected!", und die ungelöste Prüfseite kommt zurück.
#
# Für beide gilt deshalb: Erkennt dieses Programm in der Antwort von
# FlareSolverr noch eine Schutzseite, fragt es mit waitInSeconds erneut an.
# FlareSolverrs Browser bleibt dann auf der Seite, bis die Prüfung im
# Hintergrund durchgelaufen ist, und liefert die echte Seite samt Cookie
# (RynGuard-Pass bzw. cf_clearance). Danach kommen alle Seiten derselben
# FlareSolverr-Session ohne Wartezeit durch. Bilder laufen weiter direkt.

from __future__ import annotations

import asyncio
import re
import time
from typing import TYPE_CHECKING
from urllib.parse import urlencode

import httpx

if TYPE_CHECKING:
    from core.models import Reporter

CLOUDFLARE = "Cloudflare"
RYNGUARD = "RynGuard"

# ==========================
# Erkennung: Cloudflare
# ==========================

# Erkennungsmuster für Cloudflare-Challenges in der Antwort
CF_BLOCK_MARKERS = (
    "challenge-platform",
    "cf-mitigated",
    "cf_chl_opt",
    "checking your browser",
    "just a moment",
    "ddos protection by cloudflare",
    "cf-browser-verification",
    "ray id",
    "__cf_chl_jschl_tk__",
    "_cf_chl_opt",
)

# Marker die NUR auf der eigentlichen Interstitial-Seite vorkommen, nicht in
# Fußzeilen o.ä. normaler Seiten. Werden auch bei HTTP 200 geprüft, denn
# Cloudflares "Managed Challenge" liefert die Challenge-Seite oft mit
# Status 200 statt 403/503 aus (dann liefert die Seite z.B. keine Alben-
# oder Kategorie-Links, obwohl der Request formal erfolgreich war).
# WICHTIG: "challenge-platform" bewusst NICHT hier – Cloudflare bindet das
# zugehörige Skript (/cdn-cgi/challenge-platform/...) als passive Bot-
# Erkennung auch auf ganz normalen, erfolgreich geladenen Seiten ein
# (false positive, real beobachtet auf kate-beckinsale.com).
CF_CHALLENGE_STRONG_MARKERS = (
    "cf_chl_opt",
    "checking your browser",
    "just a moment",
    "__cf_chl_jschl_tk__",
    "_cf_chl_opt",
    "cf-turnstile",
    "enable javascript and cookies to continue",
    "verify you are human",
)


def looks_like_cf_challenge(status: int, body: str, response_headers: dict | None = None) -> bool:
    """
    True wenn die Antwort eine Cloudflare-Challenge oder ein Cloudflare-Block ist.
    Konservative Heuristik: braucht entweder einen expliziten Cloudflare-Header
    ODER einen typischen Cloudflare-Marker im Body. Reine kurze 403/503
    werden NICHT automatisch als CF erkannt – das gab false positives
    nach erfolgreicher Session-Erneuerung.

    Cloudflares "Managed Challenge" liefert die Interstitial-Seite häufig mit
    HTTP 200 statt 403/503 aus – dann sieht die Antwort für den Aufrufer wie
    ein normaler Seitenaufruf aus, enthält aber keinen echten Seiteninhalt
    (z.B. keine Kategorien/Alben). Das wird unabhängig vom Status-Code anhand
    eindeutiger Interstitial-Marker erkannt.
    """
    body_lower = (body or "").lower()
    if any(m in body_lower for m in CF_CHALLENGE_STRONG_MARKERS):
        return True

    if status not in (403, 503, 429):
        return False

    # Header-Hinweise (sehr verlässlich)
    if response_headers:
        hdrs = {k.lower(): str(v).lower() for k, v in response_headers.items()}
        if "cf-mitigated" in hdrs:
            return True
        if "cf-ray" in hdrs:
            return True
        server = hdrs.get("server", "")
        if "cloudflare" in server and status in (403, 503):
            # Cloudflare-Server + Block-Status → wahrscheinlich CF-Block
            # Aber nur wenn auch Body-Marker oder gar kein Body
            if not body or any(m in body_lower for m in CF_BLOCK_MARKERS):
                return True

    # Body-Hinweise: nur sehr eindeutige Cloudflare-Texte
    return any(m in body_lower for m in CF_BLOCK_MARKERS)


# ==========================
# Erkennung: RynGuard
# ==========================

RYNGUARD_CHECK_PATH = "/browser-check/"


def looks_like_rynguard(body: str, url: str = "") -> bool:
    """True wenn die Antwort die Prüfseite von RynGuard ist (statt der echten Seite).

    Eindeutig ist das <meta name="rynguard">, das nur die Prüfseite trägt.
    Ersatzweise: die Adresse /browser-check/ zusammen mit Titel und Namen der
    Prüfseite. Die Adresse allein reicht nicht: FlareSolverr meldet nach
    bestandener Prüfung noch die /browser-check/-Adresse, obwohl er schon die
    echte Seite liefert – und die darf RynGuard z.B. in der Fußzeile nennen.
    """
    body_lower = (body or "").lower()
    if '<meta name="rynguard"' in body_lower:
        return True
    return (RYNGUARD_CHECK_PATH in str(url).lower()
            and "rynguard" in body_lower
            and "<title>security check" in body_lower)


def detect_protection(status: int, body: str, headers: dict | None = None, url: str = "") -> str | None:
    """Welcher Bot-Schutz statt der Seite geantwortet hat: CLOUDFLARE, RYNGUARD oder None."""
    if looks_like_rynguard(body, url):
        return RYNGUARD
    if looks_like_cf_challenge(status, body, headers):
        return CLOUDFLARE
    return None


def protection_hint(kind: str, with_flaresolverr: bool = False) -> str:
    """Was der Benutzer tun kann, wenn der Schutz nicht überwunden wurde."""
    if with_flaresolverr:
        return (f"FlareSolverr hat die {kind}-Prüfung auch nach Wartezeit nicht gelöst. "
                f"Tipp: Seite einmal im normalen Browser öffnen und prüfen, ob dort eine "
                f"Aufgabe zum Anklicken erscheint – die kann FlareSolverr nicht lösen. "
                f"Sonst den Rate-Limit-Delay erhöhen.")
    return (f"Tipp: Für {kind} muss FlareSolverr laufen (FlareSolverr-API im Reiter Proxy). "
            f"Er löst die Prüfung in einem echten Browser.")


# ==========================
# Header passend zum User-Agent
# ==========================

_CLIENT_HINTS = ("sec-ch-ua", "sec-ch-ua-mobile", "sec-ch-ua-platform")


def align_client_hints(headers: dict) -> None:
    """Passt sec-ch-ua, -mobile und -platform an den User-Agent in headers an.

    Chrome sendet sie mit seiner Version und seinem System; Firefox und Safari
    senden keine. Widersprechen sie dem User-Agent (Chrome 124 auf macOS in
    den Hints, Chrome 153 auf Windows im User-Agent), sieht das nach Bot aus.
    """
    ua = headers.get("User-Agent", "")
    chrome = re.search(r"Chrome/(\d+)", ua)
    if not chrome or "Firefox" in ua:
        for key in _CLIENT_HINTS:
            headers.pop(key, None)
        return
    major = chrome.group(1)
    headers["sec-ch-ua"] = f'"Chromium";v="{major}", "Google Chrome";v="{major}", "Not-A.Brand";v="99"'
    headers["sec-ch-ua-mobile"] = "?1" if "Mobile" in ua else "?0"
    platform = ("Windows" if "Windows" in ua else "macOS" if "Mac OS X" in ua
                else "Android" if "Android" in ua else "Linux" if "Linux" in ua else None)
    if platform:
        headers["sec-ch-ua-platform"] = f'"{platform}"'
    else:
        headers.pop("sec-ch-ua-platform", None)


# ==========================
# FlareSolverr Adapter
# ==========================
# FlareSolverr ist eine API (kein Proxy!) die Cloudflare-Challenges
# durch automatisiertes Browser-Driving löst. Wir senden POST-Anfragen
# an http://localhost:8191 (Standard-Port) mit JSON-Body.
#
# Strategie:
#   - HTML-Seiten (Index, Albums, Thumbnails, Display-Pages) gehen über
#     FlareSolverr – das löst Cloudflare-Challenges und liefert das HTML.
#   - FlareSolverr gibt uns Cookies und User-Agent zurück.
#   - Bild-Downloads gehen DIREKT über httpx mit den gespeicherten Cookies
#     und User-Agent – das ist 100x schneller als jeden Download durch
#     einen Browser zu routen.

# Wartezeiten (s), mit denen FlareSolverr nacheinander auf das Ende einer
# Prüfung wartet, die er nicht selbst erkannt hat (RynGuard, Cloudflare auf
# Deutsch). Meist reicht der erste Versuch.
PROTECTION_WAITS_S = (8, 15)


class FlareSolverrError(Exception):
    pass


class FlareSolverrResponse:
    """Mimics httpx.Response für die Felder die unser Code benutzt."""

    def __init__(self, url: str, status_code: int, text: str, headers: dict) -> None:
        self.url           = url
        self.status_code   = status_code
        self.text          = text
        self.headers       = headers
        self.reason_phrase = "OK" if status_code == 200 else "FlareSolverr Status"

    @property
    def is_success(self) -> bool:
        return 200 <= self.status_code < 300

    def raise_for_status(self) -> None:
        if not self.is_success:
            raise httpx.HTTPStatusError(f"HTTP {self.status_code}", request=None, response=None)  # type: ignore[arg-type]


def _protection_of(response: FlareSolverrResponse) -> str | None:
    return detect_protection(response.status_code, response.text, response.headers, response.url)


class FlareSolverrClient:
    """
    Adapter der das FlareSolverr-Protokoll kapselt (.get() für HTML-Seiten).

    Bild-Downloads laufen NICHT durch diese Klasse – dafür hält sie
    self.cookies + self.session_ua bereit, die der Download-Client direkt
    verwenden kann.
    """

    def __init__(self, endpoint: str, reporter: Reporter | None = None,
                 max_timeout_ms: int = 60000) -> None:
        self.endpoint    = endpoint.rstrip("/")
        self.reporter    = reporter
        self.max_timeout = max_timeout_ms
        self.session_id: str | None = None
        # Wird nach jedem erfolgreichen Request ergänzt – dient als
        # "Identität" für direkte Bild-Downloads. Einträge wie von
        # FlareSolverr geliefert: name, value, domain, path …
        self.cookies: dict[str, dict] = {}
        self.session_ua: str = ""
        # Eigener httpx-Client zum Reden mit FlareSolverr selbst; die Zeit
        # reicht auch für die längste RynGuard-Wartezeit.
        self._http = httpx.AsyncClient(timeout=max_timeout_ms / 1000 + max(PROTECTION_WAITS_S) + 30)

    async def open(self) -> None:
        """FlareSolverr-Session erstellen. Sie hält den Browser-Tab über mehrere
        Requests am Leben – mit seinen Cookies, also auch dem Pass von RynGuard."""
        try:
            r = await self._http.post(self.endpoint, json={"cmd": "sessions.create"}, timeout=30)
            data = r.json()
            if data.get("status") == "ok":
                self.session_id = data.get("session")
        except Exception:
            # Wenn Sessions nicht unterstützt werden, weiter ohne
            self.session_id = None

    async def close(self) -> None:
        if self.session_id:
            try:
                await self._http.post(
                    self.endpoint,
                    json={"cmd": "sessions.destroy", "session": self.session_id},
                    timeout=10,
                )
            except Exception:
                pass
        await self._http.aclose()

    async def get(self, url: str, **_kwargs) -> FlareSolverrResponse:
        """
        Holt eine Seite über FlareSolverr.
        Zusätzliche kwargs (timeout, headers, follow_redirects) werden ignoriert
        weil FlareSolverr seine eigenen Defaults benutzt.

        Kommt noch eine Schutzseite zurück (RynGuard oder eine Cloudflare-
        Prüfung, die FlareSolverr nicht erkannt hat), wird noch einmal
        angefragt, und FlareSolverr wartet, bis die Prüfung im Browser
        durchgelaufen ist.
        """
        response = await self._request(url)
        kind = _protection_of(response)
        if kind is None:
            return response

        for wait_s in PROTECTION_WAITS_S:
            self._info(f"   🛡 {kind}-Prüfung erkannt, FlareSolverr hat sie nicht selbst gelöst – "
                       f"er wartet {wait_s} s im Browser, bis sie durchgelaufen ist …")
            response = await self._request(url, wait_s=wait_s)
            if _protection_of(response) is None:
                self._info(f"   ✓ {kind}-Prüfung bestanden")
                return response
        self._info(f"   ✗ {kind}-Prüfung auch nach Wartezeit nicht bestanden")
        return response

    async def post(self, url: str, data: dict[str, str], **_kwargs) -> FlareSolverrResponse:
        """Schickt ein Formular über FlareSolverrs Browser (etwa die Anmeldung),
        damit dessen Sitzung danach angemeldet ist."""
        return await self._request(url, post_data=urlencode(data))

    async def _request(self, url: str, wait_s: int = 0, post_data: str | None = None) -> FlareSolverrResponse:
        payload: dict = {"cmd": "request.get", "url": url, "maxTimeout": self.max_timeout}
        if post_data is not None:
            payload["cmd"] = "request.post"
            payload["postData"] = post_data
        if wait_s:
            payload["waitInSeconds"] = wait_s
        if self.session_id:
            payload["session"] = self.session_id

        try:
            r = await self._http.post(self.endpoint, json=payload)
            data = r.json()
        except Exception as e:
            raise FlareSolverrError(f"FlareSolverr-API nicht erreichbar: {e}") from e

        if data.get("status") != "ok":
            raise FlareSolverrError(f"FlareSolverr-Fehler: {data.get('message', 'unbekannt')}")

        sol = data.get("solution", {})
        # Cookies und User-Agent für direkte Anfragen merken
        for c in sol.get("cookies", []):
            if c.get("name"):
                self.cookies[c["name"]] = c
        if sol.get("userAgent"):
            self.session_ua = sol["userAgent"]

        return FlareSolverrResponse(
            url=sol.get("url", url),
            status_code=sol.get("status", 200),
            text=sol.get("response", ""),
            headers=sol.get("headers", {}) or {},
        )

    def _info(self, text: str) -> None:
        if self.reporter:
            self.reporter.info(text)


# ==========================
# Hybrid HTTP Client
# ==========================
# Strategie "Weg 3":
#   1. Erste Anfrage geht DIREKT (schnell)
#   2. Wenn die Antwort ein Bot-Schutz ist (Cloudflare, RynGuard)
#      → FlareSolverr-Aufruf, der die Seite holt und Cookies + UA liefert
#   3. Diese Cookies in den internen Client übertragen
#   4. Alle weiteren Anfragen wieder DIREKT – schnell wie immer
#   5. Wenn später ein Request wieder blockiert wird → Session erneuern
#
# Damit zahlt man den FlareSolverr-Preis (~15s) nur 1-2x pro Galerie statt
# bei jeder einzelnen URL.

# Mindestabstand zwischen zwei Erneuerungen, die ein Download anfordert
# (refresh()): mehrere Slots, die gleichzeitig blockiert werden, sollen
# FlareSolverr nicht nacheinander alle neu anwerfen.
REFRESH_COOLDOWN_S = 30.0


class HybridClient:
    """
    Hybrid HTTP-Client: macht alle Anfragen direkt mit httpx (schnell).
    Bei erkanntem Bot-Schutz FlareSolverr-Call um die Cookies zu holen,
    danach wieder direkt.

    Bei force_via_fs=True (Vollmodus): ALLE HTML-Anfragen laufen über
    FlareSolverr. Langsam aber zuverlässig bei Sites mit aggressivem
    Schutz (TLS-Fingerprint Detection, Bot-Score, RynGuard).

    Nach außen wie httpx.AsyncClient nutzbar: .get(), .head()
    """

    def __init__(
        self,
        direct_client: httpx.AsyncClient,
        flaresolverr: FlareSolverrClient,
        reporter: Reporter,
        headers: dict,
        force_via_fs: bool = False,
    ) -> None:
        self.direct        = direct_client
        self.fs            = flaresolverr
        self.reporter      = reporter
        self.headers       = headers
        self.force_via_fs  = force_via_fs
        self._fs_calls     = 0
        self._fs_lock      = asyncio.Lock()
        self._last_refresh = float("-inf")

    async def get(self, url: str, **kwargs):
        """
        GET-Anfrage. Bei force_via_fs=True: alles über FlareSolverr.
        Sonst: direkt mit Fallback auf FlareSolverr bei Bot-Schutz.
        """
        kwargs.setdefault("follow_redirects", True)
        kwargs.setdefault("headers", self.headers)

        # Vollmodus: alles direkt über FlareSolverr
        if self.force_via_fs:
            self._fs_calls += 1
            try:
                response = await self.fs.get(url)
            except FlareSolverrError as e:
                self.reporter.error(f"   ✗ FlareSolverr-Fehler bei {url}: {e}")
                # Fallback auf direkt – besser als gar nichts
                return await self.direct.get(url, **kwargs)
            self._take_over_session()
            return response

        # Hybrid: Versuch 1 direkt
        r = await self.direct.get(url, **kwargs)
        kind = detect_protection(r.status_code, r.text, dict(r.headers), str(r.url))
        if kind is None:
            return r

        self.reporter.info(
            f"   🛡 {kind}-Schutz erkannt (HTTP {r.status_code}) – FlareSolverr wird gestartet …"
        )
        async with self._fs_lock:
            fs_response = await self._refresh_via_flaresolverr(url)
        return fs_response if fs_response is not None else r

    async def post(self, url: str, data: dict[str, str], **kwargs):
        """Formular abschicken (Anmeldung). Im Vollmodus über FlareSolverr, sonst
        direkt – mit FlareSolverr als Rückfall, wenn ein Bot-Schutz antwortet."""
        if self.force_via_fs:
            response = await self.fs.post(url, data)
            self._take_over_session()
            return response
        kwargs.setdefault("follow_redirects", True)
        kwargs.setdefault("headers", self.headers)
        r = await self.direct.post(url, data=data, **kwargs)
        if detect_protection(r.status_code, r.text, dict(r.headers), str(r.url)) is None:
            return r
        async with self._fs_lock:
            response = await self.fs.post(url, data)
            self._take_over_session()
        return response

    async def head(self, url: str, **kwargs):
        """HEAD bleibt direkt – FlareSolverr unterstützt kein HEAD."""
        kwargs.setdefault("follow_redirects", True)
        kwargs.setdefault("headers", self.headers)
        return await self.direct.head(url, **kwargs)

    async def refresh(self, url: str) -> None:
        """Holt eine frische Session über FlareSolverr, z.B. wenn ein Bild-Download
        auf einen Bot-Schutz gestoßen ist. url ist eine HTML-Seite der Gallery.

        Hat ein anderer Slot das gerade erst getan, passiert nichts.
        """
        async with self._fs_lock:
            if time.monotonic() - self._last_refresh < REFRESH_COOLDOWN_S:
                return
            self.reporter.info("   🛡 Bild blockiert – Session wird über FlareSolverr erneuert …")
            await self._refresh_via_flaresolverr(url)

    def _take_over_session(self) -> None:
        """Cookies und User-Agent von FlareSolverr für direkte Anfragen übernehmen.

        Der direkte Client lädt auch die Bilder, bekommt also die Cookies
        (cf_clearance gilt nur zusammen mit dem User-Agent, für den es
        ausgestellt wurde). Der User-Agent landet in den Seiten-Headern, aus
        denen auch die Bild-Header abgeleitet werden; die Client Hints
        (sec-ch-ua …) werden ihm angepasst, sonst widersprechen sie ihm.
        """
        for c in self.fs.cookies.values():
            self.direct.cookies.set(
                c["name"], c.get("value", ""), domain=c.get("domain", ""), path=c.get("path", "/")
            )
        if self.fs.session_ua:
            self.headers["User-Agent"] = self.fs.session_ua
            align_client_hints(self.headers)

    async def _refresh_via_flaresolverr(self, url: str):
        """
        Ruft FlareSolverr für die URL auf. Bei Erfolg:
          - Cookies und User-Agent werden in self.direct übernommen
          - Gibt die FlareSolverrResponse zurück (mit dem HTML)
        Bei Fehlschlag: None.
        """
        self._fs_calls += 1
        self._last_refresh = time.monotonic()
        try:
            fs_response = await self.fs.get(url)
        except FlareSolverrError as e:
            self.reporter.error(f"   ✗ FlareSolverr-Fehler: {e}")
            return None
        except Exception as e:
            self.reporter.error(f"   ✗ FlareSolverr unerwarteter Fehler: {e}")
            return None

        self._take_over_session()
        self.reporter.info(
            f"   ✓ Session erneuert ({len(self.fs.cookies)} Cookies, FS-Calls bisher: {self._fs_calls})"
        )
        return fs_response
