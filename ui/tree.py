# tree.py
#
# Die Gallery-Struktur rechts: Kategorien, Unterkategorien und Alben als Baum,
# beliebig tief, mit dem Zustand jedes Albums.
#
# Der Baum zeigt immer, wo gerade gearbeitet wird: beim Crawlen die Kategorie,
# die gerade gelesen wird, und das zuletzt gefundene Album; beim Herunterladen
# das aktive Album – aufgeklappt und mittig, auch wenn man zwischendurch
# selbst woanders hingescrollt hat.

from __future__ import annotations

from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QAbstractItemView, QTreeWidget, QTreeWidgetItem, QWidget

from core.models import AlbumInfo
from ui.controls import ScrollBar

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
    (STATUS_COLORS["skip"], "Überspringen"),
    (STATUS_COLORS["done"], "Fertig"),
    (STATUS_COLORS["incomplete"], "Unvollständig"),
]

# Hintergrund des Eintrags, an dem gerade gearbeitet wird
ACTIVE_BACKGROUND = "#1a3a5a"
_NO_BACKGROUND = QColor(0, 0, 0, 0)

_ICONS = {"new": "🆕", "resume": "▶", "skip": "⏭", "done": "✓", "incomplete": "⚠", "active": "⏳"}
_ICON_CHARS = "".join(_ICONS.values()) + " "


class GalleryTreeWidget(QTreeWidget):
    """Zeigt Kategorien / Unterkategorien / Alben als Baum – beliebig tief."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setHeaderHidden(True)
        self.setAnimated(True)
        self.setVerticalScrollBar(ScrollBar(self))
        self.setStyleSheet("""
            QTreeWidget {
                background:#141414; border:1px solid #333;
                font-family:Segoe UI; font-size:11px; color:#c0c0c0;
            }
            QTreeWidget::item:selected { background:#2a3a5a; }
            QTreeWidget::item { padding:2px 0; }
        """)
        # Knoten-Cache: tuple(path_parts) → QTreeWidgetItem (für Kategorie-Knoten)
        self._node_cache:  dict[tuple, QTreeWidgetItem] = {}
        # album dest_folder str → (QTreeWidgetItem, Zustand)
        self._album_items: dict[str, QTreeWidgetItem] = {}
        self._album_state: dict[str, str] = {}
        self._active_key: str | None = None
        self._active_category: QTreeWidgetItem | None = None

    def _reveal(self, item: QTreeWidgetItem) -> None:
        """Klappt die Eltern auf und rückt item in die Mitte der Ansicht."""
        parent = item.parent()
        while parent is not None:
            parent.setExpanded(True)
            parent = parent.parent()
        self.scrollToItem(item, QAbstractItemView.ScrollHint.PositionAtCenter)

    def _get_or_create_node(self, path_parts: list[str]) -> QTreeWidgetItem:
        """Knoten für einen Kategorie-Pfad; legt ihn und alle Eltern bei Bedarf an."""
        key = tuple(path_parts)
        if key in self._node_cache:
            return self._node_cache[key]

        if len(path_parts) == 1:
            item = QTreeWidgetItem(self, [f"📁 {path_parts[0]}"])
            item.setForeground(0, QColor("#8ab4f8"))
            font = item.font(0)
            font.setBold(True)
            item.setFont(0, font)
        else:
            parent_item = self._get_or_create_node(path_parts[:-1])
            item = QTreeWidgetItem(parent_item, [f"📂 {path_parts[-1]}"])
            item.setForeground(0, QColor("#a0c8f0"))

        self.expandItem(item)
        self._node_cache[key] = item
        return item

    def add_album(self, info: AlbumInfo) -> None:
        parent = self._get_or_create_node(info.path_parts) if info.path_parts else self.invisibleRootItem()
        key = str(info.dest_folder)
        item = QTreeWidgetItem(parent, [info.name])
        item.setToolTip(0, key)
        self._album_items[key] = item
        self._show(key, info.status)
        if self._active_category is not None:
            # Beim Crawlen: dem neuesten Fund folgen – er liegt in der Kategorie,
            # die gerade gelesen wird.
            self._reveal(item)

    def show_category(self, path_parts: list[str]) -> None:
        """Der Crawler liest jetzt diese Kategorie: hervorheben und zeigen."""
        if not path_parts:
            return
        self._clear_category()
        item = self._get_or_create_node(path_parts)
        item.setBackground(0, QColor(ACTIVE_BACKGROUND))
        self._active_category = item
        self._reveal(item)

    def _clear_category(self) -> None:
        if self._active_category is not None:
            self._active_category.setBackground(0, _NO_BACKGROUND)
            self._active_category = None

    def _show(self, key: str, state: str, active: bool = False) -> None:
        item = self._album_items.get(key)
        if item is None:
            return
        name = item.text(0).lstrip(_ICON_CHARS)
        icon = _ICONS["active"] if active else _ICONS.get(state, "•")
        item.setText(0, f"{icon} {name}")
        item.setForeground(0, QColor(STATUS_COLORS["active" if active else state]))
        item.setBackground(0, QColor(ACTIVE_BACKGROUND) if active else _NO_BACKGROUND)
        self._album_state[key] = state

    def set_active(self, folder: str) -> None:
        """Dieses Album wird jetzt heruntergeladen: hervorheben und zeigen."""
        self._clear_category()
        self._clear_active_album()
        if folder in self._album_items:
            self._show(folder, self._album_state.get(folder, "new"), active=True)
            self._active_key = folder
            self._reveal(self._album_items[folder])

    def _clear_active_album(self) -> None:
        if self._active_key is not None:
            self._show(self._active_key, self._album_state.get(self._active_key, "new"))
            self._active_key = None

    def clear_activity(self) -> None:
        """Nach dem Lauf: keine Hervorhebung mehr."""
        self._clear_category()
        self._clear_active_album()

    def set_finished(self, folder: str, complete: bool) -> None:
        self._show(folder, "done" if complete else "incomplete")
        if self._active_key == folder:
            self._active_key = None

    def clear_tree(self) -> None:
        self.clear()
        self._node_cache.clear()
        self._album_items.clear()
        self._album_state.clear()
        self._active_key = None
        self._active_category = None
