# runner.py
#
# Die zwei Läufe des Programms:
#
#   load_structure()   Gallery crawlen (oder das eine Album nehmen) und die
#                      Alben melden – nichts wird heruntergeladen.
#   download_albums()  Die ausgewählten Alben herunterladen.
#
# Dazwischen wählt man im Gallery-Baum aus, was heruntergeladen wird.
#
# Abbruch: Wird abort gesetzt (Stopp-Knopf oder zu viele Fehler), bricht
# run_cancellable() den Lauf per Task-Cancel ab. Das erreicht auch laufende
# Anfragen und Wartezeiten von mehreren Minuten sofort; jeder Download räumt
# dabei seine .part-Datei weg.

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import TypeVar
from urllib.parse import urlparse

import httpx

from core.crawler import crawl_full_gallery
from core.downloader import DownloadContext, download_album
from core.files import album_status, long_path, mark_album_complete
from core.login import LoginClient, LoginFailed
from core.models import AlbumInfo, JobSettings, Reporter
from core.net import BROTLI_AVAILABLE, HTTP2_AVAILABLE, RateLimiter, get_profile, make_headers
from core.protection import FlareSolverrClient, HybridClient

T = TypeVar("T")


def login_failed(reporter: Reporter, exc: LoginFailed) -> None:
    """Die Anmeldung ist gescheitert: Lauf abbrechen, mit Grund."""
    reporter.abort(f"🔒 Anmeldung fehlgeschlagen: {exc} Der Lauf wurde abgebrochen.")


async def run_cancellable(
    job: Callable[[], Awaitable[T]], reporter: Reporter, abort: asyncio.Event,
) -> T | None:
    """Führt job aus, bis er fertig ist oder abort gesetzt wird.

    Gibt das Ergebnis des Laufs zurück, nach einem Abbruch None.
    """
    task = asyncio.create_task(job())
    stop = asyncio.create_task(abort.wait())
    try:
        await asyncio.wait({task, stop}, return_when=asyncio.FIRST_COMPLETED)
    except asyncio.CancelledError:
        task.cancel()
        stop.cancel()
        raise
    stop.cancel()

    if task.done():
        return task.result()   # Ausnahmen des Laufs weiterreichen

    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    reporter.warning("⏹ Abgebrochen.")
    return None


# ==========================
# Sitzung: Clients, FlareSolverr, Rate-Limiter
# ==========================

@asynccontextmanager
async def open_session(
    settings: JobSettings, reporter: Reporter, abort: asyncio.Event,
) -> AsyncIterator[DownloadContext]:
    """Baut alles auf, was ein Lauf zum Anfragen braucht, und räumt danach auf."""
    headers = make_headers()

    rl = RateLimiter(initial=settings.rate_limit_s) if settings.rate_limit_s > 0 else None
    if rl:
        reporter.info(f"⏱ Rate-Limiter aktiv: Abstand zwischen zwei Anfragen {rl.current_delay}s (adaptiv)")

    proxy = settings.proxy_url.strip() or None
    if proxy:
        reporter.info(f"🔀 Proxy aktiv: {proxy}")

    if not HTTP2_AVAILABLE:
        reporter.info(
            "ℹ Hinweis: 'h2' nicht installiert – HTTP/1.1 wird verwendet. "
            "Für browser-ähnliches HTTP/2: pip install httpx[http2]"
        )
    if not BROTLI_AVAILABLE:
        reporter.info(
            "ℹ Hinweis: 'brotli' nicht installiert – Seiten werden ohne "
            "Brotli-Kompression angefragt (etwas mehr Datenvolumen, aber "
            "sichere Dekodierung). Für Brotli: pip install brotli"
        )
    reporter.info(f"🌐 Browser-Profil: {get_profile()['name']}")

    base_kwargs: dict = dict(verify=settings.verify_ssl, http2=HTTP2_AVAILABLE, follow_redirects=True)
    if proxy:
        base_kwargs["proxy"] = proxy

    fs_client: FlareSolverrClient | None = None
    fs_url = settings.flaresolverr_url.strip()
    if fs_url:
        reporter.info(f"🛡 FlareSolverr API: {fs_url}")
        if settings.flaresolverr_hybrid:
            reporter.info("   Hybrid-Modus: erste Anfrage direkt, FlareSolverr nur bei Bot-Schutz")
        else:
            reporter.info("   Vollmodus: alle HTML-Anfragen über FlareSolverr (langsam aber zuverlässig)")
        fs_client = FlareSolverrClient(endpoint=fs_url, reporter=reporter)

    # EIN Client für Seiten und Bilder: Cookies, die der HybridClient von
    # FlareSolverr übernimmt (cf_clearance, RynGuard-Pass), müssen auch bei den
    # Bild-Downloads ankommen. Zwei Clients mit "gemeinsamem" httpx.Cookies
    # teilen sie nicht – httpx kopiert die Cookies beim Anlegen eines Clients.
    # Die Zeitlimits setzt jede Anfrage selbst (Seiten 30 s, Bilder 60 s).
    async with httpx.AsyncClient(**base_kwargs, timeout=60) as direct_client:
        client = direct_client
        if fs_client:
            await fs_client.open()
            client = HybridClient(
                direct_client, fs_client, reporter, headers,
                force_via_fs=not settings.flaresolverr_hybrid,
            )
        # Anmeldung an der Gallery, sobald eine Seite sie verlangt (core/login.py)
        client = LoginClient(client, settings.login_user, settings.login_password, reporter, headers)
        try:
            yield DownloadContext(
                client=client,
                dl_client=direct_client,
                headers=headers,
                reporter=reporter,
                abort=abort,
                rate_limiter=rl,
                parallel=settings.parallel,
                resolve_parallel=settings.resolve_parallel,
                download_delay_s=settings.download_delay_s,
            )
        finally:
            if fs_client:
                # Auch nach einem Abbruch die FlareSolverr-Session schließen;
                # die Anfrage selbst darf nicht mehr abgebrochen werden.
                await asyncio.shield(fs_client.close())


# ==========================
# Lauf 1: Struktur laden
# ==========================

def single_album(settings: JobSettings) -> AlbumInfo:
    """Das eine Album im Album-Modus (thumbnails.php): es landet direkt im Zielordner."""
    return AlbumInfo(
        name=settings.dest.name or urlparse(settings.url).netloc,
        thumb_url=settings.url,
        dest_folder=settings.dest,
    )


async def load_structure(
    settings: JobSettings, reporter: Reporter, abort: asyncio.Event,
) -> list[AlbumInfo] | None:
    """Lädt die Gallery-Struktur und meldet jedes Album (album_found).

    Gibt die Alben zurück; nach einem Abbruch None – die bis dahin gemeldeten
    Alben stehen dann trotzdem im Baum.
    """
    async def job() -> list[AlbumInfo]:
        if not settings.is_full_gallery:
            reporter.info("Album-Modus (thumbnails.php): ein Album, Ziel ist der Zielordner selbst.")
            album = single_album(settings)
            album.status = await asyncio.to_thread(album_status, album.dest_folder)
            reporter.album_found(album)
            return [album]

        reporter.info("Gallery-Modus erkannt (index.php) – lade Struktur …")
        try:
            async with open_session(settings, reporter, abort) as ctx:
                albums = await crawl_full_gallery(
                    settings.url, settings.dest, ctx.client, ctx.headers, reporter,
                    rate_limiter=ctx.rate_limiter,
                )
        except LoginFailed as exc:
            login_failed(reporter, exc)
            return []
        done = sum(1 for a in albums if a.status == "skip")
        reporter.info(
            f"✅ Struktur geladen: {len(albums)} Alben ({len(albums) - done} neu oder unvollständig, "
            f"{done} fertig). Im Baum auswählen, dann ⬇ Download."
        )
        return albums

    return await run_cancellable(job, reporter, abort)


# ==========================
# Lauf 2: Herunterladen
# ==========================

async def download_albums(
    settings: JobSettings, albums: list[AlbumInfo], reporter: Reporter, abort: asyncio.Event,
) -> None:
    """Lädt die übergebenen Alben herunter, in dieser Reihenfolge.

    Im Gallery-Modus behalten die Bilder ihre Originalnamen, und ein
    vollständiges Album bekommt eine .complete-Datei. Im Album-Modus heißen
    sie <Prefix>_001.jpg … (wie bisher ohne .complete).
    """
    use_index = not settings.is_full_gallery

    async def job() -> None:
        reporter.info(f"⬇ Download: {len(albums)} Album" + ("" if len(albums) == 1 else "s"))
        try:
            await download_all()
        except LoginFailed as exc:
            login_failed(reporter, exc)
            return
        if not abort.is_set():
            reporter.info("✅ Fertig.")

    async def download_all() -> None:
        async with open_session(settings, reporter, abort) as ctx:
            for number, album in enumerate(albums, 1):
                if abort.is_set():
                    break
                reporter.album_started(album, number, len(albums))
                reporter.info(f"▶ {album.breadcrumb} [{album.status}]")
                if ctx.rate_limiter:
                    reporter.info(f"  ⏱ Rate-Delay aktuell: {ctx.rate_limiter.current_delay}s")

                await asyncio.to_thread(long_path(album.dest_folder).mkdir, parents=True, exist_ok=True)
                ok = await download_album(
                    ctx, album.thumb_url, album.dest_folder,
                    prefix=settings.prefix if use_index else "", use_index=use_index,
                )
                if abort.is_set():
                    break

                if ok:
                    if not use_index:
                        await asyncio.to_thread(mark_album_complete, album.dest_folder)
                    reporter.info(f"✓ {album.name}")
                else:
                    reporter.error(f"⚠ Unvollständig: {album.name}")
                reporter.album_finished(album, ok)

    await run_cancellable(job, reporter, abort)
