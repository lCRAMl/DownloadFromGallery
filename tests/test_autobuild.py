import ast
import os
import shutil
from pathlib import Path

import pytest

import AUTOBUILD
from core.build_info import APP_NAME, BuildInfo
from core.paths import PROJECT_DIR

BUILD_INFO = BuildInfo(APP_NAME, "v0.47-4-gabe4ea1", "2026-12-22 21:01:30", "abe4ea1",
                       "https://github.com/lCRAMl/DownloadFromGallery/commit/abe4ea1")


@pytest.fixture
def plate(tmp_path):
    """Kleines Video mit einem goldenen Schild und ein Splash-Projekt mit Text und Look dafür."""
    np = pytest.importorskip("numpy")
    Image = pytest.importorskip("PIL.Image")
    pytest.importorskip("cv2")
    from qt_splash import SplashProject, SurfaceTrack, save_project
    from splash_studio.bake import Look, TextSpec
    from splash_studio.bake.settings import with_settings

    size, plate_size, n = (320, 220), (220, 120), 4
    rng = np.random.default_rng(3)
    frames, quads = [], []
    for i in range(n):
        frame = np.full((size[1], size[0], 3), (40, 40, 45), np.float32)
        x0, y0 = 40 + 3 * i, 45 + 2 * i
        (w, h) = plate_size
        frame[y0:y0 + h, x0:x0 + w] = np.float32((205, 165, 80)) + rng.normal(0, 8, (h, w, 1))
        rgba = np.dstack([np.clip(frame, 0, 255), np.full(frame.shape[:2], 255)]).astype(np.uint8)
        frames.append(Image.fromarray(rgba, "RGBA"))
        quads.append(((x0, y0), (x0 + w, y0), (x0 + w, y0 + h), (x0, y0 + h)))
    video = tmp_path / "plate.webp"
    frames[0].save(video, save_all=True, append_images=frames[1:], duration=40, loop=0, lossless=True)
    relative = tuple(tuple((x / size[0], y / size[1]) for x, y in quad) for quad in quads)
    project = SplashProject(media=video.name, source_size=size, surface=SurfaceTrack(frame_count=n, quads=relative))
    project_file = save_project(with_settings(project, TextSpec(), Look(technique="print", color="#20140a")),
                                tmp_path / "plate.splash.json")
    return video, project_file


def test_copy_config_puts_project_config_next_to_exe(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)                      # AUTOBUILD arbeitet im Projektordner
    (tmp_path / "config.ini").write_text("[Download]\nparallel = 5\n", encoding="utf-8")
    output = tmp_path / "output"
    output.mkdir()
    (output / "config.ini").write_text("[Download]\nparallel = 1\n", encoding="utf-8")

    AUTOBUILD.copy_config(output)

    assert (output / "config.ini").read_text(encoding="utf-8") == "[Download]\nparallel = 5\n"


def test_copy_config_without_project_config_does_nothing(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    output = tmp_path / "output"
    output.mkdir()

    AUTOBUILD.copy_config(output)

    assert not (output / "config.ini").exists()
    assert "fehlt" in capsys.readouterr().out


def test_build_inputs_exist():
    assert (PROJECT_DIR / AUTOBUILD.ENTRY_SCRIPT).exists()
    assert (PROJECT_DIR / AUTOBUILD.ICON_PATH).exists()
    for name in (AUTOBUILD.SPLASH_VIDEO_NAME, AUTOBUILD.SPLASH_PROJECT_NAME):   # mit Projekt, nicht nur Tracking
        splash_file = AUTOBUILD.SPLASH_VIDEO_DIR / name
        assert splash_file.exists(), f"Splash-Datei fehlt: {splash_file}"


def _names_imported_from(package: str) -> set[str]:
    names: set[str] = set()
    for source in list(PROJECT_DIR.glob("ui/*.py")) + list(PROJECT_DIR.glob("core/*.py")):
        tree = ast.parse(Path(source).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == package:
                names.update(alias.name for alias in node.names)
    return names


def test_every_lazily_loaded_library_module_in_use_is_bundled():
    """qt_controls_pyrs lädt manche Module erst bei Bedarf; benutzt das Programm eins
    davon, muss PyInstaller es ausdrücklich kennen."""
    import qt_controls_pyrs

    used = _names_imported_from("qt_controls_pyrs")
    needed = {f"qt_controls_pyrs.{qt_controls_pyrs._LAZY[name]}" for name in used if name in qt_controls_pyrs._LAZY}
    assert needed <= set(AUTOBUILD.HIDDEN_IMPORTS), (
        f"In AUTOBUILD.HIDDEN_IMPORTS fehlen: {sorted(needed - set(AUTOBUILD.HIDDEN_IMPORTS))}"
    )


# ------------------------------------------------------------- Splash-Overlay

def test_overlay_is_accepted_by_the_splash_of_the_exe(qtbot, monkeypatch, plate, tmp_path):
    """Der Build rechnet genau den Text ein, den die EXE zeigt – sonst würde der Splash das Overlay ablehnen."""
    from PyQt6.QtWidgets import QWidget
    from qt_splash import SplashScreen, load_overlay

    import ui.splash as splash_module
    from core.config import AppConfig

    video, project_file = plate
    bundle = tmp_path / "bundle"                     # wie assets/splashvid in der EXE
    bundle.mkdir()
    files = AUTOBUILD.bake_splash_overlay(BUILD_INFO, bundle, video=video, project=project_file)
    assert [f.name for f in files] == ["plate.overlay.webp", "plate.overlay.json"]
    assert load_overlay(files[1]).text.program_name == APP_NAME

    shutil.copy2(video, bundle / video.name)
    monkeypatch.setattr(splash_module, "splash_video_path", lambda: bundle / video.name)
    parent = QWidget()
    qtbot.addWidget(parent)
    splash_module.show_splash(parent, splash_module.build_splash_config(AppConfig(tmp_path / "config.ini")),
                              BUILD_INFO)
    splash = parent.findChild(SplashScreen)
    assert splash._overlay is not None               # eingebrannter Text == gezeigter Text
    splash.close()


def test_missing_project_aborts_the_build(plate, tmp_path):
    video, _ = plate
    with pytest.raises(AUTOBUILD.BuildAborted, match="Projekt fehlt"):
        AUTOBUILD.bake_splash_overlay(BUILD_INFO, tmp_path / "out", video=video, project=tmp_path / "fehlt.splash.json")


def test_project_without_text_and_look_aborts_the_build(plate, tmp_path):
    from dataclasses import replace

    from qt_splash import load_project, save_project

    video, project_file = plate
    bare = save_project(replace(load_project(project_file), sections={}), tmp_path / "bare.splash.json")
    with pytest.raises(AUTOBUILD.BuildAborted, match="Text- und Look-Einstellungen"):
        AUTOBUILD.bake_splash_overlay(BUILD_INFO, tmp_path / "out", video=video, project=bare)


def test_allow_no_overlay_builds_without(plate, tmp_path, capsys):
    video, _ = plate
    files = AUTOBUILD.bake_splash_overlay(BUILD_INFO, tmp_path / "out", allow_no_overlay=True,
                                          video=video, project=tmp_path / "fehlt.splash.json")
    assert files == []
    assert "--allow-no-overlay" in capsys.readouterr().out


def test_main_stops_before_writing_anything(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(AUTOBUILD.os, "chdir", lambda path: None)
    for name in ("get_git_version", "get_git_commit", "get_git_commit_url"):
        monkeypatch.setattr(AUTOBUILD, name, lambda: "x")

    def abort(*args, **kwargs):
        raise AUTOBUILD.BuildAborted("Splash-Overlay: Projekt fehlt")

    monkeypatch.setattr(AUTOBUILD, "bake_splash_overlay", abort)
    for name in ("write_version_file", "build_pyinstaller", "copy_config", "create_shortcut"):
        monkeypatch.setattr(AUTOBUILD, name, lambda *a, n=name, **k: calls.append(n))

    assert AUTOBUILD.main([]) == 1
    assert calls == []
    out = capsys.readouterr().out
    assert "Build abgebrochen: Splash-Overlay: Projekt fehlt" in out
    assert "--allow-no-overlay" in out


def test_main_passes_the_flag(monkeypatch):
    seen = {}
    monkeypatch.setattr(AUTOBUILD.os, "chdir", lambda path: None)
    for name in ("get_git_version", "get_git_commit", "get_git_commit_url"):
        monkeypatch.setattr(AUTOBUILD, name, lambda: "x")

    def fake_bake(info, out, allow_no_overlay):
        seen["allow"] = allow_no_overlay
        return []

    def fake_build(exe_name, overlay):
        seen["overlay"] = overlay

    monkeypatch.setattr(AUTOBUILD, "bake_splash_overlay", fake_bake)
    monkeypatch.setattr(AUTOBUILD, "build_pyinstaller", fake_build)
    for name in ("write_version_file", "copy_config", "create_shortcut", "clean"):
        monkeypatch.setattr(AUTOBUILD, name, lambda *a, **k: None)
    assert AUTOBUILD.main(["--allow-no-overlay"]) == 0
    assert seen == {"allow": True, "overlay": []}


def test_overlay_is_bundled_next_to_the_video(monkeypatch, tmp_path):
    overlay = [tmp_path / "v.overlay.webp", tmp_path / "v.overlay.json"]
    for file in overlay:
        file.write_bytes(b"x")
    commands = []
    monkeypatch.setattr(AUTOBUILD.subprocess, "run", lambda cmd, check: commands.append(cmd))
    AUTOBUILD.build_pyinstaller("Test", overlay)
    for file in overlay:
        assert f"--add-data={file}{os.pathsep}assets/splashvid" in commands[0]


def test_video_and_project_come_with_assets(monkeypatch, tmp_path, capsys):
    """Video und Projekt liegen in assets/splashvid; der Ordner assets kommt ganz in die EXE."""
    assert AUTOBUILD.ASSET_PATHS["assets"] == "assets"
    assert AUTOBUILD.SPLASH_VIDEO_DIR.parts[-2:] == ("assets", "splashvid")
    commands = []
    monkeypatch.setattr(AUTOBUILD.subprocess, "run", lambda cmd, check: commands.append(cmd))
    monkeypatch.setattr(AUTOBUILD, "SPLASH_VIDEO_DIR", tmp_path)            # fehlt hier
    AUTOBUILD.build_pyinstaller("Test")
    assert not any(AUTOBUILD.SPLASH_VIDEO_NAME in part for part in commands[0])  # nicht doppelt
    assert "Splash-Datei fehlt" in capsys.readouterr().out
