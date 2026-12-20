"""Hauptfenster, Slots und der Weg der Meldungen (offscreen, ohne sichtbares Fenster)."""

from pathlib import Path

import pytest

from core.build_info import BuildInfo
from core.config import AppConfig
from core.models import SLOT_FAILED, SLOT_OK, AlbumInfo, AlbumProgress
from ui.workers import coalesce


@pytest.fixture
def window(qtbot, tmp_path):
    from ui.ui import MainWindow

    w = MainWindow(AppConfig(tmp_path / "config.ini"), BuildInfo("Gallery Downloader", "dev", "", "", ""))
    qtbot.addWidget(w)
    return w


def test_window_shows_config_values(qtbot, tmp_path):
    from ui.ui import MainWindow

    path = tmp_path / "config.ini"
    config = AppConfig(path)
    config.url = "https://www.example.org/photo/index.php"
    config.parallel = 6
    config.flaresolverr_url = "http://localhost:8191/v1"
    config.save()

    w = MainWindow(AppConfig(path), BuildInfo("Gallery Downloader", "dev", "", "", ""))
    qtbot.addWidget(w)

    assert w.url_input.text() == "https://www.example.org/photo/index.php"
    assert w.parallel_spin.value() == 6
    assert w.flaresolverr_input.text() == "http://localhost:8191/v1"
    settings = w.job_settings()
    assert settings.parallel == 6 and settings.is_full_gallery


def test_start_without_url_does_not_run(window):
    window.url_input.setText("")
    window._on_start_clicked()
    assert not window.is_running()
    assert "URL" in window.status.text()


def test_slots_follow_the_events(window):
    window.progress_panel.reset(3)
    r = window._reporter
    album = AlbumInfo("Album One", "u", Path("x"), ["Cat One"])
    r.album_started(album, 2, 5)
    r.progress(AlbumProgress(expected=10, resolved=4, found=4, downloaded=1))
    r.slot_started(0, "a.jpg")
    r.slot_progress(0, 512, 2048)
    r.slot_started(1, "b.jpg")
    r.slot_finished(1, "b.jpg", SLOT_OK, "fertig")
    r.slot_finished(2, "c.jpg", SLOT_FAILED, "aufgegeben: HTTP 404")
    window._pump()

    panel = window.progress_panel
    assert panel.album_label.text() == "Album 2/5: Cat One / Album One"
    assert (panel.resolve_bar.value(), panel.resolve_bar.maximum()) == (4, 10)
    assert panel.files_bar.value() == 1
    assert "a.jpg" in panel.slots[0].label.text() and "(25%)" in panel.slots[0].label.text()
    assert panel.slots[0].bar.value() == 25
    assert panel.slots[1].bar.value() == 100 and panel.slots[1].bar.property("state") == SLOT_OK
    assert panel.slots[2].bar.value() == 0 and panel.slots[2].bar.property("state") == SLOT_FAILED
    assert "3 parallel" in panel.slots_group.title()


def test_unknown_size_shows_busy_bar(window):
    window.progress_panel.reset(1)
    window._reporter.slot_started(0, "a.jpg")
    window._reporter.slot_progress(0, 4096, 0)
    window._pump()
    slot = window.progress_panel.slots[0]
    assert slot.bar.maximum() == 0 and "unbekannte Größe" in slot.label.text()


def test_coalesce_keeps_only_last_progress_per_slot():
    events = [
        ("slot_started", 0, "a.jpg"),
        ("slot_progress", 0, 10, 100),
        ("slot_progress", 1, 5, 100),
        ("slot_progress", 0, 50, 100),
        ("info", "x"),
        ("slot_progress", 0, 90, 100),
        ("slot_finished", 1, "b.jpg", "ok", "fertig"),
        ("slot_progress", 1, 1, 100),
    ]
    assert coalesce(events) == [
        ("slot_started", 0, "a.jpg"),
        ("slot_progress", 0, 90, 100),
        ("slot_progress", 1, 5, 100),
        ("info", "x"),
        ("slot_finished", 1, "b.jpg", "ok", "fertig"),
        ("slot_progress", 1, 1, 100),
    ]


def test_coalesce_does_not_merge_progress_across_albums():
    first, second = AlbumProgress(expected=3), AlbumProgress(expected=7)
    events = [("progress", first), ("album_started", "album", 2, 2), ("progress", second)]
    assert coalesce(events) == events


def test_tree_marks_albums(window):
    r = window._reporter
    done = AlbumInfo("Done", "u", Path("a"), ["Cat"])
    broken = AlbumInfo("Broken", "u", Path("b"), ["Cat", "Sub"])
    r.album_found(done)
    r.album_found(broken)
    r.album_started(done, 1, 2)
    r.album_finished(done, True)
    r.album_finished(broken, False)
    window._pump()

    items = window.tree._album_items
    assert items["a"].text(0).startswith("✓")
    assert items["b"].text(0).startswith("⚠")


def test_log_keeps_colours_and_scrolls(window):
    window._reporter.error("kaputt <b>")
    window._pump()
    assert "kaputt <b>" in window.log.toPlainText()


def test_close_while_idle_saves_config(window, tmp_path):
    window.url_input.setText("https://www.example.org/photo/thumbnails.php?album=4")
    window.close()
    assert AppConfig(tmp_path / "config.ini").url == "https://www.example.org/photo/thumbnails.php?album=4"


def test_full_run_through_the_window(gallery, qtbot, tmp_path):
    from ui.ui import MainWindow

    config = AppConfig(tmp_path / "config.ini")
    config.download_delay_s = 0
    w = MainWindow(config, BuildInfo("Gallery Downloader", "dev", "", "", ""))
    qtbot.addWidget(w)
    w.url_input.setText(gallery.album_url)
    w.dest_input.setText(str(tmp_path / "out"))
    w.parallel_spin.setValue(2)

    w._on_start_clicked()
    assert w.is_running() and w.start_btn.is_busy()
    qtbot.waitUntil(lambda: w._worker is None, timeout=20000)

    assert len(list((tmp_path / "out").glob("img_*.jpg"))) == 6
    assert w.progress_panel.files_bar.value() == 6
    assert not w.start_btn.is_busy() and w.status.text() == "Fertig"
    assert "✅ Fertig." in w.log.toPlainText()


def test_stop_button_ends_the_run(gallery, qtbot, tmp_path):
    from ui.ui import MainWindow

    gallery.pids = [1]
    gallery.images = {1: "slow"}
    w = MainWindow(AppConfig(tmp_path / "config.ini"), BuildInfo("Gallery Downloader", "dev", "", "", ""))
    qtbot.addWidget(w)
    w.url_input.setText(gallery.album_url)
    w.dest_input.setText(str(tmp_path / "out"))

    w._on_start_clicked()
    qtbot.waitUntil(lambda: "startet" in w.progress_panel.slots[0].label.text()
                    or "KB" in w.progress_panel.slots[0].label.text(), timeout=10000)
    w._on_start_clicked()                       # jetzt Stopp
    qtbot.waitUntil(lambda: w._worker is None, timeout=4000)

    assert w.status.text() == "Abgebrochen"
    assert not list((tmp_path / "out").glob("*.part"))
