# resolver.py
#
# Löst eine Display-Seite (displayimage.php?pid=…) zur URL des Vollbilds auf.
# Das Ergebnis sagt auch, WARUM es nicht geklappt hat – davon hängt ab, wie
# oft der Downloader es noch versucht (vorübergehend: geduldig, dauerhaft: kurz).

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from enum import Enum
from urllib.parse import urljoin

import httpx

from core.login import LoginFailed
from core.protection import FlareSolverrError, detect_protection
from core.net import RETRY_STATUS_CODES, RateLimiter, has_db_error
from core.parsing import VARIANT_PREFIXES, is_placeholder, looks_like_full_image, make_soup


class Resolve(Enum):
    FOUND       = "found"        # URL des Vollbilds gefunden
    PLACEHOLDER = "placeholder"  # Seite zeigt explizit ein Platzhalter-Bild → kein Retry
    TRANSIENT   = "transient"    # Netz, Timeout, 5xx/429, DB-Überlastung → geduldig wiederholen
    BLOCKED     = "blocked"      # Bot-Schutz (Cloudflare, RynGuard) → kurz wiederholen
    NOT_FOUND   = "not_found"    # 4xx oder kein Bild erkannt → kurz wiederholen


@dataclass(frozen=True)
class ResolveResult:
    status: Resolve
    url: str | None = None
    reason: str = ""


async def check_img_candidate(src: str, client, headers: dict, base_url: str = "") -> str | None:
    """Prüft per HEAD (bzw. GET bei 405), ob src ein echtes Bild ist."""
    if not src:
        return None
    full_url = urljoin(base_url, src.strip()) if base_url else src.strip()
    if not looks_like_full_image(full_url):
        return None
    try:
        r = await client.head(full_url, headers=headers, timeout=10, follow_redirects=True)
        if r.status_code == 405:
            r = await client.get(full_url, headers=headers, timeout=10, follow_redirects=True)
        if r.status_code == 200 and r.headers.get("content-type", "").startswith("image"):
            if int(r.headers.get("content-length", 0) or 0) < 512:
                return None
            return full_url
    except LoginFailed:
        raise
    except Exception:
        pass
    return None


async def _get_img_from_candidate_page(page_url: str, client, headers: dict) -> str | None:
    """Sucht das Bild auf einer Popup-/Vollbild-Seite (fullsize=1 o.ä.)."""
    try:
        r = await client.get(page_url, headers=headers, timeout=30)
        r.raise_for_status()
    except LoginFailed:
        raise
    except Exception:
        return None
    soup = await asyncio.to_thread(make_soup, r.text)
    for img_tag in soup.find_all("img"):
        src = img_tag.get("src") or img_tag.get("data-src")
        if src:
            full_url = urljoin(page_url, src.strip())
            if looks_like_full_image(full_url):
                return full_url
    img_srcset = soup.find("img", srcset=True)
    if img_srcset:
        for part in img_srcset["srcset"].split(","):
            full_url = urljoin(page_url, part.strip().split()[0])
            if looks_like_full_image(full_url):
                return full_url
    meta_og = soup.find("meta", property="og:image")
    if meta_og and meta_og.get("content"):
        full_url = urljoin(page_url, meta_og["content"].strip())
        if looks_like_full_image(full_url):
            return full_url
    any_img = soup.find("img", src=re.compile(r"/?albums/"))
    if any_img:
        full_url = urljoin(page_url, any_img.get("src", "").strip())
        if looks_like_full_image(full_url):
            return full_url
    return None


async def resolve_display_page(
    display_url: str,
    client,
    headers: dict,
    rate_limiter: RateLimiter | None = None,
) -> ResolveResult:
    """Lädt die Display-Seite und sucht darauf die URL des Vollbilds."""
    if rate_limiter:
        await rate_limiter.wait()
    try:
        r = await client.get(display_url, headers=headers, timeout=30)
    except (httpx.TransportError, FlareSolverrError) as e:
        if rate_limiter:
            await rate_limiter.failure()
        return ResolveResult(Resolve.TRANSIENT, reason=str(e).strip() or type(e).__name__)
    except LoginFailed:
        raise
    except Exception as e:
        return ResolveResult(Resolve.TRANSIENT, reason=str(e).strip() or type(e).__name__)

    html = r.text or ""
    kind = detect_protection(r.status_code, html, dict(r.headers), str(r.url))
    if kind:
        if rate_limiter:
            await rate_limiter.failure()
        return ResolveResult(Resolve.BLOCKED, reason=f"{kind}-Schutz (HTTP {r.status_code})")
    if r.status_code in RETRY_STATUS_CODES:
        if rate_limiter:
            await rate_limiter.failure()
        return ResolveResult(Resolve.TRANSIENT, reason=f"HTTP {r.status_code}")
    if not r.is_success:
        return ResolveResult(Resolve.NOT_FOUND, reason=f"HTTP {r.status_code} {r.reason_phrase}")
    if has_db_error(html):
        if rate_limiter:
            await rate_limiter.failure()
        return ResolveResult(Resolve.TRANSIENT, reason="DB-Überlastung")
    if rate_limiter:
        await rate_limiter.success()

    url = await find_fullres_url(html, display_url, client, headers)
    if url is _PLACEHOLDER:
        return ResolveResult(Resolve.PLACEHOLDER, reason="Platzhalter-Bild")
    if url:
        return ResolveResult(Resolve.FOUND, url=url)
    return ResolveResult(Resolve.NOT_FOUND, reason="kein Bild auf der Seite erkannt")


# Rückgabe von find_fullres_url für "Seite zeigt ein Platzhalter-Bild"
_PLACEHOLDER = object()


async def find_fullres_url(html: str, display_url: str, client, headers: dict):
    """
    Sucht in der geladenen Display-Seite die URL des Vollbilds.

    Gibt zurück:
      - str          → aufgelöste Full-Res URL
      - _PLACEHOLDER → Platzhalter-Bild EXPLIZIT erkannt
      - None         → kein Bild gefunden
    """
    soup = await asyncio.to_thread(make_soup, html)

    # ── Platzhalter-Erkennung (nur explizite Platzhalter → kein Retry) ──
    # Prüfe NUR die primären Bild-Container, nicht alle Tags.
    for selector_fn in [
        lambda s: s.find("img", id="fullsize_image"),
        lambda s: s.find("img", class_=lambda c: c and "image" in c.split()),
        lambda s: s.find("td", class_="display_media") and
                  s.find("td", class_="display_media").find("img"),
    ]:
        tag = selector_fn(soup)
        if tag and hasattr(tag, "get"):
            src = tag.get("src") or tag.get("data-src") or ""
            if is_placeholder(src):
                return _PLACEHOLDER
            # Wenn das primäre Bild-Tag eine echte albums/-URL hat,
            # direkt zurückgeben ohne weiteren HEAD-Check
            if src and "albums/" in src.lower() and looks_like_full_image(src):
                return urljoin(display_url, src.strip())

    # ── Normale Auflösungs-Kaskade ─────────────────────────────────────
    for a in soup.find_all("a", onclick=True):
        onclick = a.get("onclick", "")
        m = re.search(r"(?:MM_openBrWindow|window\.open)\(\s*['\"]([^'\"]*fullsize=1[^'\"]*)['\"]", onclick)
        if m:
            img = await _get_img_from_candidate_page(urljoin(display_url, m.group(1)), client, headers)
            if img:
                return img
    for a in soup.find_all("a", href=True):
        href = a.get("href", "")
        if any(x in href for x in ("fullsize=1", "view=popup", "size=original")):
            img = await _get_img_from_candidate_page(urljoin(display_url, href), client, headers)
            if img:
                return img
    for selector_fn in [
        lambda s: s.find("img", id="fullsize_image"),
        lambda s: s.find("img", class_=lambda c: c and "image" in c.split()),
    ]:
        tag = selector_fn(soup)
        if tag:
            candidate = await check_img_candidate(
                tag.get("src") or tag.get("data-src"), client, headers, display_url
            )
            if candidate:
                return candidate
    img_srcset = soup.find("img", srcset=True)
    if img_srcset:
        for part in img_srcset.get("srcset", "").split(","):
            candidate = await check_img_candidate(part.strip().split()[0], client, headers, display_url)
            if candidate:
                return candidate
    meta_og = soup.find("meta", property="og:image")
    if meta_og and meta_og.get("content"):
        candidate = await check_img_candidate(meta_og["content"], client, headers, display_url)
        if candidate:
            return candidate
    # albums/-Bilder: direkt vertrauen wenn looks_like_full_image bestanden,
    # keinen HEAD-Check mehr machen (spart Requests, behebt Fehldiagnosen)
    any_img = soup.find("img", src=re.compile(r"/?albums/"))
    if any_img:
        src = (any_img.get("src") or any_img.get("data-src", "")).strip()
        if src and looks_like_full_image(src):
            return urljoin(display_url, src)
    for tag in soup.find_all("img"):
        src = tag.get("src") or tag.get("data-src")
        if src and "albums/" in src.lower() and looks_like_full_image(src):
            return urljoin(display_url, src.strip())

    # ── Erweiterter Fallback für Themes ohne <img>-Tag ─────────────────
    # Einige Coppermine-Themes binden das Bild nur als <a href="albums/...">
    # ein oder verstecken die URL in data-Attributen oder JavaScript.
    #
    # 1. Suche in <a href>-Anchoren nach Bild-URLs:
    for a in soup.find_all("a", href=True):
        href = a.get("href", "").strip()
        if "albums/" in href.lower() and looks_like_full_image(href):
            return urljoin(display_url, href)

    # 2. Suche in beliebigen Attributen aller Tags nach albums/-Pfaden:
    for tag in soup.find_all(True):
        for attr_val in tag.attrs.values():
            if isinstance(attr_val, str) and "albums/" in attr_val.lower() \
                    and looks_like_full_image(attr_val):
                return urljoin(display_url, attr_val.strip())

    # 3. Regex über rohen HTML-Text (fängt JS-eingebettete URLs, z.B.
    #    "fullsize_image_link":"albums/...jpg" oder background-image URLs):
    m = re.search(
        r'(?:["\'(]|^|\s)((?:https?://[^"\'\s<>()]+/)?albums/[^"\'\s<>()]+\.(?:jpe?g|png|webp))',
        html, re.IGNORECASE,
    )
    if m and looks_like_full_image(m.group(1)):
        return urljoin(display_url, m.group(1))

    # 4. Coppermine-spezifischer Fallback:
    #    Wenn nur "normal_X" / "thumb_X" / "intermediate_X" Varianten auf
    #    der Seite sind, gibt es das Original im selben Verzeichnis ohne
    #    diesen Präfix. URL konstruieren und per HEAD-Anfrage validieren.
    #
    #    Beispiel: 'albums/userpics/10001/normal_kaya-1~1.jpg'
    #         →   'albums/userpics/10001/kaya-1~1.jpg'
    derived_candidates: list[str] = []
    for tag in soup.find_all("img"):
        src = (tag.get("src") or tag.get("data-src") or "").strip()
        if not src or "albums/" not in src.lower() or "/" not in src:
            continue
        directory, _, fname = src.rpartition("/")
        fname_lower = fname.lower()
        for prefix in VARIANT_PREFIXES:
            if fname_lower.startswith(prefix):
                full_url = urljoin(display_url, directory + "/" + fname[len(prefix):])
                if full_url not in derived_candidates:
                    derived_candidates.append(full_url)
                break

    for candidate_url in derived_candidates:
        verified = await check_img_candidate(candidate_url, client, headers, display_url)
        if verified:
            return verified

    return None
