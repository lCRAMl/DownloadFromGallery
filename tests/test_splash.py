import pytest
from qt_splash import SplashScreen, load_project, project_path, sidecar_path

import ui.splash as splash_module
from core.build_info import BuildInfo
from core.config import AppConfig
from ui.splash import (
    SPLASH_PROJECT_NAME,
    SPLASH_TRACKING_NAME,
    SPLASH_VIDEO_NAME,
    build_splash_config,
    show_splash,
    splash_text,
    splash_video_path,
)


def test_splash_video_is_found_in_splash_project():
    path = splash_video_path()
    assert path.parts[-3:] == ("assets", "splashvid", SPLASH_VIDEO_NAME)
    assert path.exists(), "qt_splash muss editierbar aus dem SplashScreenPython-Projekt installiert sein"
    # Nur unter diesen Namen findet qt_splash Projekt und Tracking-Datei von selbst
    assert project_path(path).name == SPLASH_PROJECT_NAME
    assert sidecar_path(path).name == SPLASH_TRACKING_NAME


def test_splash_project_is_ready_for_the_build():
    """AUTOBUILD rechnet den Text mit diesem Projekt ins Video; ohne Text und Look bricht der Build ab."""
    project_file = splash_video_path().with_name(SPLASH_PROJECT_NAME)
    assert project_file.exists(), "Splash-Projekt fehlt – im Splash Studio anlegen (SplashScreenPython)"
    project = load_project(project_file)
    assert project.media == SPLASH_VIDEO_NAME
    assert {"text", "look"} <= set(project.sections)


def test_splash_text_from_build_info():
    built = splash_text(BuildInfo("Gallery Downloader", "v0.47-4-gabe4ea1", "2026-12-22 21:01:30", "abe4ea1",
                                  "https://github.com/lCRAMl/DownloadFromGallery/commit/abe4ea1"))
    assert (built.program_name, built.version, built.lines) == ("Gallery Downloader", "v0.47-4-gabe4ea1",
                                                                ("2026-12-22 21:01:30",))
    assert built.link.text == "Commit abe4ea1"
    from_source = splash_text(BuildInfo("Gallery Downloader", "dev", "", "", ""))
    assert (from_source.lines, from_source.link) == ((), None)


def test_splash_config_from_config_ini(tmp_path):
    path = tmp_path / "config.ini"
    path.write_text(
        "[Splash]\nfont_family = Arial\nfont_size_pt = 16\ntext_color = #112233\noutline_color = white\n",
        encoding="utf-8",
    )
    splash_config = build_splash_config(AppConfig(path))
    assert splash_config.font_family == "Arial"
    assert splash_config.font_size_pt == 16
    assert splash_config.text_color == "#112233"
    assert splash_config.outline_color == "white"


def test_empty_font_family_means_system_font(tmp_path):
    path = tmp_path / "config.ini"
    path.write_text("[Splash]\nfont_family =\n", encoding="utf-8")
    splash_config = build_splash_config(AppConfig(path))
    assert splash_config.font_family is None


def test_font_family_default_without_config_ini(tmp_path):
    splash_config = build_splash_config(AppConfig(tmp_path / "config.ini"))
    assert splash_config.font_family == AppConfig.DEFAULT_SPLASH_FONT_FAMILY


def test_loop_count_uses_constants(tmp_path):
    splash_config = build_splash_config(AppConfig(tmp_path / "config.ini"))
    assert splash_config.loop_count == splash_module.SPLASH_LOOP_COUNT
    assert splash_config.close_when_done is splash_module.SPLASH_CLOSE_WHEN_DONE


@pytest.mark.parametrize("loop_count, close_when_done", [(1, False), (1, True), (3, True)])
def test_loop_count_comes_from_constants(tmp_path, monkeypatch, loop_count, close_when_done):
    monkeypatch.setattr(splash_module, "SPLASH_LOOP_COUNT", loop_count)
    monkeypatch.setattr(splash_module, "SPLASH_CLOSE_WHEN_DONE", close_when_done)
    splash_config = build_splash_config(AppConfig(tmp_path / "config.ini"))
    assert splash_config.loop_count == loop_count
    assert splash_config.close_when_done is close_when_done


def test_invalid_color_is_rejected(tmp_path):
    path = tmp_path / "config.ini"
    path.write_text("[Splash]\ntext_color = keine-farbe\n", encoding="utf-8")
    with pytest.raises(ValueError):
        build_splash_config(AppConfig(path))


@pytest.mark.parametrize("build_info, has_link", [
    (BuildInfo("Gallery Downloader", "v0.47-0-gafbf47a", "2026-12-20 21:01:30", "afbf47a",
               "https://github.com/lCRAMl/DownloadFromGallery/commit/afbf47a"), True),
    (BuildInfo("Gallery Downloader", "dev", "", "", ""), False),
    (BuildInfo("Gallery Downloader", "v1", "t", "x", "unknown-commit-url"), False),
])
def test_show_splash(qtbot, tmp_path, build_info, has_link):
    from PyQt6.QtWidgets import QWidget

    parent = QWidget()
    qtbot.addWidget(parent)
    show_splash(parent, build_splash_config(AppConfig(tmp_path / "config.ini")), build_info)

    splashes = parent.findChildren(SplashScreen)
    assert len(splashes) == 1
    assert (splashes[0]._link is not None) == has_link
    splashes[0].close()
