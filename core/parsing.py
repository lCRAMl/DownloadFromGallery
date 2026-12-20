# parsing.py
#
# Reine Funktionen über Coppermine-HTML: Seitenzahl, Links auf Display-Seiten,
# ob eine Bild-URL das Vollbild ist. Kein Netzwerk – deshalb ohne Server testbar.

from __future__ import annotations

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

# Dateinamen / Pfad-Fragmente die auf ein Platzhalter-Bild hinweisen
# (case-insensitive, wird gegen den vollen src-Pfad geprüft)
PLACEHOLDER_SRCS = (
    "thumb_nopic",
    "nopic",
    "no_pic",
    "no-pic",
    "nophoto",
    "no_photo",
    "no-photo",
    "missing",
    "placeholder",
    "not_found",
    "notfound",
    "image_not_available",
    "unavailable",
    "default_image",
    "blank",
    "spacer",
)

_ICON_DIRS = ("images/icons/", "images/icons\\", "/icons/", "themes/", "css/")

# Diese Navigations-Icons existieren als start.png, end.png usw.
# WICHTIG: nur ganzer Stem zählt – sonst werden Dateien wie
# "attends_and_performs.jpg" fälschlich geblockt (enthält "end").
_EXACT_STEMS = {
    "start", "prev", "next", "end",
    "tab_left", "tab_right", "tab_first", "tab_last",
    "spacer", "blank", "pixel", "dot", "arrow",
    "logo", "banner", "button", "icon", "sprite",
    "close", "search", "menu", "nav",
    "header", "footer", "placeholder", "missing", "avatar",
}

# Coppermine speichert Vorschauen als "thumb_X.jpg" und mittlere
# Versionen als "normal_X.jpg" – diese sollen geblockt werden.
VARIANT_PREFIXES = ("thumb_", "normal_", "intermediate_", "small_", "tn_")

# SUBSTRING-Treffer NUR für eindeutige Begriffe die in echten
# Galerie-Dateinamen nie vorkommen würden
_BLOCKED_SUBSTRINGS = ("placeholder", "watermark", "no_pic", "nopic")


def looks_like_full_image(src: str) -> bool:
    if not src:
        return False
    lower = src.lower()
    if not lower.endswith((".jpg", ".jpeg", ".png", ".webp")):
        return False

    # Pfad-Segmente auf bekannte UI/Icon-Verzeichnisse prüfen
    path_lower = lower.split("?")[0]
    if any(d in path_lower for d in _ICON_DIRS):
        return False

    # Nur Dateiname prüfen, nicht den gesamten Pfad
    filename = path_lower.split("/")[-1]
    stem = filename.rsplit(".", 1)[0]   # Dateiname ohne Endung

    if stem in _EXACT_STEMS:
        return False
    if any(stem.startswith(p) for p in VARIANT_PREFIXES):
        return False
    if any(x in stem for x in _BLOCKED_SUBSTRINGS):
        return False
    return True


def is_placeholder(src: str) -> bool:
    """True wenn src EXPLIZIT ein bekanntes Platzhalter-Muster enthält."""
    if not src:
        return False
    lower = src.lower()
    return any(p in lower for p in PLACEHOLDER_SRCS)


def parse_page_count(soup: BeautifulSoup) -> int:
    """Höchste page=N in den Links der Seite, mindestens 1."""
    pages = []
    for a in soup.find_all("a", href=True):
        m = re.search(r"[?&]page=(\d+)", str(a["href"]))
        if m:
            pages.append(int(m.group(1)))
    return max(pages) if pages else 1


def parse_display_links(soup: BeautifulSoup, page_url: str, seen: set[str]) -> list[str]:
    """Links auf Display-Seiten (displayimage.php?pid=…) einer Thumbnail-Seite.

    URLs aus seen werden übersprungen; neue werden in seen eingetragen.
    """
    found = []
    for td in soup.find_all("td", class_=lambda c: c and "thumbnails" in c):
        a = td.find("a", href=True)
        if a:
            full = urljoin(page_url, a["href"].strip())
            if full not in seen:
                seen.add(full)
                found.append(full)
    for a in soup.select("a[href*='displayimage.php?pid=']"):
        full = urljoin(page_url, a["href"])
        if full not in seen:
            seen.add(full)
            found.append(full)
    return found


def make_soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")
