# AUTOBUILD.py
#
# Baut die EXE mit PyInstaller: rechnet den Splash-Text ins Video (Overlay),
# schreibt build_version.py (Version aus git), bündelt Assets und das
# Splash-Video, kopiert die config.ini aus dem Projektordner neben die EXE und
# legt eine Startmenü-Verknüpfung an.
#
# Übernommen aus dem APIImageGenerator; anders sind nur Einstiegsdatei, Icon,
# keine .ui-Datei, keine C2PA-DLL und keine nachgeladenen Module.
# Aufruf: python AUTOBUILD.py [--allow-no-overlay]

import argparse
import subprocess
import sys
import tempfile
from datetime import datetime
import os
import shutil
import time
from pathlib import Path

from core.build_info import APP_NAME, BuildInfo
from core.paths import CONFIG_FILE_NAME
from ui.splash import (
    BUNDLED_VIDEO_DIR,
    SPLASH_PROJECT_NAME,
    SPLASH_TRACKING_NAME,
    SPLASH_VIDEO_DIR,
    SPLASH_VIDEO_NAME,
    splash_text,
)

# =========================
# CONFIG
# =========================

ENTRY_SCRIPT = "DownloadFromGallery.py"

ICON_PATH = "assets/fotostapel.ico"

ASSET_PATHS = {
    "assets": "assets",
}

# qt_controls_pyrs lädt manche Module erst beim ersten Zugriff (über importlib,
# siehe _LAZY in dessen __init__.py). PyInstaller sieht solche Importe nicht.
# Dieses Programm benutzt keins davon (ImgBB, imgdb, ReferenceThumb); kommt
# eins dazu, muss sein Modul hier stehen – tests/test_autobuild.py prüft das.
HIDDEN_IMPORTS: list[str] = []

VERSION_FILE = "build_version.py"

OUTPUT_DIR = "output"
BUILD_DIR = "pyinstaller_build"


class BuildAborted(Exception):
    """Der Build bricht mit dieser Meldung ab, bevor etwas geschrieben wird."""


# =========================
# VERSION HELPERS
# =========================

def get_git_version():
    try:
        return subprocess.check_output(
            ["git", "describe", "--tags", "--long"]
        ).decode().strip()
    except Exception:
        return "0.0.0-0-unknown"

def get_git_commit():
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"]
        ).decode().strip()
    except Exception:
        return "unknown"

def get_git_commit_url():
    try:
        # voller Commit-Hash
        commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"]
        ).decode().strip()

        # remote URL (origin)
        remote = subprocess.check_output(
            ["git", "config", "--get", "remote.origin.url"]
        ).decode().strip()

        # SSH-Adresse in HTTPS umwandeln, ".git" am Ende entfernen
        if remote.startswith("git@github.com:"):
            remote = remote.replace("git@github.com:", "https://github.com/", 1)
        remote = remote.removesuffix(".git")

        return f"{remote}/commit/{commit}"

    except Exception:
        return "unknown-commit-url"

def get_build_time():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# =========================
# WRITE VERSION FILE
# =========================

def write_version_file(version, build_time, commit, commit_url):
    content = f'''# AUTO GENERATED FILE
APP_NAME = "{APP_NAME}"
VERSION = "{version}"
BUILD_TIME = "{build_time}"
COMMIT = "{commit}"
COMMIT_URL = "{commit_url}"
BUILD_INFO = "{APP_NAME} \\n{version} \\n{build_time}"
'''

    with open(VERSION_FILE, "w", encoding="utf-8") as f:
        f.write(content)

    print(f"✅ Version file written: {VERSION_FILE}")


# =========================
# CLEAN OUTPUT
# =========================

def clean():
    if os.path.exists(BUILD_DIR):
        shutil.rmtree(BUILD_DIR, ignore_errors=True)

    # remove leftover spec files
    for file in os.listdir("."):
        if file.endswith(".spec"):
            os.remove(file)
            print(f"🧹 removed {file}")

def get_start_menu_programs_dir():
    """Liefert den "Start Menu\\Programs"-Ordner des aktuellen Benutzers
    (das ist der Ordner, aus dem Windows u.a. die An-die-Taskleiste-anheften-
    und Startmenü-Kacheln speist).

    Nutzt SHGetFolderPathW mit CSIDL_PROGRAMS - diese API wird von Windows
    seit Windows 2000 bis einschließlich Windows 11 aus Kompatibilitäts-
    gründen unterstützt und liefert den Pfad auch bei umgeleiteten Profilen
    (z.B. Firmen-Domänen) korrekt.
    """
    CSIDL_PROGRAMS = 0x0002
    SHGFP_TYPE_CURRENT = 0

    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        result = ctypes.windll.shell32.SHGetFolderPathW(
            0, CSIDL_PROGRAMS, 0, SHGFP_TYPE_CURRENT, buf
        )
        if result == 0 and buf.value:
            return buf.value
    except Exception:
        pass

    # Fallback: Pfad ueber die APPDATA-Umgebungsvariable dynamisch ermitteln
    appdata = os.environ.get("APPDATA") or os.path.join(
        "C:\\Users", os.environ.get("USERNAME", ""), "AppData", "Roaming"
    )
    return os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs")


PIN_OK = "📌 Kachel vorhanden - sie startet jetzt den neuen Bau"
PIN_HINT = ('📌 Noch keine Kachel. Einmal anheften: Start > Alle Apps > {name} > Rechtsklick > '
            '"An Start anheften". Alte Kacheln mit Versionsnummer im Namen loesen.')


def start_tile_present(shortcut) -> bool:
    """Steht im Startmenue eine Kachel fuer diese Verknuepfung? Gelesen mit Export-StartLayout."""
    with tempfile.TemporaryDirectory() as tmp:
        layout = os.path.join(tmp, "layout.xml")
        subprocess.run(["powershell", "-NoProfile", "-Command", f"Export-StartLayout -Path '{layout}'"],
                       capture_output=True, timeout=60)
        if not os.path.exists(layout):
            return False
        with open(layout, encoding="utf-8", errors="ignore") as fh:
            text = fh.read().lower()
    return "\\" + os.path.basename(str(shortcut)).lower() in text


def check_start_tile(shortcut) -> None:
    """Meldet, ob die Kachel steht. Anheften kann das Skript sie nicht: Windows 10 laesst
    "An Start anheften" nur den Explorer ausfuehren, jedes andere Programm bekommt
    "Zugriff verweigert". Weil der Name der Verknuepfung keine Version traegt, folgt eine
    einmal angeheftete Kachel jedem weiteren Bau und startet immer die neueste Fassung.
    """
    name = os.path.splitext(os.path.basename(str(shortcut)))[0]
    if start_tile_present(shortcut):
        print(PIN_OK)
    else:
        print(PIN_HINT.format(name=name))


def create_shortcut(app_name, target_exe, working_dir):
    try:
        import pythoncom
        from win32com.shell import shell

        pythoncom.CoInitialize()  # 🔥 CRITICAL FIX

        target_exe = os.path.realpath(os.path.abspath(target_exe))

        if not os.path.exists(target_exe):
            raise FileNotFoundError(target_exe)

        shortcut_dir = get_start_menu_programs_dir()
        os.makedirs(shortcut_dir, exist_ok=True)
        shortcut_path = os.path.realpath(os.path.join(shortcut_dir, f"{app_name}.lnk"))

        shell_link = pythoncom.CoCreateInstance(
            shell.CLSID_ShellLink,
            None,
            pythoncom.CLSCTX_INPROC_SERVER,
            shell.IID_IShellLinkW
        )

        for _ in range(50):
            if os.path.exists(target_exe) and os.path.getsize(target_exe) > 0:
                break
            time.sleep(0.1)
        else:
            raise FileNotFoundError("EXE not ready yet: " + target_exe)

        shell_link.SetPath(target_exe)
        shell_link.SetWorkingDirectory(os.path.abspath(working_dir))
        shell_link.SetDescription(app_name)

        persist_file = shell_link.QueryInterface(pythoncom.IID_IPersistFile)
        persist_file.Save(shortcut_path, 0)

        print(f"🔗 Startmenue-Verknuepfung zeigt auf den neuen Bau: {shortcut_path}")
        check_start_tile(shortcut_path)

    except Exception as e:
        print(f"⚠ Shortcut creation failed: {e}")


# =========================
# SPLASH: VIDEO, PROJEKT, OVERLAY
# =========================

def splash_files():
    """Video und Splash-Projekt aus dem SplashScreenPython-Projekt; ohne Projekt die ältere Tracking-Datei."""
    project = SPLASH_VIDEO_DIR / SPLASH_PROJECT_NAME
    extra = project if project.exists() else SPLASH_VIDEO_DIR / SPLASH_TRACKING_NAME
    return [SPLASH_VIDEO_DIR / SPLASH_VIDEO_NAME, extra]


def bake_splash_overlay(build_info, out_dir, *, allow_no_overlay=False, video=None, project=None):
    """Rechnet den Text des Splash ins Video, mit genau den Werten, die die EXE zeigt.

    Schreibt <video>.overlay.webp und <video>.overlay.json nach out_dir und gibt
    beide Pfade zurück; die EXE bekommt sie neben das Video. Fehlt etwas (Projekt,
    Text-/Look-Einstellungen, qt_splash.bake) oder passt etwas nicht, bricht der
    Build ab (BuildAborted). Mit allow_no_overlay geht es ohne Overlay weiter;
    dann zeichnet der Splash den Text wie beim Start aus dem Quellcode selbst.
    """
    video = Path(video or SPLASH_VIDEO_DIR / SPLASH_VIDEO_NAME)
    project = Path(project or SPLASH_VIDEO_DIR / SPLASH_PROJECT_NAME)

    def give_up(reason):
        if not allow_no_overlay:
            raise BuildAborted(reason)
        print(f"⚠ {reason}")
        print("⚠ --allow-no-overlay: Build ohne Overlay, der Splash zeichnet den Text zur Laufzeit")
        return []

    try:
        from qt_splash import SplashConfig
        from qt_splash.bake import TextContent
        from qt_splash.bake.overlay import bake_overlay
    except ImportError as exc:
        return give_up(f"Splash-Overlay: qt_splash.bake fehlt ({exc}) - pip install -r requirements-dev.txt")
    if not project.exists():
        return give_up(f"Splash-Overlay: Projekt fehlt: {project} - im Splash Studio anlegen "
                       "(SplashScreenPython: python tools/splash_studio.py)")

    text = splash_text(build_info)
    content = TextContent(
        text.program_name, text.version, text.lines,
        text.link.text if text.link is not None else None,
        SplashConfig().version_format,          # wie in ui/splash.py: build_splash_config ändert es nicht
    )
    parts = [text.program_name, text.version, *text.lines, content.link_text]
    print("🖋 Splash-Overlay: " + " · ".join(part for part in parts if part))
    stage = [""]

    def progress(name, done, total):
        if name != stage[0]:
            stage[0] = name
            print(f"   {name} …", flush=True)

    try:
        result = bake_overlay(project, content, Path(out_dir), media=video, progress=progress)
    except Exception as exc:  # BakeError (Text passt nicht, Medium fehlt …) und alles andere
        return give_up(f"Splash-Overlay nicht gerechnet: {type(exc).__name__}: {exc}")

    size_mb = result.overlay.stat().st_size / 1e6
    print(f"✅ Splash-Overlay: {result.frames} Frames, {result.box[0]}x{result.box[1]} px, "
          f"{size_mb:.1f} MB, in {result.seconds:.1f} s")
    return [result.overlay, result.metadata]


# =========================
# PYINSTALLER BUILD
# =========================

def build_pyinstaller(exe_name, splash_overlay=()):
    """splash_overlay: die Dateien von bake_splash_overlay; sie kommen neben das Video."""

    cmd = [
        "pyinstaller",
        "--noconfirm",
        "--onefile",
        "--windowed",

        # output control
        f"--name={exe_name}",
        f"--distpath={OUTPUT_DIR}",
        f"--workpath={BUILD_DIR}",

        "--clean",

        f"--icon={ICON_PATH}",
    ]

    # =========================
    # ADD DATA FIXED MAPPING
    # =========================
    for source, target in ASSET_PATHS.items():
        if os.path.exists(source):
            cmd.append(f"--add-data={source}{os.pathsep}{target}")

    for splash_file in [*splash_files(), *map(Path, splash_overlay)]:
        if splash_file.exists():
            cmd.append(f"--add-data={splash_file}{os.pathsep}{BUNDLED_VIDEO_DIR}")
        else:
            print(f"⚠ Splash-Datei fehlt, Build ohne sie: {splash_file}")

    # =========================
    # NACHGELADENE MODULE (von PyInstaller nicht erkannt)
    # =========================
    for module in HIDDEN_IMPORTS:
        cmd.append(f"--hidden-import={module}")

    cmd.append(ENTRY_SCRIPT)

    print("\n🚀 Running build:\n")
    print(" ".join(cmd))
    print("\n")

    subprocess.run(cmd, check=True)


# =========================
# CONFIG.INI NEBEN DIE EXE
# =========================

def copy_config(output_dir):
    """Kopiert die config.ini aus dem Projektordner in den Ausgabeordner.

    Die EXE liest die config.ini neben sich (core/paths.py). Eine dort schon
    vorhandene wird überschrieben: maßgeblich ist die im Projektordner.
    Fehlt sie, legt die EXE beim ersten Start eine mit Standardwerten an.
    """
    source = Path(CONFIG_FILE_NAME)
    target = Path(output_dir) / CONFIG_FILE_NAME

    if not source.exists():
        print(f"⚠ {source.resolve()} fehlt - die EXE legt beim ersten Start eine neue an.")
        return

    replaced = target.exists()
    shutil.copy2(source, target)
    if replaced:
        print(f"📄 {CONFIG_FILE_NAME} nach {target.resolve()} kopiert (vorhandene ersetzt)")
    else:
        print(f"📄 {CONFIG_FILE_NAME} nach {target.resolve()} kopiert")


# =========================
# MAIN
# =========================

def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=f"Baut die EXE von {APP_NAME} mit PyInstaller.")
    parser.add_argument(
        "--allow-no-overlay", action="store_true",
        help="Auch bauen, wenn der Splash-Text nicht ins Video gerechnet werden kann "
             "(der Splash zeichnet ihn dann zur Laufzeit)",
    )
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    # Alle Pfade oben, git und PyInstaller arbeiten relativ zum Projektordner. Der Bau darf
    # deshalb nicht davon abhaengen, aus welchem Ordner er gestartet wird.
    os.chdir(Path(__file__).resolve().parent)
    print("🔧 Build started...")

    version = get_git_version()
    build_time = get_build_time()
    commit = get_git_commit()
    commit_url = get_git_commit_url()

    print(f"📦 Git Version: {version}")
    print(f"⏱ Build Time: {build_time}")
    print(f"🔗 Commit: {commit}")
    print(f"🌐 Commit URL: {commit_url}")

    safe_app = APP_NAME.replace(" ", "")
    safe_version = version.replace("+", "_").replace(" ", "_")
    exe_name = f"{safe_app}_{safe_version}"

    # Das Overlay nur für diesen Build; PyInstaller kopiert es in die EXE
    with tempfile.TemporaryDirectory(prefix="splash_overlay_") as overlay_dir:
        try:
            build_info = BuildInfo(APP_NAME, version, build_time, commit, commit_url)
            splash_overlay = bake_splash_overlay(
                build_info, Path(overlay_dir), allow_no_overlay=args.allow_no_overlay
            )
        except BuildAborted as exc:
            print(f"\n❌ Build abgebrochen: {exc}")
            print("   Ohne gerechneten Splash-Text bauen: python AUTOBUILD.py --allow-no-overlay")
            return 1

        write_version_file(version, build_time, commit, commit_url)
        build_pyinstaller(exe_name, splash_overlay)

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    copy_config(OUTPUT_DIR)

    exe_file = f"{exe_name}.exe"
    exe_path = os.path.abspath(os.path.join(OUTPUT_DIR, exe_file))

    create_shortcut(safe_app, exe_path, OUTPUT_DIR)
    clean()

    print("\n✅ DONE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
