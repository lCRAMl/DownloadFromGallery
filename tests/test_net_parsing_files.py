"""Bausteine ohne Netz: Header, Rate-Limiter, Parser, Datei- und Ordnernamen."""

import asyncio
import time
from pathlib import Path

import pytest

from core.files import (
    COMPLETE_MARKER, album_status, file_is_valid, image_filename, part_path, safe_dirname,
)
from core.models import AlbumProgress
from core.net import RateLimiter, make_headers, make_image_headers
from core.parsing import looks_like_full_image, make_soup, parse_display_links, parse_page_count


# ---- Header ---------------------------------------------------------------

def test_image_headers_look_like_an_img_request():
    page = make_headers()
    page["User-Agent"] = "FS-Browser/1.0"          # z.B. von FlareSolverr übernommen
    headers = make_image_headers(page, referer="https://x/displayimage.php?pid=1")

    assert headers["User-Agent"] == "FS-Browser/1.0"
    assert headers["Referer"] == "https://x/displayimage.php?pid=1"
    assert headers["Accept"].startswith("image/")
    assert "Upgrade-Insecure-Requests" not in headers
    if "Sec-Fetch-Dest" in headers:
        assert headers["Sec-Fetch-Dest"] == "image"
        assert "Sec-Fetch-User" not in headers


# ---- Rate-Limiter -----------------------------------------------------------

def test_rate_limiter_spaces_requests_across_all_workers():
    limiter = RateLimiter(initial=0.3)

    async def main():
        started = time.monotonic()
        await asyncio.gather(*(limiter.wait() for _ in range(3)))
        return time.monotonic() - started

    # drei gleichzeitige Aufrufer: der dritte startet zwei Abstände später
    assert asyncio.run(main()) >= 2 * 0.3 * 0.85 - 0.02


def test_rate_limiter_adapts():
    limiter = RateLimiter(initial=1.0)
    asyncio.run(limiter.failure())
    assert limiter.current_delay == 2.0
    asyncio.run(limiter.success())
    assert limiter.current_delay == 1.8


# ---- Parser -----------------------------------------------------------------

@pytest.mark.parametrize("src, expected", [
    ("albums/userpics/10001/kaya-1~1.jpg", True),
    ("albums/x/attends_and_performs.jpg", True),
    ("albums/x/normal_kaya.jpg", False),
    ("albums/x/thumb_kaya.jpg", False),
    ("themes/classic/images/end.png", False),
    ("images/icons/start.png", False),
    ("albums/x/end.png", False),
    ("albums/x/clip.gif", False),
])
def test_looks_like_full_image(src, expected):
    assert looks_like_full_image(src) is expected


def test_page_count_and_display_links():
    html = (
        '<td class="thumbnails"><a href="displayimage.php?pid=7">a</a></td>'
        '<a href="displayimage.php?pid=8">b</a><a href="displayimage.php?pid=7">dup</a>'
        '<a href="thumbnails.php?album=1&page=2">2</a><a href="thumbnails.php?album=1&page=12">12</a>'
    )
    soup = make_soup(html)
    seen: set[str] = set()

    assert parse_page_count(soup) == 12
    assert parse_display_links(soup, "https://x/g/thumbnails.php?album=1", seen) == [
        "https://x/g/displayimage.php?pid=7", "https://x/g/displayimage.php?pid=8",
    ]
    assert parse_display_links(soup, "https://x/g/thumbnails.php?album=1", seen) == []
    assert parse_page_count(make_soup("<p>keine Links</p>")) == 1


# ---- Dateien ----------------------------------------------------------------

def test_image_filename_album_mode_uses_display_position():
    assert image_filename("https://x/albums/a/IMG 1.JPG", 7, "img_", use_index=True) == "img_007.jpg"
    assert image_filename("https://x/albums/a/pic.png", 12, "test", use_index=True) == "test_012.png"


def test_image_filename_gallery_mode_keeps_original_name():
    assert image_filename("https://x/albums/a/kaya-1~1.jpg", 3, "", use_index=False) == "kaya-1~1.jpg"
    assert image_filename("https://x/albums/a/what%3F.jpg", 3, "", use_index=False) == "what_.jpg"


def test_safe_dirname():
    assert safe_dirname('  Premiere: "2004" / NY.  ') == "Premiere_ _2004_ _ NY"
    assert safe_dirname("   ") == "unnamed"


def test_part_path_and_skip_check(tmp_path):
    target = tmp_path / "img_001.jpg"
    assert part_path(target) == tmp_path / "img_001.jpg.part"
    assert not file_is_valid(target)
    target.write_bytes(b"x" * 100)
    assert not file_is_valid(target)          # zu klein
    target.write_bytes(b"x" * 2048)
    assert file_is_valid(target)


def test_album_status(tmp_path):
    folder = tmp_path / "Album"
    assert album_status(folder) == "new"
    folder.mkdir()
    assert album_status(folder) == "new"
    (folder / "1.jpg").write_bytes(b"x")
    assert album_status(folder) == "resume"
    (folder / COMPLETE_MARKER).touch()
    assert album_status(folder) == "skip"


# ---- Fortschritt ------------------------------------------------------------

def test_progress_complete_ignores_pages_without_image_but_not_server_failures():
    p = AlbumProgress(expected=5, resolved=5, found=4, no_image=1, downloaded=3, skipped=1)
    assert p.files_done == 5 and p.complete
    p.resolve_failed, p.no_image = 1, 0
    assert not p.complete
    assert not AlbumProgress(expected=1, resolved=1, no_image=1).complete


def test_job_settings_detects_gallery_mode():
    from core.models import JobSettings
    assert JobSettings("https://x/photo/index.php", Path(".")).is_full_gallery
    assert not JobSettings("https://x/photo/thumbnails.php?album=1", Path(".")).is_full_gallery
