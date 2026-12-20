# crawler.py
#
# Läuft durch die Gallery: Kategorien und Alben ab index.php, und je Album
# alle Thumbnail-Seiten, um die Display-Seiten der Bilder zu sammeln.

from __future__ import annotations

import asyncio
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup

from core.files import album_status, fit_path, safe_dirname
from core.models import AlbumInfo, Reporter
from core.net import RateLimiter, fetch_text
from core.parsing import make_soup, parse_display_links, parse_page_count


def build_page_url(base_url: str, page: int) -> str:
    parsed = urlparse(base_url)
    params = parse_qs(parsed.query, keep_blank_values=True)
    params["page"] = [str(page)]
    new_query = urlencode({k: v[0] for k, v in params.items()})
    return urlunparse(parsed._replace(query=new_query))


# ==========================
# Display-Seiten eines Albums
# ==========================

async def collect_display_pages(
    thumb_url: str,
    client,
    headers: dict,
    reporter: Reporter,
    rate_limiter: RateLimiter | None = None,
) -> list[str]:
    """Alle Display-Seiten eines Albums, in der Reihenfolge der Thumbnails.

    Seite 1 wird nur einmal geladen: aus ihr kommen die Seitenzahl und die
    ersten Links. (Früher holte count_pages() sie und collect_display_pages()
    gleich noch einmal – im FlareSolverr-Vollmodus 10–30 s extra je Album.)
    """
    first_html = await fetch_text(client, thumb_url, headers, reporter, rate_limiter=rate_limiter)
    if not first_html:
        return []

    seen: set[str] = set()
    first_soup = await asyncio.to_thread(make_soup, first_html)
    pages = parse_page_count(first_soup)
    reporter.info(f"Seiten: {pages}")
    result = parse_display_links(first_soup, thumb_url, seen)

    async def load(page: int) -> BeautifulSoup | None:
        html = await fetch_text(client, build_page_url(thumb_url, page), headers, reporter,
                                rate_limiter=rate_limiter)
        return await asyncio.to_thread(make_soup, html) if html else None

    page_numbers = range(2, pages + 1)
    if rate_limiter:
        # Aggressiver Server: Thumbnail-Seiten nacheinander laden
        soups = [await load(p) for p in page_numbers]
    else:
        soups = await asyncio.gather(*(load(p) for p in page_numbers))

    # Erst nach dem Laden auswerten, damit die Reihenfolge der Seiten bleibt
    for page, soup in zip(page_numbers, soups):
        if soup is not None:
            result.extend(parse_display_links(soup, build_page_url(thumb_url, page), seen))
    return result


# ==========================
# Gallery Crawler
# ==========================

# Alben mit diesen IDs werden immer übersprungen (Sonder-Alben von Coppermine)
_SKIP_ALBUM_IDS: set[str] = {"lastup", "lastcom", "topn", "toprated", "search", "newest"}

# Kategorie-Namen die Coppermine als Navigations-Links rendert und die
# keine echten Kategorien sind – werden übersprungen (case-insensitive)
_SKIP_CAT_NAMES: set[str] = {
    "album list", "albumlist", "home", "start", "main", "index",
    "all albums", "alle alben", "categories", "kategorien",
    "captures", "screencaptures", "screencaps", "screen captures",
    "screeencaps",
}

# Wörter die, wenn sie im Kategorienamen vorkommen, zum Überspringen führen
_SKIP_CAT_CONTAINS: set[str] = {"captures", "screencap"}

# Bekannte Container-Klassen für Kategorie-Links
_CAT_CONTAINER_CLASSES = ("catlink", "cat-title", "cat_title", "category-title")


def _get_album_id(href: str, base: str) -> str | None:
    """Extrahiert album=X aus einem href, gibt None zurück wenn ungültig."""
    full   = urljoin(base, href)
    params = parse_qs(urlparse(full).query)
    aid    = params.get("album", [""])[0]
    if not aid or aid in _SKIP_ALBUM_IDS:
        return None
    return aid


def extract_cat_links(soup: BeautifulSoup, base_url: str) -> list[tuple[str, str]]:
    """
    Extrahiert Kategorie-Links aus allen bekannten Coppermine-Theme-Strukturen:
      - span.catlink > a       (klassisches Coppermine)
      - div.catlink > a        (modernes Theme, z.B. elizabetholsen.org)
      - div.cat-title > a      (custom Theme, z.B. elizabeth-olsen.com)
      - Fallback: alle a[href*='index.php?cat='] die keiner der obigen Strukturen angehören

    Fallback-Kette für den Namen:
      1. a.get_text()              – direkter Linktext
      2. img[alt] im <a>          – wenn Bild statt Text verwendet wird
      3. Text im Container außerhalb des <a>
      4. title-Attribut des <a>
    """
    results:    list[tuple[str, str]] = []
    seen_hrefs: set[str]              = set()

    def _extract_name(container, a_tag) -> str:
        name = a_tag.get_text(strip=True)
        if not name:
            img = a_tag.find("img")
            name = img.get("alt", "").strip() if img else ""
        if not name:
            name = container.get_text(strip=True).replace(a_tag.get_text(strip=True), "").strip()
        if not name:
            name = a_tag.get("title", "").strip()
        return safe_dirname(name or "category")

    def _add(full_url: str, name: str) -> None:
        if full_url in seen_hrefs:
            return
        lower = name.lower()
        if lower in _SKIP_CAT_NAMES:
            return
        if any(word in lower for word in _SKIP_CAT_CONTAINS):
            return
        seen_hrefs.add(full_url)
        results.append((full_url, name))

    for cls in _CAT_CONTAINER_CLASSES:
        for container in soup.find_all(
            lambda tag, c=cls: tag.name in ("span", "div", "td", "li") and c in tag.get("class", [])
        ):
            a = container.find("a", href=True)
            if not a:
                continue
            href = str(a["href"])
            if "index.php" not in href or "cat=" not in href:
                continue
            _add(urljoin(base_url, href), _extract_name(container, a))

    # Fallback: alle index.php?cat= Links – nur wenn die bekannten
    # Strukturen gar nichts geliefert haben
    if not results:
        for a in soup.find_all("a", href=True):
            href = str(a["href"])
            if "index.php" not in href or "cat=" not in href:
                continue
            full = urljoin(base_url, href)
            if full in seen_hrefs:
                continue
            _add(full, safe_dirname(a.get_text(strip=True) or a.get("title", "") or "category"))

    return results


async def crawl_full_gallery(
    index_url: str,
    dest_root: Path,
    client,
    headers: dict,
    reporter: Reporter,
    rate_limiter: RateLimiter | None = None,
) -> list[AlbumInfo]:
    """
    Rekursiver Gallery-Crawler:
      - Hauptseite (index.php): NUR index.php?cat= Links verfolgen,
        thumbnails.php?album= auf der Hauptseite werden IGNORIERT.
      - Kategorie-Seiten: rekursiv alle index.php?cat= und thumbnails.php?album=
        verarbeiten, beliebig tief verschachtelt.
      - Für jede Kategorie-Ebene wird ein gleichnamiger Ordner angelegt.
    """
    albums:      list[AlbumInfo] = []
    seen_albums: set[str]        = set()   # bereits verarbeitete album-IDs
    seen_cats:   set[str]        = set()   # bereits besuchte Kategorie-URLs

    async def crawl_category(cat_url: str, path_parts: list[str]) -> None:
        """
        Verarbeitet eine Kategorie-Seite inkl. aller Folgeseiten (Paginierung).
        path_parts = Ordner-Pfad relativ zu dest_root, z.B. ["Musik", "Rock", "2023"]
        """
        if cat_url in seen_cats:
            return
        seen_cats.add(cat_url)
        reporter.category_started(list(path_parts))

        html = await fetch_text(client, cat_url, headers, reporter, rate_limiter=rate_limiter)
        if not html:
            return
        soup = await asyncio.to_thread(make_soup, html)

        # Eigene cat= ID ermitteln um Paginierung von echten Subkategorien zu trennen
        own_cat_id = parse_qs(urlparse(cat_url).query).get("cat", [""])[0]

        # ── 1. Links klassifizieren: Paginierung vs. echte Unterkategorien ──
        sub_cats:   list[tuple[str, str]] = []
        next_pages: list[str]             = []

        for full, name in extract_cat_links(soup, cat_url):
            if full in seen_cats:
                continue
            params   = parse_qs(urlparse(full).query)
            link_cat = params.get("cat", [""])[0]
            has_page = "page" in params

            if link_cat == own_cat_id and has_page:
                next_pages.append(full)
            elif link_cat != own_cat_id:
                sub_cats.append((full, name))

        # Paginierungs-Links die nicht in span.catlink stehen (plain nav-links)
        for a in soup.find_all("a", href=True):
            href = str(a["href"])
            if "index.php" not in href or "cat=" not in href:
                continue
            full = urljoin(cat_url, href)
            if full in seen_cats:
                continue
            params   = parse_qs(urlparse(full).query)
            link_cat = params.get("cat", [""])[0]
            has_page = "page" in params
            if link_cat == own_cat_id and has_page and full not in next_pages:
                next_pages.append(full)

        # ── 2. Alben auf DIESER Seite sammeln ───────────────────────────────
        for td in soup.find_all("td", class_=lambda c: c and "tableh2" in c.split()):
            span = td.find("span", class_=lambda c: c and "alblink" in c.split())
            if not span:
                continue
            a = span.find("a", href=True)
            if not a:
                continue

            href = str(a["href"])
            if "thumbnails.php" not in href or "album=" not in href:
                continue

            album_id = _get_album_id(href, cat_url)
            if not album_id or album_id in seen_albums:
                continue
            seen_albums.add(album_id)

            title_text = a.get_text(strip=True)
            if not title_text:
                reporter.info(f"  SKIP (kein Titel): album={album_id}")
                continue

            album_name = safe_dirname(title_text)
            folder     = fit_path(dest_root.joinpath(*path_parts, album_name))
            status     = await asyncio.to_thread(album_status, folder)

            info = AlbumInfo(
                name=album_name,
                thumb_url=urljoin(cat_url, f"thumbnails.php?album={album_id}"),
                dest_folder=folder,
                path_parts=list(path_parts),
                status=status,
            )
            albums.append(info)
            reporter.album_found(info)
            reporter.info(f"[{status.upper()}] {info.breadcrumb}")

        # ── 3. Folgeseiten der gleichen Kategorie (kein neuer Ordner) ───────
        for page_url in next_pages:
            await crawl_category(page_url, path_parts)  # gleiche path_parts!

        # ── 4. Echte Unterkategorien rekursiv absteigen (neuer Ordner) ──────
        for sub_url, sub_name in sub_cats:
            await crawl_category(sub_url, path_parts + [sub_name])

    # ── Hauptseite: NUR Kategorien verfolgen, keine Alben ───────────────
    html = await fetch_text(client, index_url, headers, reporter, rate_limiter=rate_limiter)
    if not html:
        return albums

    soup = await asyncio.to_thread(make_soup, html)
    top_cats = [
        (full, name) for full, name in extract_cat_links(soup, index_url)
        if full != index_url and full not in seen_cats
    ]

    if not top_cats:
        reporter.error("Keine Kategorien (index.php?cat=) auf der Hauptseite gefunden!")
        return albums

    reporter.info(f"{len(top_cats)} Top-Kategorien gefunden, starte rekursiven Crawl ...")
    for cat_url, cat_name in top_cats:
        await crawl_category(cat_url, [cat_name])

    reporter.info(f"Gallery gecrawlt: {len(albums)} Alben in {len(seen_cats)} Kategorien.")
    return albums
