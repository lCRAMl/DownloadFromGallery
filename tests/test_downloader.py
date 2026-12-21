"""Ende-zu-Ende gegen den Test-Server aus conftest.py: Pipeline, Wiederholungen, Abbruch."""

import asyncio
import time

import pytest

from core import downloader
from core.files import COMPLETE_MARKER, verify_image
from core.models import SLOT_FAILED, SLOT_OK, SLOT_SKIPPED, JobSettings
from core.runner import download_albums, load_structure
from tests.conftest import make_jpeg


def settings_for(url, dest, **kw) -> JobSettings:
    base = dict(url=url, dest=dest, prefix="img_", parallel=2, resolve_parallel=1,
                download_delay_s=0.0, rate_limit_s=0.0)
    base.update(kw)
    return JobSettings(**base)


def run(settings, reporter, abort_after: float | None = None, timeout: float = 30, pick=None):
    """Struktur laden, dann herunterladen – wie die zwei Knöpfe im Fenster.

    pick wählt aus den geladenen Alben; ohne pick die Vorauswahl des Fensters
    (neue und unvollständige). Gibt die geladenen Alben zurück.
    """
    async def main():
        abort = asyncio.Event()

        async def both():
            albums = await load_structure(settings, reporter, abort) or []
            chosen = pick(albums) if pick else [a for a in albums if a.status in ("new", "resume")]
            await download_albums(settings, chosen, reporter, abort)
            return albums

        task = asyncio.create_task(both())
        if abort_after is not None:
            await asyncio.sleep(abort_after)
            abort.set()
        return await asyncio.wait_for(task, timeout)
    return asyncio.run(main())


@pytest.fixture
def fast_retries(monkeypatch):
    monkeypatch.setattr(downloader, "PERMANENT_WAIT", 0.01)
    monkeypatch.setattr(downloader, "RETRY_BASE_WAIT", 0.01)


def test_album_mode_downloads_every_image(gallery, reporter, tmp_path):
    run(settings_for(gallery.album_url, tmp_path), reporter)

    for index in range(1, 7):
        image = tmp_path / f"img_{index:03d}.jpg"
        assert image.exists() and verify_image(image)
        assert image.read_bytes() == make_jpeg(index)
    assert not list(tmp_path.glob("*.part"))
    assert len([e for e in reporter.names("slot_finished") if e[3] == SLOT_OK]) == 6
    final = reporter.names("progress")[-1][1]
    assert (final.expected, final.downloaded, final.files_done) == (6, 6, 6)
    assert "✅ Fertig." in reporter.texts()


def test_first_thumbnail_page_is_loaded_only_once(gallery, reporter, tmp_path):
    run(settings_for(gallery.album_url, tmp_path), reporter)

    assert gallery.requests["/gallery/thumbnails.php?album=1"] == 1
    assert gallery.requests["/gallery/thumbnails.php?album=1&page=1"] == 0
    assert gallery.requests["/gallery/thumbnails.php?album=1&page=2"] == 1


def test_downloads_start_while_urls_are_still_resolving(gallery, reporter, tmp_path):
    gallery.pids = list(range(1, 9))
    gallery.resolve_delay = 0.1

    run(settings_for(gallery.album_url, tmp_path), reporter)

    names = [e[0] for e in reporter.events]
    first_download = names.index("slot_started")
    all_resolved = next(i for i, e in enumerate(reporter.events)
                        if e[0] == "progress" and e[1].resolved == e[1].expected)
    assert first_download < all_resolved


def test_missing_image_is_given_up_after_three_attempts(gallery, reporter, tmp_path, fast_retries):
    gallery.images = {2: "404"}

    started = time.monotonic()
    run(settings_for(gallery.album_url, tmp_path), reporter)

    assert time.monotonic() - started < 10
    assert gallery.requests["/gallery/albums/a/2.jpg"] == downloader.MAX_PERMANENT_ATTEMPTS
    assert not (tmp_path / "img_002.jpg").exists()
    assert (tmp_path / "img_003.jpg").exists()
    final = reporter.names("progress")[-1][1]
    assert (final.downloaded, final.failed) == (5, 1)
    assert any(e[3] == SLOT_FAILED and e[2] == "img_002.jpg" for e in reporter.names("slot_finished"))


def test_html_instead_of_image_is_not_saved(gallery, reporter, tmp_path, fast_retries):
    gallery.images = {1: "html"}

    run(settings_for(gallery.album_url, tmp_path), reporter)

    assert not (tmp_path / "img_001.jpg").exists()
    assert "Kein Bild geliefert" in reporter.texts()


def test_server_busy_is_retried(gallery, reporter, tmp_path, fast_retries):
    gallery.images = {3: "503-once"}

    run(settings_for(gallery.album_url, tmp_path), reporter)

    assert gallery.requests["/gallery/albums/a/3.jpg"] == 2
    assert verify_image(tmp_path / "img_003.jpg")


def test_existing_file_is_skipped_without_request(gallery, reporter, tmp_path):
    (tmp_path / "img_001.jpg").write_bytes(make_jpeg(1))

    run(settings_for(gallery.album_url, tmp_path), reporter)

    assert gallery.requests["/gallery/albums/a/1.jpg"] == 0
    assert any(e[3] == SLOT_SKIPPED for e in reporter.names("slot_finished"))
    assert reporter.names("progress")[-1][1].skipped == 1


def test_stop_ends_running_download_and_leaves_no_part_file(gallery, reporter, tmp_path):
    gallery.pids = [1]
    gallery.images = {1: "slow"}          # hängt 5 s mitten im Bild

    started = time.monotonic()
    run(settings_for(gallery.album_url, tmp_path), reporter, abort_after=1.0)

    assert time.monotonic() - started < 3
    assert not list(tmp_path.glob("*.part"))
    assert not (tmp_path / "img_001.jpg").exists()
    assert "Abgebrochen" in reporter.texts()


def test_stop_interrupts_long_retry_wait(gallery, reporter, tmp_path, monkeypatch):
    monkeypatch.setattr(downloader, "RETRY_BASE_WAIT", 60.0)
    gallery.pids = [1]
    gallery.images = {1: "503-once"}

    started = time.monotonic()
    run(settings_for(gallery.album_url, tmp_path), reporter, abort_after=1.0)

    assert time.monotonic() - started < 3


def test_gallery_mode_crawls_and_marks_album_complete(gallery, reporter, tmp_path):
    run(settings_for(gallery.index_url, tmp_path), reporter)

    album_dir = tmp_path / "Cat One" / "Album One"
    assert (album_dir / COMPLETE_MARKER).exists()
    assert sorted(p.name for p in album_dir.glob("*.jpg")) == [f"{n}.jpg" for n in range(1, 7)]
    found = reporter.names("album_found")
    assert [a[1].name for a in found] == ["Album One"]
    assert [e[1] for e in reporter.names("category_started")] == [["Cat One"]]
    assert reporter.names("album_finished")[-1][2] is True


def test_incomplete_album_is_not_marked(gallery, reporter, tmp_path, fast_retries):
    gallery.images = {4: "404"}

    run(settings_for(gallery.index_url, tmp_path), reporter)

    assert not (tmp_path / "Cat One" / "Album One" / COMPLETE_MARKER).exists()
    assert reporter.names("album_finished")[-1][2] is False


def test_loading_the_structure_downloads_nothing(gallery, reporter, tmp_path):
    gallery.extra_albums = {2: [101, 102]}

    albums = asyncio.run(load_structure(settings_for(gallery.index_url, tmp_path), reporter, asyncio.Event()))

    assert [a.name for a in albums] == ["Album One", "Album 2"]
    assert [a.status for a in albums] == ["new", "new"]
    assert not any(p.suffix == ".jpg" for p in tmp_path.rglob("*"))
    assert not any("/albums/" in path or "displayimage" in path for path in gallery.requests)


def test_only_selected_albums_are_downloaded(gallery, reporter, tmp_path):
    gallery.extra_albums = {2: [101, 102]}

    run(settings_for(gallery.index_url, tmp_path), reporter, pick=lambda albums: albums[1:])

    assert not (tmp_path / "Cat One" / "Album One").exists()
    assert sorted(p.name for p in (tmp_path / "Cat One" / "Album 2").glob("*.jpg")) == ["101.jpg", "102.jpg"]
    assert [e[1].name for e in reporter.names("album_started")] == ["Album 2"]


def test_complete_album_is_loaded_as_done_and_can_be_checked_again(gallery, reporter, tmp_path):
    run(settings_for(gallery.index_url, tmp_path), reporter)
    first_images = gallery.requests["/gallery/albums/a/1.jpg"]

    again = asyncio.run(load_structure(settings_for(gallery.index_url, tmp_path), reporter, asyncio.Event()))
    assert [a.status for a in again] == ["skip"]

    # angehakt trotz "fertig": wird geprüft, vorhandene Dateien werden übersprungen
    run(settings_for(gallery.index_url, tmp_path), reporter, pick=lambda albums: albums)
    assert gallery.requests["/gallery/albums/a/1.jpg"] == first_images


def test_album_mode_loads_one_album_without_network(gallery, reporter, tmp_path):
    settings = settings_for(gallery.album_url, tmp_path / "Mein Album")

    albums = asyncio.run(load_structure(settings, reporter, asyncio.Event()))

    assert [(a.thumb_url, a.dest_folder, a.status) for a in albums] == [
        (gallery.album_url, tmp_path / "Mein Album", "new")
    ]
    assert not gallery.requests


def test_cookies_from_flaresolverr_reach_the_image_downloads(gallery, reporter, tmp_path, fast_retries):
    """Seiten über FlareSolverr, Bilder direkt – nur mit dessen Cookie (cf_clearance).

    Früher liefen Seiten und Bilder über zwei httpx-Clients mit "gemeinsamem"
    Cookie-Jar; httpx kopiert die Cookies aber, die Bilder bekamen 403.
    """
    gallery.images_need_cookie = True
    settings = settings_for(gallery.album_url, tmp_path, flaresolverr_url=f"{gallery.base_url}/v1")

    run(settings, reporter)

    assert gallery.requests["POST request.get"] >= 2          # Seiten liefen über FlareSolverr
    assert sorted(p.name for p in tmp_path.glob("*.jpg")) == [f"img_{n:03d}.jpg" for n in range(1, 7)]
