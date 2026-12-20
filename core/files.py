# files.py
#
# Alles rund um Dateien und Ordner: sichere Namen, das Windows-Pfadlimit,
# Bildprüfung und die .complete-Markierung fertiger Alben.

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from urllib.parse import unquote

from PIL import Image

COMPLETE_MARKER = ".complete"

# Downloads landen zuerst unter diesem Namen und werden erst nach der
# Bildprüfung umbenannt. Bricht ein Lauf ab (Stopp, Absturz, Strom weg),
# bleibt höchstens eine .part-Datei liegen – nie eine halbe Bilddatei, die
# der nächste Lauf für vollständig hält.
PART_SUFFIX = ".part"

# Windows MAX_PATH ohne \\?\ Prefix
_WIN_MAX_PATH = 259
# Mindestlänge eines gekürzten Komponentennamens
_MIN_COMPONENT_LEN = 8


def verify_image(img_path: Path) -> bool:
    """Vollständige Bildverifizierung via PIL – nur nach Download verwenden."""
    try:
        with Image.open(img_path) as img:
            img.verify()
        return True
    except Exception:
        return False


def file_is_valid(img_path: Path, min_bytes: int = 1024) -> bool:
    """Schneller Skip-Check: Datei muss existieren und mindestens 1 KB groß sein.

    Keine PIL-Verifikation — die wäre bei tausenden Skips zu langsam. Seit die
    Downloads über .part-Dateien laufen, entsteht eine Datei unter ihrem
    endgültigen Namen erst nach bestandener Bildprüfung.
    """
    try:
        return img_path.stat().st_size >= min_bytes
    except OSError:
        return False


def safe_dirname(name: str) -> str:
    """Bereinigt einen String für die Verwendung als Ordnername.

    Kürzt NICHT – volle Länge wird beibehalten. Kürzung erfolgt nur wenn nötig
    über fit_path().
    """
    name = unquote(name).strip()
    name = re.sub(r'[<>:"/\\|?*]', "_", name)
    name = re.sub(r'\s+', " ", name)
    name = name.rstrip(". ")   # trailing dots/spaces sind auf Windows ungültig
    return name or "unnamed"


def fit_path(p: Path) -> Path:
    """Kürzt den letzten Pfad-Bestandteil nur wenn der Gesamtpfad das
    Windows MAX_PATH-Limit überschreiten würde.
    Auf anderen OS wird p unverändert zurückgegeben.
    """
    if sys.platform != "win32":
        return p
    full = os.path.abspath(str(p))
    if len(full) <= _WIN_MAX_PATH:
        return p

    parent = os.path.abspath(str(p.parent))
    stem   = p.stem
    suffix = p.suffix

    max_name_len = _WIN_MAX_PATH - len(parent) - 1 - len(suffix)
    max_name_len = max(max_name_len, _MIN_COMPONENT_LEN)

    short_stem = stem[:max_name_len].rstrip(". ")
    return Path(parent) / (short_stem + suffix)


def long_path(p: Path) -> Path:
    """Gibt einen Pfad mit \\\\?\\ Prefix zurück um das Windows MAX_PATH-Limit zu umgehen."""
    if sys.platform != "win32":
        return p
    s = os.path.abspath(str(p))
    if not s.startswith("\\\\?\\"):
        s = "\\\\?\\" + s
    return Path(s)


def part_path(target: Path) -> Path:
    """Name, unter dem target heruntergeladen wird, bis die Bildprüfung bestanden ist."""
    return target.with_name(target.name + PART_SUFFIX)


def clean_image_url(url: str) -> str:
    """Bild-URL, wie sie angefragt wird (Leerzeichen kodiert)."""
    return url.strip().replace(" ", "%20")


def image_filename(img_url: str, index: int, prefix: str, use_index: bool) -> str:
    """Dateiname für ein Bild.

    use_index=True (Album-Modus): "<prefix>_<index:03>.<ext>". index ist die
    Position der Display-Seite im Album und damit bei jedem Lauf dieselbe –
    auch wenn dazwischen eine Seite einmal nicht aufgelöst werden konnte.
    use_index=False (Gallery-Modus): der Originalname aus der URL.
    """
    original_name = unquote(clean_image_url(img_url).split("/")[-1].split("?")[0])
    ext = Path(original_name).suffix.lower() or ".jpg"
    if use_index:
        return f"{prefix.rstrip('_')}_{index:03d}{ext}"
    return safe_filename(original_name) or f"img_{index:03d}{ext}"


def safe_filename(name: str) -> str:
    """Wie safe_dirname, aber ohne "unnamed"-Ersatz (leer bleibt leer)."""
    name = re.sub(r'[<>:"/\\|?*]', "_", name.strip())
    return name.rstrip(". ")


def is_album_complete(folder: Path) -> bool:
    return (long_path(folder) / COMPLETE_MARKER).exists()


def mark_album_complete(folder: Path) -> None:
    (long_path(folder) / COMPLETE_MARKER).touch()


def album_status(folder: Path) -> str:
    """"skip" (fertig markiert), "resume" (Ordner mit Inhalt) oder "new"."""
    lp = long_path(folder)
    if is_album_complete(folder):
        return "skip"
    if lp.exists() and any(lp.iterdir()):
        return "resume"
    return "new"
