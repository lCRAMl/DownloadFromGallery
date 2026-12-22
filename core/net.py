# net.py
#
# Netzwerk-Grundlagen: Browser-Profile und Header, der adaptive Rate-Limiter
# und fetch_text() zum Laden einer HTML-Seite mit Wiederholungen.

from __future__ import annotations

import asyncio
import random
import ssl
import time
from typing import TYPE_CHECKING

import httpx

from core.login import LoginFailed
from core.protection import detect_protection, protection_hint

if TYPE_CHECKING:
    from core.models import Reporter

# httpx kann "Content-Encoding: br" (Brotli) nur dekodieren wenn das optionale
# 'brotli'/'brotlicffi'-Paket installiert ist. Fehlt es, wird eine Brotli-
# Antwort NICHT mit einem Fehler quittiert, sondern httpx liefert bei r.text
# stillschweigend unbrauchbaren/kaputten Text (Cloudflare-Seiten senden fast
# immer 'br' wenn der Client es im Accept-Encoding-Header anbietet). Das führt
# dazu dass eine eigentlich erfolgreich geladene Seite wie leer/fehlerhaft
# aussieht (z.B. "Keine Kategorien gefunden" obwohl die Seite existiert).
# Daher: 'br' nur anbieten wenn es auch dekodiert werden kann.
try:
    import brotli  # noqa: F401
    BROTLI_AVAILABLE = True
except ImportError:
    try:
        import brotlicffi  # noqa: F401
        BROTLI_AVAILABLE = True
    except ImportError:
        BROTLI_AVAILABLE = False

try:
    import h2  # noqa: F401
    HTTP2_AVAILABLE = True
except ImportError:
    HTTP2_AVAILABLE = False


# ==========================
# Browser-Profile
# ==========================
# Pro Profil alle zusammengehörigen Header damit ein konsistenter
# Browser-Fingerprint entsteht. Cloudflare und ähnliche Bot-Filter prüfen
# z.B. ob die sec-ch-ua Headers zum User-Agent passen — Mismatch = Bot.
BROWSER_PROFILES = [
    {
        "name": "Chrome 124 Windows",
        "headers": {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/124.0.0.0 Safari/537.36",
            "sec-ch-ua": '"Chromium";v="124", "Google Chrome";v="124", "Not-A.Brand";v="99"',
            "sec-ch-ua-mobile":   "?0",
            "sec-ch-ua-platform": '"Windows"',
        },
    },
    {
        "name": "Chrome 124 macOS",
        "headers": {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/124.0.0.0 Safari/537.36",
            "sec-ch-ua": '"Chromium";v="124", "Google Chrome";v="124", "Not-A.Brand";v="99"',
            "sec-ch-ua-mobile":   "?0",
            "sec-ch-ua-platform": '"macOS"',
        },
    },
    {
        "name": "Firefox 125 Windows",
        "headers": {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) "
                          "Gecko/20100101 Firefox/125.0",
            # Firefox sendet keine sec-ch-ua Headers
        },
    },
    {
        "name": "Safari 17 macOS",
        "headers": {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_4_1) "
                          "AppleWebKit/605.1.15 (KHTML, like Gecko) "
                          "Version/17.4.1 Safari/605.1.15",
            # Safari sendet keine sec-ch-ua Headers
        },
    },
]

# Aktives Browser-Profil – wird einmal pro Programmlauf gewählt damit alle
# Requests konsistente Headers haben (Cloudflare verfolgt UA-Wechsel)
_active_profile: dict | None = None


def get_profile() -> dict:
    global _active_profile
    if _active_profile is None:
        _active_profile = random.choice(BROWSER_PROFILES)
    return _active_profile


def make_headers(referer: str | None = None) -> dict:
    """Browser-realistische Headers für eine HTML-Seite (Navigation).

    referer:
      - None (Default)  → kein Referer-Header (wie beim Direkt-Aufruf in Adressleiste)
      - str             → expliziter Referer (z.B. die vorherige Seite)
    """
    profile = get_profile()
    ua = profile["headers"]["User-Agent"]
    is_firefox = "Firefox" in ua
    is_chrome = "Chrome" in ua and not is_firefox

    # Accept-Header passend zum Browser
    if is_firefox:
        accept = "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8"
    else:
        # Chrome / Safari
        accept = ("text/html,application/xhtml+xml,application/xml;q=0.9,"
                  "image/avif,image/webp,image/apng,*/*;q=0.8,"
                  "application/signed-exchange;v=b3;q=0.7")

    headers: dict = {
        **profile["headers"],
        "Accept": accept,
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate, br" if BROTLI_AVAILABLE else "gzip, deflate",
        "Upgrade-Insecure-Requests": "1",
    }

    # Sec-Fetch-Headers (Chrome/Edge/aktuelles Firefox)
    if is_chrome or is_firefox:
        headers["Sec-Fetch-Dest"] = "document"
        headers["Sec-Fetch-Mode"] = "navigate"
        headers["Sec-Fetch-Site"] = "same-origin" if referer else "none"
        headers["Sec-Fetch-User"] = "?1"

    if referer:
        headers["Referer"] = referer

    # Wichtig: KEIN Cache-Control auf "no-cache" – das senden Browser nur
    # bei Hard-Reload (Ctrl+Shift+R), nie bei normaler Navigation.
    # KEIN explizites Connection: keep-alive – ist seit HTTP/1.1 Default und
    # wird von echten Browsern bei HTTPS gar nicht mehr gesendet (HTTP/2).
    return headers


# Header, die nur eine Seiten-Navigation sendet, nie ein <img>
_NAVIGATION_ONLY = ("Upgrade-Insecure-Requests", "Sec-Fetch-User")


def make_image_headers(page_headers: dict, referer: str | None) -> dict:
    """Header für ein Bild, wie sie ein Browser für ein <img> der Display-Seite sendet.

    Übernimmt User-Agent und sec-ch-ua der Seiten-Header – also auch den
    User-Agent, den FlareSolverr dort hinterlegt hat –, damit Seiten und Bilder
    vom selben "Browser" kommen.
    """
    headers = {k: v for k, v in page_headers.items() if k not in _NAVIGATION_ONLY}
    ua = headers.get("User-Agent", "")
    if "Firefox" in ua:
        headers["Accept"] = "image/avif,image/webp,*/*"
    else:
        headers["Accept"] = "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8"
    if "Sec-Fetch-Dest" in headers:
        headers["Sec-Fetch-Dest"] = "image"
        headers["Sec-Fetch-Mode"] = "no-cors"
        headers["Sec-Fetch-Site"] = "same-origin"
    if referer:
        headers["Referer"] = referer
    else:
        headers.pop("Referer", None)
    return headers


# ==========================
# Adaptiver Rate-Limiter (AIMD)
# ==========================

class RateLimiter:
    """
    Adaptiver Rate-Limiter nach AIMD-Prinzip (wie TCP Congestion Control):
      - Jede erfolgreiche Anfrage → Delay × _DECREASE (langsam beschleunigen)
      - Jeder ConnectError/Timeout → Delay × _INCREASE (sofort abbremsen)
      - Delay bleibt zwischen _MIN und _MAX

    Alle Requests eines Laufs teilen eine Instanz, und wait() hält zwischen
    zwei Anfragen – egal von welchem Worker – mindestens den aktuellen Delay
    ein. Das ist eine echte globale Drosselung: 3 parallele Downloads mit
    Delay 1 s ergeben eine Anfrage pro Sekunde, nicht drei.
    """
    _DECREASE = 0.90    # nach Erfolg: Delay um 10% reduzieren
    _INCREASE = 2.00    # nach Fehler:  Delay verdoppeln
    _MIN      = 0.2     # Untergrenze in Sekunden
    _MAX      = 30.0    # Obergrenze in Sekunden
    _JITTER   = 0.15    # ± zufällige Abweichung (verhindert Request-Synchronisierung)

    def __init__(self, initial: float = 1.0) -> None:
        self._delay = max(self._MIN, min(self._MAX, initial))
        self._next_slot = 0.0           # frühester Startzeitpunkt der nächsten Anfrage
        self._lock: asyncio.Lock | None = None   # beim ersten await angelegt (im Loop des Laufs)

    @property
    def current_delay(self) -> float:
        return round(self._delay, 2)

    def _get_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    async def wait(self) -> None:
        """Vor jedem Request aufrufen. Reiht die Aufrufer im Abstand des Delays auf."""
        async with self._get_lock():
            now = time.monotonic()
            start = max(now, self._next_slot)
            jitter = random.uniform(-self._JITTER, self._JITTER) * self._delay
            self._next_slot = start + max(0.0, self._delay + jitter)
        if start > now:
            await asyncio.sleep(start - now)

    async def success(self) -> None:
        """Nach jedem erfolgreichen Request aufrufen."""
        self._delay = max(self._MIN, self._delay * self._DECREASE)

    async def failure(self) -> None:
        """Nach jedem ConnectError, Timeout oder Server-Fehler aufrufen."""
        self._delay = min(self._MAX, self._delay * self._INCREASE)

    def __repr__(self) -> str:
        return f"RateLimiter(delay={self.current_delay}s)"


# ==========================
# Fehlerklassen und Wartezeiten
# ==========================

# HTTP-Statuscodes die einen temporären Server-Fehler signalisieren und einen Retry rechtfertigen
RETRY_STATUS_CODES: set[int] = {408, 429, 500, 502, 503, 504, 508}

# Verzögerungen pro Statuscode in Sekunden (Basis, wird mit Versuch multipliziert)
RETRY_DELAYS: dict[int, float] = {
    429: 10.0,   # Too Many Requests – länger warten
    508: 15.0,   # Loop Detected – Server erholt sich langsam
}
RETRY_DEFAULT_DELAY = 5.0

# Coppermine DB-Überlastungs-Fehlermeldungen die im HTML-Body erscheinen
DB_ERROR_PHRASES = ("max_user_connections", "Unable to connect to database", "MySQLi said")


def has_db_error(html: str) -> bool:
    return any(p in html for p in DB_ERROR_PHRASES)


def short_url(url: str) -> str:
    """URL ohne Schema, für Log-Zeilen."""
    return url.replace("https://", "").replace("http://", "")


# ==========================
# HTML-Seite laden
# ==========================

async def fetch_text(
    client,
    url: str,
    headers: dict,
    reporter: Reporter,
    retries: int = 5,
    rate_limiter: RateLimiter | None = None,
) -> str | None:
    """Lädt eine Seite als Text.

    Retried bei temporären Server-Fehlern (508, 429, 5xx) und DB-Überlastung.
    Passt den RateLimiter nach Erfolg/Fehler an. client ist ein
    httpx.AsyncClient oder ein HybridClient (FlareSolverr).
    """
    for attempt in range(1, retries + 1):
        if rate_limiter:
            await rate_limiter.wait()
        try:
            r = await client.get(url, headers=headers, timeout=30, follow_redirects=True)

            # Bot-Schutz (Cloudflare-Challenge, RynGuard-Prüfseite) – wird VOR
            # der generischen Status-Code-Behandlung geprüft, denn er kommt oft
            # als HTTP 200 (Managed Challenge bzw. die Prüfseite nach der
            # Umleitung – sieht wie ein normaler Seitenaufruf aus, enthält aber
            # keinen echten Inhalt) ODER als HTTP 403/503 mit
            # 'cf-mitigated: challenge'. Ohne Browser kann das hier nicht gelöst
            # werden – erneutes Anfragen ohne JS-Ausführung bringt nichts,
            # daher sofort abbrechen statt die Retry-Versuche zu verbrauchen
            # (die HybridClient-Instanz hat bereits VOR dieser Stelle einen
            # FlareSolverr-Fallback versucht, falls konfiguriert – kommt die
            # Antwort hier noch als Schutzseite an, ist der Fallback
            # fehlgeschlagen oder nicht konfiguriert).
            kind = detect_protection(r.status_code, r.text, dict(r.headers), str(r.url))
            if kind:
                if rate_limiter:
                    await rate_limiter.failure()
                reporter.error(
                    f"  🛡 {kind}-Schutz erkannt (HTTP {r.status_code}, "
                    f"kein echter Seiteninhalt) → {url.split('?')[0]}\n"
                    f"     {protection_hint(kind, with_flaresolverr=getattr(client, 'fs', None) is not None)}"
                )
                return None

            # Temporäre Server-Fehler → warten und retry
            if r.status_code in RETRY_STATUS_CODES:
                delay = RETRY_DELAYS.get(r.status_code, RETRY_DEFAULT_DELAY) * attempt
                if rate_limiter:
                    await rate_limiter.failure()
                reporter.warning(
                    f"  HTTP {r.status_code} – warte {delay:.0f}s, "
                    f"Versuch {attempt}/{retries} … ({url.split('?')[0]})"
                )
                await asyncio.sleep(delay)
                continue

            if not r.is_success:
                if rate_limiter:
                    await rate_limiter.failure()
                reporter.error(f"[fetch] HTTP {r.status_code} {r.reason_phrase} → {url}")
                return None

            text = r.text

            # Coppermine DB-Fehler im HTML-Body
            if has_db_error(text):
                wait = 5 * attempt
                if rate_limiter:
                    await rate_limiter.failure()
                reporter.warning(f"  ⚠ DB-Überlastung – warte {wait}s … (Versuch {attempt}/{retries})")
                await asyncio.sleep(wait)
                continue

            if rate_limiter:
                await rate_limiter.success()
            return text

        except ssl.SSLError as e:
            reporter.error(
                f"[fetch] SSL-Fehler bei {url}: {e} "
                f"→ Tipp: 'SSL verifizieren' deaktivieren"
            )
            return None  # SSL-Fehler werden nicht retried
        except httpx.ConnectError as e:
            if rate_limiter:
                await rate_limiter.failure()
            err_msg = str(e).strip() or "ConnectError (keine Details)"
            if attempt < retries:
                wait = 5 * attempt
                reporter.warning(
                    f"  Verbindungsfehler – warte {wait}s "
                    f"(Versuch {attempt}/{retries}): {err_msg}"
                    + (f"  [Rate-Delay jetzt {rate_limiter.current_delay}s]" if rate_limiter else "")
                )
                await asyncio.sleep(wait)
            else:
                reporter.error(f"[fetch] Verbindung fehlgeschlagen {url}: {err_msg}")
                return None
        except httpx.TimeoutException:
            if rate_limiter:
                await rate_limiter.failure()
            reporter.warning(f"  Timeout (Versuch {attempt}/{retries}): {url}")
            if attempt < retries:
                await asyncio.sleep(3 * attempt)
            else:
                reporter.error(f"[fetch] Timeout nach {retries} Versuchen: {url}")
                return None
        except LoginFailed:
            raise                    # bricht den Lauf ab (core/runner.py)
        except Exception as e:
            err_msg = str(e) or type(e).__name__
            if attempt < retries:
                await asyncio.sleep(3 * attempt)
            else:
                reporter.error(f"[fetch] {url}: {err_msg}")
    return None
