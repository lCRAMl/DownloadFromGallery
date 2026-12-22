# models.py
#
# Datenklassen eines Laufs und die Schnittstelle, über die die Programmlogik
# meldet, was sie gerade tut. Kein Qt: das Fenster hängt sich mit einer
# Unterklasse von Reporter an (ui/workers.py), die Tests mit einer eigenen.

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse


@dataclass
class AlbumInfo:
    """Ein Album in der Gallery-Struktur."""
    name:        str                    # Album-Name
    thumb_url:   str                    # thumbnails.php?album=X URL
    dest_folder: Path                   # Zielpfad auf Disk
    path_parts:  list[str] = field(default_factory=list)  # [Kat, SubKat, SubSubKat, ...]
    status:      str = "new"            # "new" | "skip" | "resume"

    @property
    def breadcrumb(self) -> str:
        return " / ".join(self.path_parts + [self.name])


@dataclass(frozen=True)
class JobSettings:
    """Alles, was ein Lauf aus dem Fenster mitbekommt."""
    url: str
    dest: Path
    prefix: str = "img_"
    parallel: int = 6               # parallele Downloads = Anzahl der Slots
    resolve_parallel: int = 1       # parallele URL-Auflösung
    download_delay_s: float = 1.0   # Pause eines Slots nach jedem Bild
    rate_limit_s: float = 0.0       # Start-Abstand des Rate-Limiters; 0 = aus
    verify_ssl: bool = True
    proxy_url: str = ""
    flaresolverr_url: str = ""
    flaresolverr_hybrid: bool = False
    # Anmeldung an der Gallery – nur benutzt, wenn eine Seite sie verlangt.
    # Kommt aus dem Fenster und wird nirgends gespeichert.
    login_user: str = ""
    login_password: str = field(default="", repr=False)

    @property
    def is_full_gallery(self) -> bool:
        """index.php = ganze Gallery; sonst ein einzelnes Album (thumbnails.php)."""
        return "index.php" in urlparse(self.url).path


@dataclass
class AlbumProgress:
    """Stand eines Albums. Jede Display-Seite endet in genau einem der Zähler
    no_image, resolve_failed, downloaded, skipped oder failed."""
    expected:       int = 0   # Display-Seiten im Album
    resolved:       int = 0   # Auflösung abgeschlossen (mit jedem Ergebnis)
    found:          int = 0   # davon mit (neuer) Bild-URL
    no_image:       int = 0   # Platzhalter, kein Bild erkennbar oder doppelte URL
    resolve_failed: int = 0   # Auflösung nach allen Versuchen aufgegeben (Server-Problem)
    downloaded:     int = 0
    skipped:        int = 0   # Datei war schon vorhanden
    failed:         int = 0   # Download nach allen Versuchen aufgegeben

    @property
    def files_done(self) -> int:
        """Display-Seiten, mit denen nichts mehr passiert."""
        return (self.downloaded + self.skipped + self.failed
                + self.no_image + self.resolve_failed)

    @property
    def complete(self) -> bool:
        """Alles da, was es gibt: jede gefundene Datei liegt auf der Platte, und
        keine Auflösung ist an einem Server-Problem gescheitert. Seiten ohne Bild
        zählen nicht dagegen – die würden auch beim nächsten Lauf keins liefern."""
        return (self.found > 0
                and self.downloaded + self.skipped == self.found
                and self.resolve_failed == 0)


# Zustände eines Slots in Reporter.slot_finished
SLOT_OK = "ok"
SLOT_SKIPPED = "skipped"     # Datei war schon vorhanden
SLOT_RETRY = "retry"         # Fehlschlag, nächster Versuch folgt
SLOT_FAILED = "failed"       # aufgegeben


class Reporter:
    """Empfängt die Meldungen eines Laufs. Hier tut jede Methode nichts.

    Die Methoden werden aus dem Thread des Laufs aufgerufen, nicht aus dem
    GUI-Thread; eine Unterklasse darf darin also kein Widget anfassen.
    """

    # ---- Log -------------------------------------------------------------
    def info(self, text: str) -> None: ...
    def warning(self, text: str) -> None: ...
    def error(self, text: str) -> None: ...
    def abort(self, text: str) -> None:
        """Der Lauf bricht wegen zu vieler Fehler hintereinander ab."""

    # ---- Gallery-Struktur -------------------------------------------------
    def category_started(self, path_parts: list[str]) -> None:
        """Der Crawler liest jetzt die Kategorie mit diesem Pfad (z.B. ["Events", "2004"])."""

    def album_found(self, album: AlbumInfo) -> None: ...
    def album_started(self, album: AlbumInfo, number: int, total: int) -> None: ...
    def album_finished(self, album: AlbumInfo, complete: bool) -> None: ...

    # ---- Fortschritt ------------------------------------------------------
    def progress(self, progress: AlbumProgress) -> None:
        """Neuer Stand des laufenden Albums (eine Kopie, darf behalten werden)."""

    def slot_started(self, slot: int, filename: str) -> None:
        """Slot `slot` beginnt mit einer Datei; die Antwort des Servers steht noch aus."""

    def slot_progress(self, slot: int, received: int, total: int) -> None:
        """Bytes empfangen; total = 0, wenn der Server die Größe nicht nennt."""

    def slot_finished(self, slot: int, filename: str, state: str, text: str) -> None:
        """state: SLOT_OK, SLOT_SKIPPED, SLOT_RETRY oder SLOT_FAILED."""
