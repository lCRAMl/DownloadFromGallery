# downloader.py
#
# Lädt ein Album herunter. Auflösen und Herunterladen laufen GLEICHZEITIG:
# Sobald die erste Display-Seite aufgelöst ist, holt ein freier Download-Slot
# das Bild, während die nächsten Seiten noch aufgelöst werden.
#
#     Display-Seiten ──► Auflöse-Worker (resolve_parallel) ──► Warteschlange
#                                                                  │
#                         Download-Slots (parallel) ◄──────────────┘
#
# Früher wurden erst ALLE Seiten eines Albums aufgelöst und dann alle Bilder
# geladen: minutenlang kein Balken, danach liefen die kleinen Bilder in
# Sekundenbruchteilen und mehrere Balken auf einmal voll.
#
# Wiederholungen: vorübergehende Fehler (Netz, Timeout, 5xx, 429,
# DB-Überlastung) bekommen viel Geduld, dauerhafte (404, Seite ohne Bild,
# Cloudflare-Block, kaputtes Bild) nur wenige kurze Versuche.

from __future__ import annotations

import asyncio
import os
import random
import ssl
import time
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path

import httpx

from core.protection import detect_protection
from core.crawler import collect_display_pages
from core.files import (
    clean_image_url, file_is_valid, fit_path, image_filename, long_path, part_path, verify_image,
)
from core.models import (
    SLOT_FAILED, SLOT_OK, SLOT_RETRY, SLOT_SKIPPED, AlbumProgress, Reporter,
)
from core.login import LoginFailed
from core.net import RETRY_STATUS_CODES, RateLimiter, make_image_headers, short_url
from core.resolver import Resolve, resolve_display_page

# ==========================
# Wiederholungen
# ==========================

# Vorübergehende Fehler: so viele Versuche, mit Wartezeit Versuch N → N×15 s, höchstens 300 s
MAX_ATTEMPTS        = 20
RETRY_BASE_WAIT     = 15.0
RETRY_MAX_WAIT      = 300.0
# Dauerhafte Fehler: wenige Versuche mit kurzer Pause (N × 5 s)
MAX_PERMANENT_ATTEMPTS = 3
PERMANENT_WAIT      = 5.0
# Lauf-Abbruch nach so vielen aufgegebenen Bildern hintereinander, deren
# Ursache beim Server liegt (vorübergehend oder Cloudflare) – dann ist er
# vermutlich ganz weg oder blockt uns.
MAX_CONSEC_FAILS    = 5

# Fortschritt eines Slots höchstens alle 100 ms melden
PROGRESS_INTERVAL_S = 0.1
CHUNK_SIZE          = 65536


class Failure(Enum):
    TRANSIENT = "transient"   # Netz, Timeout, 5xx, 429
    BLOCKED   = "blocked"     # Cloudflare-Challenge statt Bild
    PERMANENT = "permanent"   # 4xx, HTML statt Bild, Bildprüfung fehlgeschlagen
    FATAL     = "fatal"       # SSL-Fehler: Wiederholen hilft nicht


class DownloadError(Exception):
    def __init__(self, kind: Failure, message: str) -> None:
        super().__init__(message)
        self.kind = kind


def max_attempts(transient: bool) -> int:
    return MAX_ATTEMPTS if transient else MAX_PERMANENT_ATTEMPTS


def retry_wait(attempt: int, transient: bool) -> float:
    """Wartezeit nach dem fehlgeschlagenen Versuch `attempt` (1, 2, …)."""
    if transient:
        return min(RETRY_BASE_WAIT * attempt, RETRY_MAX_WAIT)
    return PERMANENT_WAIT * attempt


# ==========================
# Kontext eines Laufs
# ==========================

@dataclass
class DownloadContext:
    """Was alle Alben eines Laufs teilen."""
    client: object                    # httpx.AsyncClient oder HybridClient (HTML-Seiten)
    dl_client: httpx.AsyncClient      # Bilder, immer direkt
    headers: dict                     # Seiten-Header (User-Agent ggf. von FlareSolverr)
    reporter: Reporter
    abort: asyncio.Event
    rate_limiter: RateLimiter | None = None
    parallel: int = 6
    resolve_parallel: int = 1
    download_delay_s: float = 1.0
    consecutive_failures: int = 0

    def note_success(self) -> None:
        self.consecutive_failures = 0

    def note_server_failure(self, what: str) -> None:
        """Ein Bild wurde wegen eines Server-Problems aufgegeben. Beim
        MAX_CONSEC_FAILS-ten in Folge bricht der Lauf ab."""
        self.consecutive_failures += 1
        if self.consecutive_failures >= MAX_CONSEC_FAILS and not self.abort.is_set():
            self.reporter.abort(
                f"🛑 Abbruch: {MAX_CONSEC_FAILS} {what} hintereinander nicht ladbar – "
                f"der Server ist vermutlich nicht erreichbar oder blockt."
            )
            self.abort.set()


@dataclass(frozen=True)
class _Item:
    """Ein aufgelöstes Bild auf dem Weg zum Download-Slot."""
    url: str
    index: int        # Position der Display-Seite im Album (1, 2, …)
    referer: str      # die Display-Seite


# ==========================
# Album
# ==========================

async def download_album(
    ctx: DownloadContext,
    thumb_url: str,
    dest_folder: Path,
    prefix: str = "",
    use_index: bool = False,
) -> bool:
    """Löst alle Bilder eines Albums auf und lädt sie herunter.

    Gibt True zurück, wenn das Album vollständig ist (AlbumProgress.complete).
    """
    reporter = ctx.reporter
    display_pages = await collect_display_pages(
        thumb_url, ctx.client, ctx.headers, reporter, ctx.rate_limiter
    )
    if not display_pages:
        reporter.info(f"  SKIP (leer): {dest_folder.name}")
        return False

    progress = AlbumProgress(expected=len(display_pages))
    reporter.info(f"  {progress.expected} Bilder in Album")
    reporter.progress(replace(progress))
    await asyncio.to_thread(long_path(dest_folder).mkdir, parents=True, exist_ok=True)

    def report() -> None:
        reporter.progress(replace(progress))

    resolve_queue: asyncio.Queue[tuple[int, str]] = asyncio.Queue()
    for index, url in enumerate(display_pages, 1):
        resolve_queue.put_nowait((index, url))
    download_queue: asyncio.Queue[_Item | None] = asyncio.Queue()
    seen_urls: set[str] = set()

    # ── Auflösen ──────────────────────────────────────────────────────────
    async def resolve_worker() -> None:
        while True:
            try:
                index, display_url = resolve_queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            await _resolve_one(ctx, index, display_url, progress, seen_urls, download_queue)
            report()

    # ── Herunterladen ────────────────────────────────────────────────────
    async def download_worker(slot: int) -> None:
        while True:
            item = await download_queue.get()
            if item is None:
                return
            await _download_one(ctx, slot, item, dest_folder, prefix, use_index, progress, report)

    resolvers = [asyncio.create_task(resolve_worker()) for _ in range(ctx.resolve_parallel)]
    downloaders = [asyncio.create_task(download_worker(slot)) for slot in range(ctx.parallel)]
    try:
        await asyncio.gather(*resolvers)
        for _ in downloaders:
            download_queue.put_nowait(None)   # Feierabend für jeden Slot
        await asyncio.gather(*downloaders)
    finally:
        # Bei Abbruch (CancelledError) oder Fehler die übrigen Worker beenden;
        # sie räumen ihre .part-Dateien selbst weg.
        pending = [t for t in resolvers + downloaders if not t.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    if ctx.abort.is_set():
        return False

    not_found = progress.no_image + progress.resolve_failed
    reporter.info(
        f"  {progress.found} Full-Res URLs aufgelöst"
        + (f"  ({not_found} ohne Bild oder nicht auflösbar)" if not_found else "")
    )
    if progress.skipped:
        reporter.info(f"  {progress.skipped} Dateien schon vorhanden (übersprungen)")
    if not progress.complete:
        ok = progress.downloaded + progress.skipped
        if progress.found == 0:
            reporter.warning("  ⚠ Keine Dateien aufgelöst – kein .complete gesetzt")
        else:
            reporter.warning(
                f"  ⚠ Unvollständig: {ok}/{progress.found} Dateien OK"
                + (f", {progress.resolve_failed} Seiten nicht auflösbar" if progress.resolve_failed else "")
                + " – kein .complete gesetzt"
            )
    return progress.complete


async def _resolve_one(
    ctx: DownloadContext,
    index: int,
    display_url: str,
    progress: AlbumProgress,
    seen_urls: set[str],
    download_queue: asyncio.Queue,
) -> None:
    """Löst eine Display-Seite auf, mit Wiederholungen, und reicht das Bild weiter."""
    reporter = ctx.reporter
    short = short_url(display_url)
    attempt = 1
    while True:
        try:
            result = await resolve_display_page(display_url, ctx.client, ctx.headers, ctx.rate_limiter)
        except (asyncio.CancelledError, LoginFailed):
            raise
        except Exception as e:   # Programmfehler im Parser – wie ein Netzfehler behandeln
            result = None
            reason = str(e) or type(e).__name__
        else:
            reason = result.reason

        if result is not None and result.status is Resolve.FOUND:
            ctx.note_success()
            progress.resolved += 1
            if result.url in seen_urls:
                progress.no_image += 1     # zwei Display-Seiten, dasselbe Bild
            else:
                seen_urls.add(result.url)
                progress.found += 1
                download_queue.put_nowait(_Item(result.url, index, display_url))
            return

        if result is not None and result.status is Resolve.PLACEHOLDER:
            reporter.info(f"  ↷ Kein Bild auf Seite (übersprungen): {short}")
            progress.resolved += 1
            progress.no_image += 1
            return

        status = result.status if result is not None else Resolve.TRANSIENT
        transient = status is Resolve.TRANSIENT
        limit = max_attempts(transient)
        if attempt >= limit:
            reporter.error(f"  ✗ Auflösung aufgegeben nach {attempt} Versuchen: {short} ({reason})")
            progress.resolved += 1
            if status is Resolve.NOT_FOUND:
                progress.no_image += 1
            else:
                progress.resolve_failed += 1
                ctx.note_server_failure("URLs")
            return

        wait = retry_wait(attempt, transient)
        reporter.warning(
            f"  ⚠ Auflösung fehlgeschlagen – {short} ({reason})"
            f"  [Versuch {attempt}/{limit}, warte {wait:.0f}s]"
        )
        await asyncio.sleep(wait)
        attempt += 1


async def _download_one(
    ctx: DownloadContext,
    slot: int,
    item: _Item,
    dest_folder: Path,
    prefix: str,
    use_index: bool,
    progress: AlbumProgress,
    report,
) -> None:
    """Lädt ein Bild im Slot `slot`, mit Wiederholungen."""
    reporter = ctx.reporter
    filename = image_filename(item.url, item.index, prefix, use_index)
    target = long_path(fit_path(dest_folder / filename))

    if await asyncio.to_thread(file_is_valid, target):
        ctx.note_success()
        progress.skipped += 1
        reporter.slot_finished(slot, filename, SLOT_SKIPPED, "schon vorhanden")
        report()
        return

    attempt = 1
    while True:
        reporter.slot_started(slot, filename)
        try:
            await fetch_image(ctx, slot, clean_image_url(item.url), target, item.referer)
        except DownloadError as e:
            if e.kind is Failure.FATAL:
                progress.failed += 1
                reporter.slot_finished(slot, filename, SLOT_FAILED, str(e))
                reporter.error(f"  ✗ {filename}: {e} (wird nicht wiederholt)")
                report()
                return

            transient = e.kind is Failure.TRANSIENT
            limit = max_attempts(transient)
            if attempt >= limit:
                progress.failed += 1
                reporter.slot_finished(slot, filename, SLOT_FAILED, f"aufgegeben: {e}")
                reporter.error(f"  ✗ Aufgegeben nach {attempt} Versuchen: {filename} – {e}")
                report()
                if e.kind in (Failure.TRANSIENT, Failure.BLOCKED):
                    ctx.note_server_failure("Dateien")
                return

            wait = retry_wait(attempt, transient)
            reporter.slot_finished(
                slot, filename, SLOT_RETRY, f"{e} – neuer Versuch in {wait:.0f} s ({attempt}/{limit})"
            )
            if e.kind is Failure.BLOCKED:
                # Mit FlareSolverr: Session (Cookies) über die Display-Seite erneuern
                refresh = getattr(ctx.client, "refresh", None)
                if refresh is not None:
                    await refresh(item.referer)
            reporter.warning(
                f"  ↯ Download fehlgeschlagen [{filename}]  {e}"
                f"  [Versuch {attempt}/{limit}, warte {wait:.0f}s]"
            )
            await asyncio.sleep(wait)
            attempt += 1
            continue

        ctx.note_success()
        progress.downloaded += 1
        reporter.slot_finished(slot, filename, SLOT_OK, "fertig")
        report()
        if ctx.download_delay_s > 0:
            # Etwas Streuung, damit die Slots nicht im Gleichtakt anfragen
            await asyncio.sleep(ctx.download_delay_s * random.uniform(0.75, 1.25))
        return


def _remove(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


async def fetch_image(
    ctx: DownloadContext,
    slot: int,
    url: str,
    target: Path,
    referer: str | None,
) -> None:
    """Lädt url nach target: erst in eine .part-Datei, nach der Bildprüfung umbenannt.

    Raises:
        DownloadError: mit der Art des Fehlers (bestimmt die Wiederholungen).
    """
    rl = ctx.rate_limiter
    part = part_path(target)
    if rl:
        await rl.wait()
    try:
        headers = make_image_headers(ctx.headers, referer)
        async with ctx.dl_client.stream(
            "GET", url, headers=headers, timeout=60, follow_redirects=True,
        ) as r:
            await _check_response(r, rl)
            # num_bytes_downloaded zählt die Bytes, wie sie übers Netz kommen –
            # dieselbe Einheit wie Content-Length, auch bei gzip.
            total = int(r.headers.get("content-length", 0) or 0)
            ctx.reporter.slot_progress(slot, 0, total)
            f = await asyncio.to_thread(open, part, "wb")
            try:
                last_report = time.monotonic()
                async for chunk in r.aiter_bytes(CHUNK_SIZE):
                    # Schreiben im Thread: ein langsames Laufwerk soll nicht die
                    # anderen Slots anhalten.
                    await asyncio.to_thread(f.write, chunk)
                    now = time.monotonic()
                    if now - last_report >= PROGRESS_INTERVAL_S:
                        ctx.reporter.slot_progress(slot, r.num_bytes_downloaded, total)
                        last_report = now
            finally:
                await asyncio.to_thread(f.close)
            ctx.reporter.slot_progress(slot, r.num_bytes_downloaded, total)
        if rl:
            await rl.success()

        if not await asyncio.to_thread(verify_image, part):
            raise DownloadError(Failure.PERMANENT, "Bildprüfung fehlgeschlagen (Datei kaputt oder kein Bild)")
        await asyncio.to_thread(os.replace, part, target)

    except DownloadError:
        _remove(part)
        raise
    except asyncio.CancelledError:
        _remove(part)
        raise
    except ssl.SSLError as e:
        _remove(part)
        raise DownloadError(Failure.FATAL, f"SSL-Fehler: {e}") from e
    except httpx.ConnectError as e:
        _remove(part)
        cause = e.__cause__ or e.__context__
        if isinstance(cause, ssl.SSLError):
            raise DownloadError(Failure.FATAL, f"SSL-Fehler: {cause}") from e
        if rl:
            await rl.failure()
        raise DownloadError(Failure.TRANSIENT, f"Verbindungsfehler: {str(e).strip() or 'keine Details'}") from e
    except (httpx.UnsupportedProtocol, httpx.InvalidURL) as e:
        _remove(part)
        raise DownloadError(Failure.PERMANENT, f"Ungültige Bild-URL: {e}") from e
    except httpx.TimeoutException as e:
        _remove(part)
        if rl:
            await rl.failure()
        raise DownloadError(Failure.TRANSIENT, "Zeitüberschreitung") from e
    except httpx.TransportError as e:
        _remove(part)
        if rl:
            await rl.failure()
        raise DownloadError(Failure.TRANSIENT, str(e).strip() or type(e).__name__) from e
    except OSError as e:
        _remove(part)
        raise DownloadError(Failure.PERMANENT, f"Schreibfehler: {e}") from e
    except Exception as e:
        _remove(part)
        raise DownloadError(Failure.TRANSIENT, str(e).strip() or type(e).__name__) from e


async def _check_response(r: httpx.Response, rl: RateLimiter | None) -> None:
    """Prüft Status und Content-Type, bevor der Inhalt geschrieben wird."""
    content_type = r.headers.get("content-type", "").split(";")[0].strip().lower()
    is_html = content_type.startswith("text/") or content_type == "application/xhtml+xml"
    transient = r.status_code in RETRY_STATUS_CODES

    if transient or not r.is_success or is_html:
        # Bot-Schutz (Cloudflare, RynGuard) antwortet mit 403/503 oder leitet
        # auf eine HTML-Prüfseite um – die Unterscheidung lohnt.
        body = (await r.aread()).decode("utf-8", errors="replace")
        kind = detect_protection(r.status_code, body, dict(r.headers), str(r.url))
        if kind or transient:
            if rl:
                await rl.failure()
        if kind:
            raise DownloadError(Failure.BLOCKED, f"{kind}-Schutz (HTTP {r.status_code})")
        if transient:
            raise DownloadError(Failure.TRANSIENT, f"HTTP {r.status_code}")
        if not r.is_success:
            raise DownloadError(Failure.PERMANENT, f"HTTP {r.status_code} {r.reason_phrase}")
        # Hoster mit Hotlink-Schutz antworten mit 200 und einer HTML-Seite
        # statt mit der Datei.
        raise DownloadError(Failure.PERMANENT, f"Kein Bild geliefert (Content-Type: {content_type})")
