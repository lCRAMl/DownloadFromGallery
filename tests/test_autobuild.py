import ast
from pathlib import Path

import AUTOBUILD
from core.paths import PROJECT_DIR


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
    for splash_file in AUTOBUILD.SPLASH_FILES:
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
