# splash.py
#
# Der Splash hinter dem ℹ-Knopf. Er kommt aus dem Paket qt_splash
# (Projekt SplashScreenPython), das wie qt_controls_pyrs per pip installiert
# ist — für die Entwicklung editierbar:  pip install -e ..\SplashScreenPython
#
# Video und Splash-Projekt liegen im Programm unter assets\splashvid\ (nicht in
# git, zu groß); hergestellt werden sie mit SplashScreenStudio. AUTOBUILD.py
# packt den Ordner assets in die EXE; dort liegt das Video unter assets/splashvid/.
#
# Text im Splash: Beim Start aus dem Quellcode zeichnet der Splash ihn zur
# Laufzeit; er folgt der Fläche aus dem Splash-Projekt. In der EXE ist er von
# AUTOBUILD ins Video gerechnet (Overlay neben dem Video, z. B. als Gravur auf
# dem Schild). Beide nehmen ihre Werte aus splash_text(); stimmen sie nicht
# überein, ignoriert der Splash das Overlay und zeichnet den Text selbst.

from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtWidgets import QWidget
from qt_splash import SplashConfig, SplashLink, SplashScreen

from core.build_info import BuildInfo
from core.config import AppConfig
from core.paths import PROJECT_DIR, resource_path

SPLASH_VIDEO_NAME = "splash_ChristinaRicci.webp"
# Neben dem Video liegt das Splash-Projekt: Fläche im Video (der Laufzeit-Text
# folgt ihr), Schrift und Look für das Overlay. Bearbeitet im Splash Studio
# (SplashScreenStudio: splash-studio assets\splashvid\splash_ChristinaRicci.webp).
SPLASH_PROJECT_NAME = "splash_ChristinaRicci.splash.json"
# Ältere Tracking-Datei (ein Punkt statt der Fläche); gilt nur ohne Projekt.
SPLASH_TRACKING_NAME = "splash_ChristinaRicci.track.json"

# Ordner des Videos, relativ zum Programm – im Quellcode wie in der EXE
BUNDLED_VIDEO_DIR = "assets/splashvid"
SPLASH_VIDEO_DIR = PROJECT_DIR / BUNDLED_VIDEO_DIR

# Wie oft das Video abgespielt wird: 0 = endlos, 1 = einmal, n = n-mal.
SPLASH_LOOP_COUNT = 1
# Nach dem letzten Durchlauf von selbst schließen (nur bei SPLASH_LOOP_COUNT > 0).
# False = der letzte Frame bleibt stehen, bis man klickt.
SPLASH_CLOSE_WHEN_DONE = False


@dataclass(frozen=True)
class SplashText:
    """Der Text des Splash – für die Laufzeit und für das Overlay von AUTOBUILD."""

    program_name: str
    version: str
    lines: tuple[str, ...]      # Build-Zeit; leer ohne Build
    link: SplashLink | None     # Commit-Link; None ohne Build oder ohne gültige URL


def splash_text(build_info: BuildInfo) -> SplashText:
    lines = (build_info.build_time,) if build_info.build_time else ()
    # Ohne Build (Start aus dem Quellcode) gibt es keinen Commit-Link.
    link = None
    if build_info.commit_url.startswith(("http://", "https://")):
        link = SplashLink(f"Commit {build_info.commit}", build_info.commit_url)
    return SplashText(build_info.app_name, build_info.version, lines, link)


def splash_video_path() -> Path:
    """Im Projektordner bzw. in der EXE (resource_path kennt beide Fälle)."""
    return resource_path(f"{BUNDLED_VIDEO_DIR}/{SPLASH_VIDEO_NAME}")


def build_splash_config(config: AppConfig) -> SplashConfig:
    """Schrift und Farben aus dem Abschnitt [Splash] der config.ini,
    Durchläufe aus SPLASH_LOOP_COUNT / SPLASH_CLOSE_WHEN_DONE.

    Raises:
        ValueError: wenn ein Wert ungültig ist (z.B. eine unbekannte Farbe).
    """
    return SplashConfig(
        font_family=config.splash_font_family or None,  # None = Systemschrift
        font_size_pt=config.splash_font_size_pt,
        text_color=config.splash_text_color,
        outline_color=config.splash_outline_color,
        loop_count=SPLASH_LOOP_COUNT,
        close_when_done=SPLASH_CLOSE_WHEN_DONE,
    )


def show_splash(parent: QWidget, splash_config: SplashConfig, build_info: BuildInfo) -> None:
    """Zeigt den Splash mittig über parent; ein Klick schließt ihn.

    Liegt neben dem Video ein passendes Overlay (in der EXE), steht der Text
    gerechnet auf der Fläche; sonst zeichnet der Splash ihn zur Laufzeit.
    """
    text = splash_text(build_info)
    splash = SplashScreen(
        text.program_name,
        version=text.version,
        lines=text.lines,
        link=text.link,
        animation=splash_video_path(),
        config=splash_config,
        parent=parent,
    )
    splash.show_centered(parent)
