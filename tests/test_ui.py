"""Hauptfenster, Slots und der Weg der Meldungen (offscreen, ohne sichtbares Fenster)."""

from pathlib import Path

import pytest
from PyQt6.QtCore import Qt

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


def test_load_without_url_does_not_run(window):
    window.url_input.setText("")
    window._on_load_clicked()
    assert not window.is_running()
    assert "URL" in window.status.text()


def test_download_is_locked_until_a_structure_is_loaded(window):
    assert not window.download_btn.isEnabled()
    assert "Struktur laden" in window.download_btn.toolTip()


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
    done = AlbumInfo("Done", "a", Path("a"), ["Cat"])
    broken = AlbumInfo("Broken", "b", Path("b"), ["Cat", "Sub"])
    r.album_found(done)
    r.album_found(broken)
    r.album_started(done, 1, 2)
    r.album_finished(done, True)
    r.album_finished(broken, False)
    window._pump()

    assert window.tree.entry("a").text(0).startswith("✓")
    assert window.tree.entry("b").text(0).startswith("⚠")


def test_log_keeps_colours_and_scrolls(window):
    window._reporter.error("kaputt <b>")
    window._pump()
    assert "kaputt <b>" in window.log.toPlainText()


def test_close_while_idle_saves_config(window, tmp_path):
    window.url_input.setText("https://www.example.org/photo/thumbnails.php?album=4")
    window.close()
    assert AppConfig(tmp_path / "config.ini").url == "https://www.example.org/photo/thumbnails.php?album=4"


def _window_for(gallery, qtbot, tmp_path, url):
    from ui.ui import MainWindow

    config = AppConfig(tmp_path / "config.ini")
    config.download_delay_s = 0
    w = MainWindow(config, BuildInfo("Gallery Downloader", "dev", "", "", ""))
    qtbot.addWidget(w)
    w.url_input.setText(url)
    w.dest_input.setText(str(tmp_path / "out"))
    w.parallel_spin.setValue(2)
    return w


def _load(w, qtbot):
    w._on_load_clicked()
    assert w.is_running() and w.load_btn.is_busy() and not w.download_btn.isEnabled()
    qtbot.waitUntil(lambda: w._worker is None, timeout=20000)
    w._pump()
    qtbot.wait(20)          # Zählung der Auswahl läuft über die Ereignisschleife


def test_load_then_download_through_the_window(gallery, qtbot, tmp_path):
    gallery.extra_albums = {2: [101, 102]}
    w = _window_for(gallery, qtbot, tmp_path, gallery.index_url)

    _load(w, qtbot)
    assert not list((tmp_path / "out").rglob("*.jpg"))      # Laden lädt nichts herunter
    assert w.tree.album_count() == 2
    assert w.download_btn.isEnabled()
    assert w.selection_label.text() == "2 von 2 Alben gewählt"
    assert w.status.text().startswith("Struktur geladen: 2 Alben, 2 gewählt")

    w.tree.entry(gallery.album_url).setCheckState(0, Qt.CheckState.Unchecked)
    qtbot.wait(20)
    assert w.selection_label.text() == "1 von 2 Alben gewählt"

    w._on_download_clicked()
    assert w.download_btn.is_busy() and not w.load_btn.isEnabled()
    assert not (w.tree.entry(gallery.album_url).flags() & Qt.ItemFlag.ItemIsUserCheckable)
    qtbot.waitUntil(lambda: w._worker is None, timeout=20000)

    assert not (tmp_path / "out" / "Cat One" / "Album One").exists()
    assert len(list((tmp_path / "out" / "Cat One" / "Album 2").glob("*.jpg"))) == 2
    assert w.status.text() == "Download fertig"
    assert "✅ Fertig." in w.log.toPlainText()
    album2 = w.tree.entry(f"{gallery.base_url}/gallery/thumbnails.php?album=2")
    assert album2.text(0).startswith("✓")
    assert album2.checkState(0) == Qt.CheckState.Unchecked      # fertig → abgewählt
    assert album2.flags() & Qt.ItemFlag.ItemIsUserCheckable     # wieder wählbar


def test_changing_url_after_loading_locks_download(gallery, qtbot, tmp_path):
    w = _window_for(gallery, qtbot, tmp_path, gallery.album_url)
    _load(w, qtbot)
    assert w.download_btn.isEnabled()

    w.url_input.setText(gallery.album_url + "&x=1")
    assert not w.download_btn.isEnabled() and "neu laden" in w.download_btn.toolTip()
    w.url_input.setText(gallery.album_url)
    assert w.download_btn.isEnabled()

    w.tree.select("none")
    qtbot.wait(20)
    assert not w.download_btn.isEnabled()


def test_album_mode_load_then_download(gallery, qtbot, tmp_path):
    w = _window_for(gallery, qtbot, tmp_path, gallery.album_url)
    _load(w, qtbot)
    w._on_download_clicked()
    qtbot.waitUntil(lambda: w._worker is None, timeout=20000)

    assert len(list((tmp_path / "out").glob("img_*.jpg"))) == 6
    assert w.progress_panel.files_bar.value() == 6


def test_stop_button_ends_the_download(gallery, qtbot, tmp_path):
    gallery.pids = [1]
    gallery.images = {1: "slow"}
    w = _window_for(gallery, qtbot, tmp_path, gallery.album_url)
    _load(w, qtbot)

    w._on_download_clicked()
    qtbot.waitUntil(lambda: "startet" in w.progress_panel.slots[0].label.text()
                    or "KB" in w.progress_panel.slots[0].label.text(), timeout=10000)
    w._on_download_clicked()                    # jetzt Stopp
    qtbot.waitUntil(lambda: w._worker is None, timeout=4000)

    assert w.status.text() == "Download abgebrochen"
    assert not list((tmp_path / "out").glob("*.part"))
    assert w.download_btn.isEnabled()           # Struktur gilt weiter


def test_category_checkbox_selects_its_albums(window):
    r = window._reporter
    for i in range(3):
        r.album_found(AlbumInfo(f"A{i}", f"u{i}", Path(f"a{i}"), ["Kat", "Sub"]))
    r.album_found(AlbumInfo("Fertig", "u9", Path("a9"), ["Kat"], status="skip"))
    window._pump()

    tree = window.tree
    kat = tree.group(["Kat"])
    assert kat.checkState(0) == Qt.CheckState.PartiallyChecked   # das fertige Album ist nicht gewählt
    kat.setCheckState(0, Qt.CheckState.Checked)
    assert len(tree.selected_albums()) == 4
    tree.group(["Kat", "Sub"]).setCheckState(0, Qt.CheckState.Unchecked)
    assert [a.name for a in tree.selected_albums()] == ["Fertig"]

    tree.select("pending")
    assert [a.name for a in tree.selected_albums()] == ["A0", "A1", "A2"]


# ---- Leerraum, Log, Baum ------------------------------------------------------

def test_proxy_tab_is_not_taller_than_download_tab(window):
    """Die Reiter sind so hoch wie die höchste Seite; ist der Proxy-Reiter höher,
    steht im Download-Reiter leerer Platz über dem Start-Knopf."""
    download, proxy = window.tabs.widget(0), window.tabs.widget(1)
    assert proxy.sizeHint().height() <= download.sizeHint().height()


def test_default_is_six_slots(window):
    assert window.parallel_spin.value() == 6 == AppConfig.DEFAULT_PARALLEL


def _fill_log(log, lines=200):
    for i in range(lines):
        log.append_line(f"Zeile {i}")


def test_log_follows_new_lines(qtbot):
    from ui.logview import LogView

    log = LogView()
    qtbot.addWidget(log)
    log.resize(300, 120)
    log.show()
    _fill_log(log)
    bar = log.verticalScrollBar()
    assert bar.maximum() > 0 and bar.value() == bar.maximum()


def test_log_pauses_while_user_reads_and_resumes_at_bottom(qtbot):
    from ui.logview import LogView

    log = LogView()
    qtbot.addWidget(log)
    log.resize(300, 120)
    log.show()
    _fill_log(log)
    bar = log.verticalScrollBar()

    bar.setValue(10)                       # Benutzer scrollt hoch
    _fill_log(log, 20)
    assert not log.following and bar.value() == 10

    bar.setValue(bar.maximum())            # wieder ganz unten
    _fill_log(log, 20)
    assert log.following and bar.value() == bar.maximum()


def test_log_resumes_following_after_a_while(qtbot, monkeypatch):
    from ui.logview import LogView

    log = LogView()
    qtbot.addWidget(log)
    log.resize(300, 120)
    log.show()
    _fill_log(log)
    log.verticalScrollBar().setValue(5)
    monkeypatch.setattr(LogView, "RESUME_S", 0.0)
    log.append_line("neu")
    assert log.following
    assert log.verticalScrollBar().value() == log.verticalScrollBar().maximum()


def _visible(tree, item) -> bool:
    from PyQt6.QtWidgets import QApplication
    QApplication.processEvents()        # der Baum scrollt beim nächsten Durchlauf
    return tree.viewport().rect().intersects(tree.visualItemRect(item))


def test_tree_shows_the_category_being_crawled(window):
    window.resize(1080, 600)
    window.show()
    r = window._reporter
    for c in range(8):
        r.category_started([f"Kat {c}"])
        for a in range(10):
            r.album_found(AlbumInfo(f"A{c}-{a}", f"k{c}/a{a}", Path(f"k{c}/a{a}"), [f"Kat {c}"]))
    r.category_started(["Kat 7", "Unterkategorie"])
    window._pump()

    tree = window.tree
    node = tree.group(["Kat 7", "Unterkategorie"])
    assert tree.highlighted() is node and _visible(tree, node)


def test_tree_shows_the_active_album_even_after_scrolling_away(window):
    window.resize(1080, 600)
    window.show()
    r = window._reporter
    albums = [AlbumInfo(f"A{i}", f"a{i}", Path(f"a{i}"), [f"Kat {i // 10}"]) for i in range(80)]
    for album in albums:
        r.album_found(album)
    window._pump()
    window.tree.verticalScrollBar().setValue(0)          # Benutzer scrollt nach oben

    r.album_started(albums[55], 56, 80)
    window._pump()

    item = window.tree.entry("a55")
    assert _visible(window.tree, item)
    assert window.tree.highlighted() is item


def test_album_mode_puts_the_album_into_the_tree(gallery, reporter, tmp_path):
    import asyncio

    from core.models import JobSettings
    from core.runner import load_structure

    settings = JobSettings(url=gallery.album_url, dest=tmp_path / "Mein Album", download_delay_s=0)
    asyncio.run(load_structure(settings, reporter, asyncio.Event()))

    found = reporter.names("album_found")
    assert [e[1].dest_folder for e in found] == [tmp_path / "Mein Album"]


def test_right_click_opens_downloaded_folders_in_explorer(gallery, qtbot, tmp_path, monkeypatch):
    gallery.extra_albums = {2: [101]}
    w = _window_for(gallery, qtbot, tmp_path, gallery.index_url)
    _load(w, qtbot)
    tree = w.tree
    category = tree.group(["Cat One"])
    album1 = tree.entry(gallery.album_url)

    # Die Ordner der Gallery stehen am Baum: Kategorie = Elternordner der Alben
    assert tree.folder(category) == tmp_path / "out" / "Cat One"
    assert tree.folder(album1) == tmp_path / "out" / "Cat One" / "Album One"
    # Noch nichts heruntergeladen: kein Menü
    assert tree.context_menu(category) is None and tree.context_menu(album1) is None

    tree.select("none")
    tree.set_checked(gallery.album_url, True)
    w._on_download_clicked()
    qtbot.waitUntil(lambda: w._worker is None, timeout=20000)

    opened = []
    monkeypatch.setattr("qt_controls_pyrs.halotreewidget.QDesktopServices.openUrl",
                        lambda url: opened.append(url.toLocalFile()))
    tree.context_menu(category).actions()[0].trigger()
    tree.context_menu(album1).actions()[0].trigger()
    assert [Path(p) for p in opened] == [tmp_path / "out" / "Cat One",
                                         tmp_path / "out" / "Cat One" / "Album One"]
    # Album 2 wurde nicht geladen – sein Ordner fehlt, also kein Menü
    assert tree.context_menu(tree.entry(f"{gallery.base_url}/gallery/thumbnails.php?album=2")) is None


def test_long_album_path_does_not_widen_the_window(window):
    """Ein langer Pfad in der Gesamtfortschritt-Zeile machte das Fenster breiter,
    und es sprang bei jedem neuen Album."""
    from PyQt6.QtWidgets import QApplication

    window.show()
    QApplication.processEvents()
    width, minimum = window.width(), window.minimumSizeHint().width()
    long_name = "Cast appear on SiriusXM's The Julia Cunningham Show at Greystone Mansion " * 3
    r = window._reporter
    r.album_started(AlbumInfo(long_name, "u1", Path("x"), ["Appearances", "2026"]), 2, 430)
    r.slot_started(0, "datei_" + "x" * 200 + ".jpg")
    r.progress(AlbumProgress(expected=10, downloaded=3, skipped=1, failed=2, no_image=1, resolve_failed=1))
    window._pump()
    QApplication.processEvents()

    assert window.width() == width
    assert window.minimumSizeHint().width() == minimum
    label = window.progress_panel.album_label
    assert label.text() == f"Album 2/430: Appearances / 2026 / {long_name}"   # voller Text bleibt abrufbar
    assert "…" in label.shown_text() and label.shown_text().startswith("Album 2/430: Appearances")
    assert long_name.strip() in label.toolTip()


def test_login_fields_start_empty_and_are_never_saved(window, tmp_path):
    from PyQt6.QtWidgets import QLineEdit

    assert window.login_user_input.text() == "" and window.login_password_input.text() == ""
    assert window.login_password_input.echoMode() == QLineEdit.EchoMode.Password

    window.login_user_input.setText("rudi")
    window.login_password_input.setText("geheim")
    settings = window.job_settings()
    assert (settings.login_user, settings.login_password) == ("rudi", "geheim")
    assert "geheim" not in repr(settings)                       # Passwort nicht in Log/Repr

    window._save_config()
    text = (tmp_path / "config.ini").read_text(encoding="utf-8")
    assert "rudi" not in text and "geheim" not in text
