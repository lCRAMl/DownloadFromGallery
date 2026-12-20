# tree.py
#
# Die Gallery-Struktur rechts: Kategorien, Unterkategorien und Alben als Baum,
# beliebig tief, mit dem Zustand jedes Albums.
#
# Das Gerüst kommt aus qt-controls-pyrs (HaloTreeWidget, eingestellt in
# ui/controls.py als Tree): Häkchen im Halo-Stil, Gruppen, die ihre Einträge
# an- oder abhaken, Hervorhebung mit Mitscrollen und der Rechtsklick
# "Im Explorer öffnen". Hier steht nur, was an der Gallery hängt:
#
#   - Kategorien mit Ordnersymbol, Alben mit Zustand (Neu, Fortsetzen, …)
#     in Farbe und Symbol
#   - Vorauswahl: neue und unvollständige Alben sind angehakt
#   - Jedes Album kennt seinen Zielordner, die Kategorien damit die
#     Elternordner. Sobald ein Ordner existiert (also etwas heruntergeladen
#     ist), öffnet ein Rechtsklick ihn im Explorer.
#   - Der Baum zeigt immer, wo gerade gearbeitet wird: beim Crawlen die
#     Kategorie, die gerade gelesen wird, und das zuletzt gefundene Album;
#     beim Herunterladen das aktive Album.
#
# Schlüssel eines Albums ist seine thumbnails.php-URL: Sie ist in der Gallery
# eindeutig und bleibt gleich, egal wohin heruntergeladen wird.

from __future__ import annotations

from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import QTreeWidgetItem, QWidget

from core.models import AlbumInfo
from ui.controls import Tree

STATUS_COLORS = {
    "new":        "#5a8aff",
    "resume":     "#f0c040",
    "skip":       "#555555",
    "active":     "#ffffff",
    "done":       "#3abf6a",
    "incomplete": "#e07a3a",
}

# Legende unter dem Baum: (Farbe, Text)
LEGEND = [
    (STATUS_COLORS["new"], "Neu"),
    (STATUS_COLORS["resume"], "Fortsetzen"),
    (STATUS_COLORS["skip"], "Schon fertig"),
    (STATUS_COLORS["done"], "Fertig"),
    (STATUS_COLORS["incomplete"], "Unvollständig"),
]

# Diese Zustände sind nach dem Laden vorausgewählt
PRESELECTED = ("new", "resume")

_ICONS = {"new": "🆕", "resume": "▶", "skip": "⏭", "done": "✓", "incomplete": "⚠", "active": "⏳"}
_ICON_CHARS = "".join(_ICONS.values()) + " "


class GalleryTreeWidget(Tree):
    """Kategorien / Unterkategorien / Alben als Baum – beliebig tief."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        font = QFont("Segoe UI")
        font.setPixelSize(11)
        self.setFont(font)
        self._album_state: dict[str, str] = {}
        self._active_key: str | None = None
        self._crawling = False

    # ------------------------------------------------------------------
    # Aufbau
    # ------------------------------------------------------------------

    def decorate_group(self, item: QTreeWidgetItem, path: tuple[str, ...]) -> None:
        super().decorate_group(item, path)      # oberste Ebene fett
        if len(path) == 1:
            item.setText(0, f"📁 {path[0]}")
            item.setForeground(0, QColor("#8ab4f8"))
        else:
            item.setText(0, f"📂 {path[-1]}")
            item.setForeground(0, QColor("#a0c8f0"))

    def add_album(self, info: AlbumInfo) -> None:
        item = self.add_entry(
            info.thumb_url, info.name, info.path_parts,
            checked=info.status in PRESELECTED, data=info, folder=info.dest_folder,
        )
        item.setToolTip(0, f"{info.dest_folder}\n{info.thumb_url}")
        self._show(info.thumb_url, info.status)
        if self._crawling:
            # Beim Crawlen: dem neuesten Fund folgen – er liegt in der Kategorie,
            # die gerade gelesen wird.
            self.reveal(item)

    def clear(self) -> None:
        super().clear()
        self._album_state.clear()
        self._active_key = None
        self._crawling = False

    # ------------------------------------------------------------------
    # Auswahl
    # ------------------------------------------------------------------

    def album_count(self) -> int:
        return self.entry_count()

    def selected_albums(self) -> list[AlbumInfo]:
        """Die angehakten Alben, in der Reihenfolge, in der sie gefunden wurden."""
        return self.checked_data()

    def select(self, which: str) -> None:
        """which: "all", "none" oder "pending" (neu und unvollständig)."""
        if which == "all":
            self.check_all(True)
        elif which == "none":
            self.check_all(False)
        else:
            pending = PRESELECTED + ("incomplete",)
            self.check_where(lambda key, _album: self._album_state.get(key) in pending)

    # ------------------------------------------------------------------
    # Zustand und wo gerade gearbeitet wird
    # ------------------------------------------------------------------

    def _show(self, key: str, state: str, active: bool = False) -> None:
        item = self.entry(key)
        if item is None:
            return
        name = item.text(0).lstrip(_ICON_CHARS)
        icon = _ICONS["active"] if active else _ICONS.get(state, "•")
        item.setText(0, f"{icon} {name}")
        item.setForeground(0, QColor(STATUS_COLORS["active" if active else state]))
        self._album_state[key] = state

    def show_category(self, path_parts: list[str]) -> None:
        """Der Crawler liest jetzt diese Kategorie: hervorheben und zeigen."""
        if not path_parts:
            return
        self._clear_active_album()
        self._crawling = True
        self.highlight(self.group(path_parts))

    def set_active(self, key: str) -> None:
        """Dieses Album wird jetzt heruntergeladen: hervorheben und zeigen."""
        self._crawling = False
        self._clear_active_album()
        item = self.entry(key)
        if item is None:
            self.highlight(None)
            return
        self._show(key, self._album_state.get(key, "new"), active=True)
        self._active_key = key
        self.highlight(item)

    def _clear_active_album(self) -> None:
        if self._active_key is not None:
            self._show(self._active_key, self._album_state.get(self._active_key, "new"))
            self._active_key = None

    def clear_activity(self) -> None:
        """Nach dem Lauf: keine Hervorhebung mehr."""
        self._crawling = False
        self._clear_active_album()
        self.highlight(None)

    def set_finished(self, key: str, complete: bool) -> None:
        """Album fertig heruntergeladen. Ein vollständiges wird abgewählt, damit
        ein weiterer Download nur noch den Rest holt."""
        self._show(key, "done" if complete else "incomplete")
        if complete and self.entry(key) is not None:
            self.set_checked(key, False)
        if self._active_key == key:
            self._active_key = None
            self.highlight(None, reveal=False)
