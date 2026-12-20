"""Ende-zu-Ende gegen den Test-Server aus conftest.py: Pipeline, Wiederholungen, Abbruch."""

import asyncio
import time

import pytest

from core import downloader
from core.files import COMPLETE_MARKER, verify_image
from core.models import SLOT_FAILED, SLOT_OK, SLOT_SKIPPED, JobSettings
from core.runner import run_job
from tests.conftest import make_jpeg


def settings_for(url, dest, **kw) -> JobSettings:
    base = dict(url=url, dest=dest, prefix="img_", parallel=2, resolve_parallel=1,
                download_delay_s=0.0, rate_limit_s=0.0)
    base.update(kw)
    return JobSettings(**base)


def run(settings, reporter, abort_after: float | None = None, timeout: float = 30):
    async def main():
        abort = asyncio.Event()
        task = asyncio.create_task(run_job(settings, reporter, abort))
        if abort_after is not None:
            await asyncio.sleep(abort_after)
            abort.set()
        await asyncio.wait_for(task, timeout)
    asyncio.run(main())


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


def test_dry_run_downloads_nothing(gallery, reporter, tmp_path):
    run(settings_for(gallery.index_url, tmp_path, dry_run=True), reporter)

    assert not any(p.suffix == ".jpg" for p in tmp_path.rglob("*"))
    assert reporter.names("album_found")
