# config.py
#
# Liest und schreibt die config.ini. Sie merkt sich die Eingaben des Fensters
# (URL, Zielordner, Parallelität, Proxy, FlareSolverr) zwischen zwei Starts
# und enthält die Schrift des Splash.

from __future__ import annotations

import configparser
import logging
from pathlib import Path

from core.paths import config_file_path

logger = logging.getLogger(__name__)


class ConfigError(Exception):
    """Wird geworfen, wenn die Konfigurationsdatei nicht geschrieben werden kann."""


class AppConfig:
    SECTION_DOWNLOAD = "Download"
    SECTION_PROXY = "Proxy"
    SECTION_SPLASH = "Splash"

    # ==============================
    # Default-Werte
    # ==============================
    DEFAULT_URL: str = "https://example.com/gallery/index.php"
    DEFAULT_DEST_FOLDER: Path = Path(r"C:\Downloads\Gallery")
    DEFAULT_PREFIX: str = "img_"
    DEFAULT_PARALLEL: int = 6            # parallele Downloads = Anzahl der Slots
    DEFAULT_RESOLVE_PARALLEL: int = 1    # parallele URL-Auflösung
    DEFAULT_DOWNLOAD_DELAY_S: int = 1    # Pause je Download-Slot nach einem Bild
    DEFAULT_RATE_LIMIT_S: float = 0.0    # 0 = Rate-Limiter aus
    DEFAULT_VERIFY_SSL: bool = True
    DEFAULT_DRY_RUN: bool = False

    DEFAULT_PROXY_URL: str = ""
    DEFAULT_FLARESOLVERR_URL: str = ""
    DEFAULT_FLARESOLVERR_HYBRID: bool = False

    # Grenzen der Zahlenfelder im Fenster
    PARALLEL_RANGE: tuple[int, int] = (1, 20)
    RESOLVE_PARALLEL_RANGE: tuple[int, int] = (1, 10)
    DOWNLOAD_DELAY_RANGE: tuple[int, int] = (0, 10)
    RATE_LIMIT_RANGE: tuple[float, float] = (0.0, 10.0)

    # Text im Splash (ℹ-Knopf). Leere Schriftart = Standardschrift des Systems.
    # Farben als "#rrggbb" oder Qt-Farbname ("white", "black" ...).
    DEFAULT_SPLASH_FONT_FAMILY: str = ""
    DEFAULT_SPLASH_FONT_SIZE_PT: int = 20
    DEFAULT_SPLASH_TEXT_COLOR: str = "#000000"
    DEFAULT_SPLASH_OUTLINE_COLOR: str = "#ffffff"

    def __init__(self, config_path: Path | None = None) -> None:
        """Lädt die config.ini; ohne config_path die des Programms (siehe paths.py)."""
        self.config = configparser.ConfigParser(interpolation=None)
        self.config_path = config_path or config_file_path()

        self.url: str = self.DEFAULT_URL
        self.dest_folder: Path = self.DEFAULT_DEST_FOLDER
        self.prefix: str = self.DEFAULT_PREFIX
        self.parallel: int = self.DEFAULT_PARALLEL
        self.resolve_parallel: int = self.DEFAULT_RESOLVE_PARALLEL
        self.download_delay_s: int = self.DEFAULT_DOWNLOAD_DELAY_S
        self.rate_limit_s: float = self.DEFAULT_RATE_LIMIT_S
        self.verify_ssl: bool = self.DEFAULT_VERIFY_SSL
        self.dry_run: bool = self.DEFAULT_DRY_RUN

        self.proxy_url: str = self.DEFAULT_PROXY_URL
        self.flaresolverr_url: str = self.DEFAULT_FLARESOLVERR_URL
        self.flaresolverr_hybrid: bool = self.DEFAULT_FLARESOLVERR_HYBRID

        self.splash_font_family: str = self.DEFAULT_SPLASH_FONT_FAMILY
        self.splash_font_size_pt: int = self.DEFAULT_SPLASH_FONT_SIZE_PT
        self.splash_text_color: str = self.DEFAULT_SPLASH_TEXT_COLOR
        self.splash_outline_color: str = self.DEFAULT_SPLASH_OUTLINE_COLOR

        self._load_or_create()

    # ==============================
    # Öffentliche API
    # ==============================

    def save(self) -> None:
        """Schreibt die aktuelle Konfiguration in die .ini-Datei.

        Raises:
            ConfigError: Wenn die Datei nicht geschrieben werden kann.
        """
        for section, entries in self._sections().items():
            self.config[section] = entries

        try:
            with open(self.config_path, "w", encoding="utf-8") as f:
                self.config.write(f)
            logger.debug("Config gespeichert: %s", self.config_path)
        except OSError as exc:
            raise ConfigError(
                f"Konfiguration konnte nicht gespeichert werden: {self.config_path}"
            ) from exc

    def _sections(self) -> dict[str, dict[str, str]]:
        """Alle Einträge der config.ini mit ihren aktuellen Werten, je Abschnitt."""
        return {
            self.SECTION_DOWNLOAD: {
                "url": self.url,
                "dest_folder": str(self.dest_folder),
                "prefix": self.prefix,
                "parallel": str(self.parallel),
                "resolve_parallel": str(self.resolve_parallel),
                "download_delay_s": str(self.download_delay_s),
                "rate_limit_s": f"{self.rate_limit_s:g}",
                "verify_ssl": str(self.verify_ssl),
                "dry_run": str(self.dry_run),
            },
            self.SECTION_PROXY: {
                "proxy_url": self.proxy_url,
                "flaresolverr_url": self.flaresolverr_url,
                "flaresolverr_hybrid": str(self.flaresolverr_hybrid),
            },
            self.SECTION_SPLASH: {
                "font_family": self.splash_font_family,
                "font_size_pt": str(self.splash_font_size_pt),
                "text_color": self.splash_text_color,
                "outline_color": self.splash_outline_color,
            },
        }

    def __repr__(self) -> str:
        return f"AppConfig(config_path={self.config_path!r}, url={self.url!r})"

    # ==============================
    # Interne Hilfsmethoden
    # ==============================

    def _load_or_create(self) -> None:
        """Lädt eine vorhandene Config oder legt eine neue mit Defaults an."""
        if not self.config_path.exists():
            logger.info("Keine Config gefunden – neue Datei wird angelegt: %s", self.config_path)
            try:
                self.save()
            except ConfigError as exc:
                logger.warning("%s", exc)
            return

        try:
            self.config.read(self.config_path, encoding="utf-8")
        except configparser.Error as exc:
            logger.warning("Config konnte nicht gelesen werden, Defaults werden verwendet: %s", exc)
            return

        self._parse_download()
        self._parse_proxy()
        self._parse_splash()

        # Fehlende Einträge (z.B. Config aus älterer Version oder von Hand
        # gelöscht) mit den Defaults in die Datei schreiben, damit sie dort
        # anpassbar sind. Was in der Datei steht, bleibt unverändert.
        missing = [
            f"[{section}] {key}"
            for section, entries in self._sections().items()
            for key in entries
            if not self.config.has_option(section, key)
        ]
        if missing:
            logger.info("Einträge fehlen in der Config – Defaults werden eingetragen: %s",
                        ", ".join(missing))
            try:
                self.save()
            except ConfigError as exc:
                logger.warning("%s", exc)

    def _parse_download(self) -> None:
        s = self.SECTION_DOWNLOAD
        self.url = self.config.get(s, "url", fallback=self.DEFAULT_URL).strip()
        raw_dest = self.config.get(s, "dest_folder", fallback="").strip()
        self.dest_folder = Path(raw_dest) if raw_dest else self.DEFAULT_DEST_FOLDER
        self.prefix = self.config.get(s, "prefix", fallback=self.DEFAULT_PREFIX).strip()
        self.parallel = self._get_int(s, "parallel", self.DEFAULT_PARALLEL, self.PARALLEL_RANGE)
        self.resolve_parallel = self._get_int(
            s, "resolve_parallel", self.DEFAULT_RESOLVE_PARALLEL, self.RESOLVE_PARALLEL_RANGE
        )
        self.download_delay_s = self._get_int(
            s, "download_delay_s", self.DEFAULT_DOWNLOAD_DELAY_S, self.DOWNLOAD_DELAY_RANGE
        )
        self.rate_limit_s = self._get_float(
            s, "rate_limit_s", self.DEFAULT_RATE_LIMIT_S, self.RATE_LIMIT_RANGE
        )
        self.verify_ssl = self._get_bool(s, "verify_ssl", self.DEFAULT_VERIFY_SSL)
        self.dry_run = self._get_bool(s, "dry_run", self.DEFAULT_DRY_RUN)

    def _parse_proxy(self) -> None:
        s = self.SECTION_PROXY
        self.proxy_url = self.config.get(s, "proxy_url", fallback=self.DEFAULT_PROXY_URL).strip()
        self.flaresolverr_url = self.config.get(
            s, "flaresolverr_url", fallback=self.DEFAULT_FLARESOLVERR_URL
        ).strip()
        self.flaresolverr_hybrid = self._get_bool(
            s, "flaresolverr_hybrid", self.DEFAULT_FLARESOLVERR_HYBRID
        )

    def _parse_splash(self) -> None:
        s = self.SECTION_SPLASH
        self.splash_font_family = self.config.get(
            s, "font_family", fallback=self.DEFAULT_SPLASH_FONT_FAMILY
        ).strip()
        self.splash_font_size_pt = self._get_int(
            s, "font_size_pt", self.DEFAULT_SPLASH_FONT_SIZE_PT, (1, 200)
        )
        # Ob die Farben gültig sind, prüft erst die GUI (ui/splash.py) — dafür braucht es Qt.
        self.splash_text_color = self.config.get(
            s, "text_color", fallback=self.DEFAULT_SPLASH_TEXT_COLOR
        ).strip()
        self.splash_outline_color = self.config.get(
            s, "outline_color", fallback=self.DEFAULT_SPLASH_OUTLINE_COLOR
        ).strip()

    def _get_bool(self, section: str, key: str, default: bool) -> bool:
        """Liest einen Ja/Nein-Wert; bei ungültigem Wert wird der Default verwendet."""
        try:
            return self.config.getboolean(section, key, fallback=default)
        except ValueError:
            logger.warning(
                "%s '%s' ist ungültig – Default %s wird verwendet.",
                key, self.config.get(section, key, fallback=""), default,
            )
            return default

    def _get_int(self, section: str, key: str, default: int, bounds: tuple[int, int]) -> int:
        """Liest eine Ganzzahl innerhalb von bounds; sonst gilt der Default."""
        try:
            value = self.config.getint(section, key, fallback=default)
        except ValueError:
            value = None
        if value is None or not bounds[0] <= value <= bounds[1]:
            logger.warning(
                "%s '%s' ist ungültig (erlaubt %d–%d) – Default %d wird verwendet.",
                key, self.config.get(section, key, fallback=""), bounds[0], bounds[1], default,
            )
            return default
        return value

    def _get_float(self, section: str, key: str, default: float,
                   bounds: tuple[float, float]) -> float:
        """Liest eine Kommazahl innerhalb von bounds; sonst gilt der Default."""
        try:
            value = self.config.getfloat(section, key, fallback=default)
        except ValueError:
            value = None
        if value is None or not bounds[0] <= value <= bounds[1]:
            logger.warning(
                "%s '%s' ist ungültig (erlaubt %g–%g) – Default %g wird verwendet.",
                key, self.config.get(section, key, fallback=""), bounds[0], bounds[1], default,
            )
            return default
        return value
