# paths.py
#
# Wo liegen die Dateien des Programms? Die Antwort hängt davon ab, ob es aus
# dem Quellcode läuft oder als PyInstaller-onefile-EXE gebündelt wurde.

import sys
from pathlib import Path

# Projektordner: eine Ebene über core/.
PROJECT_DIR = Path(__file__).resolve().parent.parent

CONFIG_FILE_NAME = "config.ini"


def is_frozen() -> bool:
    """True, wenn das Programm als PyInstaller-EXE läuft."""
    return getattr(sys, "frozen", False)


def resource_path(relative_path: str) -> Path:
    """Pfad zu einer mitgelieferten Ressource (z.B. "assets/fotostapel.ico").

    Im Quellcode liegt sie im Projektordner. In der EXE entpackt PyInstaller
    die Ressourcen in einen temporären Ordner (sys._MEIPASS).
    """
    if is_frozen():
        return Path(sys._MEIPASS) / relative_path  # type: ignore[attr-defined]
    return PROJECT_DIR / relative_path


def config_file_path() -> Path:
    """Pfad zur config.ini.

    Im Quellcode liegt sie im Projektordner. Die EXE liest die config.ini
    neben sich — so läuft sie in jedem Ordner, in den man sie kopiert.
    AUTOBUILD.py legt beim Bauen eine Kopie der config.ini aus dem
    Projektordner neben die EXE.
    """
    if is_frozen():
        return Path(sys.executable).resolve().parent / CONFIG_FILE_NAME
    return PROJECT_DIR / CONFIG_FILE_NAME
