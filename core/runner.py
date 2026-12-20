# runner.py
#
# Ein Lauf von Anfang bis Ende: Clients aufbauen, Gallery crawlen oder ein
# einzelnes Album nehmen, Album für Album herunterladen.
#
# Abbruch: Wird abort gesetzt (Stopp-Knopf oder zu viele Fehler), bricht
# run_job() den Lauf per Task-Cancel ab. Das erreicht auch laufende Anfragen
# und Wartezeiten von mehreren Minuten sofort; jeder Download räumt dabei
# seine .part-Datei weg.

from __future__ import annotations

import asyncio
from urllib.parse import urlparse

import httpx

from core.crawler import crawl_full_gallery
from core.downloader import DownloadContext, download_album
from core.files import long_path, mark_album_complete
from core.models import AlbumInfo, JobSettings, Reporter
from core.net import BROTLI_AVAILABLE, HTTP2_AVAILABLE, RateLimiter, get_profile, make_headers
from core.protection import FlareSolverrClient, HybridClient


async def run_job(settings: JobSettings, reporter: Reporter, abort: asyncio.Event) -> None:
    """Führt den Lauf aus, bis er fertig ist oder abort gesetzt wird."""
    job = asyncio.create_task(_run(settings, reporter, abort))
    stop = asyncio.create_task(abort.wait())
    try:
        await asyncio.wait({job, stop}, return_when=asyncio.FIRST_COMPLETED)
    except asyncio.CancelledError:
        job.cancel()
        stop.cancel()
        raise
    stop.cancel()

    if job.done():
        job.result()   # Ausnahmen des Laufs weiterreichen
        return

    job.cancel()
    try:
        await job
    except asyncio.CancelledError:
        pass
    reporter.warning("⏹ Abgebrochen.")


async def _run(settings: JobSettings, reporter: Reporter, abort: asyncio.Event) -> None:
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

    # Gemeinsamer Cookie-Jar zwischen Crawl- und Download-Client damit
    # Cookies die der HybridClient von FlareSolverr holt automatisch auch für
    # Bild-Downloads gelten.
    shared_cookies = httpx.Cookies()

    fs_client: FlareSolverrClient | None = None
    fs_url = settings.flaresolverr_url.strip()
    if fs_url:
        reporter.info(f"🛡 FlareSolverr API: {fs_url}")
        if settings.flaresolverr_hybrid:
            reporter.info("   Hybrid-Modus: erste Anfrage direkt, FlareSolverr nur bei Bot-Schutz")
        else:
            reporter.info("   Vollmodus: alle HTML-Anfragen über FlareSolverr (langsam aber zuverlässig)")
        fs_client = FlareSolverrClient(endpoint=fs_url, reporter=reporter)

    async with httpx.AsyncClient(**base_kwargs, timeout=30, cookies=shared_cookies) as direct_client, \
               httpx.AsyncClient(**base_kwargs, timeout=60, cookies=shared_cookies) as dl_client:
        client = direct_client
        if fs_client:
            await fs_client.open()
            client = HybridClient(
                direct_client, fs_client, reporter, headers,
                force_via_fs=not settings.flaresolverr_hybrid,
            )

        ctx = DownloadContext(
            client=client,
            dl_client=dl_client,
            headers=headers,
            reporter=reporter,
            abort=abort,
            rate_limiter=rl,
            parallel=settings.parallel,
            resolve_parallel=settings.resolve_parallel,
            download_delay_s=settings.download_delay_s,
        )
        try:
            if settings.is_full_gallery:
                await _run_gallery(settings, ctx)
            else:
                await _run_album(settings, ctx)
        finally:
            if fs_client:
                # Auch nach einem Abbruch die FlareSolverr-Session schließen;
                # die Anfrage selbst darf nicht mehr abgebrochen werden.
                await asyncio.shield(fs_client.close())

    if not abort.is_set():
        reporter.info("✅ Fertig.")


async def _run_gallery(settings: JobSettings, ctx: DownloadContext) -> None:
    reporter = ctx.reporter
    reporter.info("Gallery-Modus erkannt (index.php)")
    albums = await crawl_full_gallery(
        settings.url, settings.dest, ctx.client, ctx.headers, reporter, rate_limiter=ctx.rate_limiter
    )

    if settings.dry_run:
        reporter.info("Dry-Run – kein Download.")
        return

    to_process = [a for a in albums if a.status != "skip"]
    reporter.info(
        f"{len(albums)} Alben: {len(to_process)} neu/resume, {len(albums) - len(to_process)} übersprungen"
    )

    for number, album in enumerate(to_process, 1):
        if ctx.abort.is_set():
            break
        reporter.album_started(album, number, len(to_process))
        reporter.info(f"▶ {album.breadcrumb} [{album.status}]")
        if ctx.rate_limiter:
            reporter.info(f"  ⏱ Rate-Delay aktuell: {ctx.rate_limiter.current_delay}s")

        ok = await download_album(ctx, album.thumb_url, album.dest_folder, use_index=False)
        if ctx.abort.is_set():
            break

        if ok:
            await asyncio.to_thread(mark_album_complete, album.dest_folder)
            reporter.info(f"✓ {album.name}")
        else:
            reporter.error(f"⚠ Unvollständig: {album.name}")
        reporter.album_finished(album, ok)


async def _run_album(settings: JobSettings, ctx: DownloadContext) -> None:
    reporter = ctx.reporter
    reporter.info("Album-Modus (thumbnails.php)")
    if settings.dry_run:
        reporter.info("Dry-Run – kein Download.")
        return
    await asyncio.to_thread(long_path(settings.dest).mkdir, parents=True, exist_ok=True)

    album = AlbumInfo(
        name=settings.dest.name or urlparse(settings.url).netloc,
        thumb_url=settings.url,
        dest_folder=settings.dest,
    )
    reporter.album_found(album)          # damit der Baum auch hier den Ordner zeigt
    reporter.album_started(album, 1, 1)
    ok = await download_album(ctx, settings.url, settings.dest, prefix=settings.prefix, use_index=True)
    if not ctx.abort.is_set():
        reporter.album_finished(album, ok)
