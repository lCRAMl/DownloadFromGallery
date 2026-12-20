# tree.py
#
# Die Gallery-Struktur rechts: Kategorien, Unterkategorien und Alben als Baum,
# beliebig tief, mit dem Zustand jedes Albums.
#
# Nach "Struktur laden" wählt man hier aus, was heruntergeladen wird: Jedes
# Album hat ein Häkchen, jede Kategorie auch – sie hakt alle Alben darunter
# an oder ab und zeigt "teilweise", wenn nur einige gewählt sind. Neue und
# unvollständige Alben sind vorausgewählt, fertige nicht.
#
# Der Baum zeigt immer, wo gerade gearbeitet wird: beim Crawlen die Kategorie,
# die gerade gelesen wird, und das zuletzt gefundene Album; beim Herunterladen
# das aktive Album – aufgeklappt und mittig, auch wenn man zwischendurch
# selbst woanders hingescrollt hat.
#
# Schlüssel eines Albums ist seine thumbnails.php-URL: Sie ist in der Gallery
# eindeutig und bleibt gleich, egal wohin heruntergeladen wird.

from __future__ import annotations

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView, QTreeWidget, QTreeWidgetItem, QTreeWidgetItemIterator, QWidget,
)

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
    (STATUS_COLORS["skip"], "Schon fertig"),
    (STATUS_COLORS["done"], "Fertig"),
    (STATUS_COLORS["incomplete"], "Unvollständig"),
]

# Diese Zustände sind nach dem Laden vorausgewählt
PRESELECTED = ("new", "resume")

# Hintergrund des Eintrags, an dem gerade gearbeitet wird
ACTIVE_BACKGROUND = "#1a3a5a"
_NO_BACKGROUND = QColor(0, 0, 0, 0)

_ICONS = {"new": "🆕", "resume": "▶", "skip": "⏭", "done": "✓", "incomplete": "⚠", "active": "⏳"}
_ICON_CHARS = "".join(_ICONS.values()) + " "

_CHECKABLE = Qt.ItemFlag.ItemIsUserCheckable


def _check(checked: bool) -> Qt.CheckState:
    return Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked


class GalleryTreeWidget(QTreeWidget):
    """Zeigt Kategorien / Unterkategorien / Alben als Baum – beliebig tief."""

    # (gewählte Alben, Alben insgesamt) – nach jeder Änderung der Auswahl
    selection_changed = pyqtSignal(int, int)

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
            /* Häkchen wie die Halo-Kästchen: feiner Rahmen, angehakt ein
               gefüllter Kern, "teilweise" ein blasser Kern */
            QTreeWidget::indicator {
                width:9px; height:9px; padding:2px; background-clip:content;
                border:1px solid #8a8a8a; background-color:transparent;
            }
            QTreeWidget::indicator:checked { border-color:#5a8cff; background-color:#5a8cff; }
            QTreeWidget::indicator:indeterminate { border-color:#5a8cff; background-color:#30466e; }
            QTreeWidget::indicator:disabled { border-color:#555; }
        """)
        # Knoten-Cache: tuple(path_parts) → QTreeWidgetItem (für Kategorie-Knoten)
        self._node_cache:  dict[tuple, QTreeWidgetItem] = {}
        # Album-Schlüssel (thumb_url) → Eintrag, Album, Zustand
        self._album_items: dict[str, QTreeWidgetItem] = {}
        self._albums:      dict[str, AlbumInfo] = {}
        self._album_state: dict[str, str] = {}
        self._active_key: str | None = None
        self._active_category: QTreeWidgetItem | None = None
        self._checkable = True
        # Mitscrollen einmal pro Durchlauf der Ereignisschleife statt bei jedem
        # Album: scrollToItem rechnet das Layout des ganzen Baums neu, und beim
        # Laden kommen Hunderte Alben in kurzer Folge.
        self._reveal_target: QTreeWidgetItem | None = None
        self._reveal_pending = False

        # Viele Häkchen ändern sich auf einmal (Kategorie, "Alle") – gezählt
        # wird einmal danach.
        self._count_pending = False
        self.itemChanged.connect(self._schedule_count)

    # ------------------------------------------------------------------
    # Aufbau
    # ------------------------------------------------------------------

    def _reveal(self, item: QTreeWidgetItem) -> None:
        """Klappt die Eltern auf und rückt item in die Mitte der Ansicht –
        sobald die Ereignisschleife wieder dran ist; bis dahin gilt der jeweils
        letzte Aufruf."""
        self._reveal_target = item
        if not self._reveal_pending:
            self._reveal_pending = True
            QTimer.singleShot(0, self._reveal_now)

    def _reveal_now(self) -> None:
        self._reveal_pending = False
        item, self._reveal_target = self._reveal_target, None
        if item is None:
            return
        parent = item.parent()
        while parent is not None:
            parent.setExpanded(True)
            parent = parent.parent()
        self.scrollToItem(item, QAbstractItemView.ScrollHint.PositionAtCenter)

    def _item_flags(self, category: bool) -> Qt.ItemFlag:
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if category:
            # Das Häkchen einer Kategorie folgt ihren Alben, und ein Klick
            # darauf hakt alle Alben darunter an oder ab.
            flags |= Qt.ItemFlag.ItemIsAutoTristate
        if self._checkable:
            flags |= _CHECKABLE
        return flags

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

        item.setFlags(self._item_flags(category=True))
        # Ein eigener Wert, solange die Kategorie noch leer ist; sobald Alben
        # darunter hängen, rechnet Qt ihn aus deren Häkchen aus.
        item.setCheckState(0, Qt.CheckState.Unchecked)
        self.expandItem(item)
        self._node_cache[key] = item
        return item

    def add_album(self, info: AlbumInfo) -> None:
        parent = self._get_or_create_node(info.path_parts) if info.path_parts else self.invisibleRootItem()
        key = info.thumb_url
        item = QTreeWidgetItem(parent, [info.name])
        item.setToolTip(0, f"{info.dest_folder}\n{info.thumb_url}")
        item.setFlags(self._item_flags(category=False))
        item.setCheckState(0, _check(info.status in PRESELECTED))
        self._album_items[key] = item
        self._albums[key] = info
        self._show(key, info.status)
        if self._active_category is not None:
            # Beim Crawlen: dem neuesten Fund folgen – er liegt in der Kategorie,
            # die gerade gelesen wird.
            self._reveal(item)

    # ------------------------------------------------------------------
    # Auswahl
    # ------------------------------------------------------------------

    def album_count(self) -> int:
        return len(self._album_items)

    def selected_albums(self) -> list[AlbumInfo]:
        """Die angehakten Alben, in der Reihenfolge, in der sie gefunden wurden."""
        return [
            self._albums[key] for key, item in self._album_items.items()
            if item.checkState(0) == Qt.CheckState.Checked
        ]

    def select(self, which: str) -> None:
        """which: "all", "none" oder "pending" (neu und unvollständig)."""
        for key, item in self._album_items.items():
            if which == "all":
                checked = True
            elif which == "none":
                checked = False
            else:
                checked = self._album_state.get(key) in PRESELECTED + ("incomplete",)
            item.setCheckState(0, _check(checked))

    def set_checkable(self, checkable: bool) -> None:
        """Während eines Laufs bleibt die Auswahl stehen: Häkchen sichtbar, aber gesperrt."""
        self._checkable = checkable
        iterator = QTreeWidgetItemIterator(self)
        while iterator.value():
            item = iterator.value()
            flags = item.flags()
            item.setFlags(flags | _CHECKABLE if checkable else flags & ~_CHECKABLE)
            iterator += 1

    def _schedule_count(self, *_args) -> None:
        if not self._count_pending:
            self._count_pending = True
            QTimer.singleShot(0, self._emit_count)

    def _emit_count(self) -> None:
        self._count_pending = False
        self.selection_changed.emit(len(self.selected_albums()), self.album_count())

    # ------------------------------------------------------------------
    # Wo gerade gearbeitet wird
    # ------------------------------------------------------------------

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

    def set_active(self, key: str) -> None:
        """Dieses Album wird jetzt heruntergeladen: hervorheben und zeigen."""
        self._clear_category()
        self._clear_active_album()
        if key in self._album_items:
            self._show(key, self._album_state.get(key, "new"), active=True)
            self._active_key = key
            self._reveal(self._album_items[key])

    def _clear_active_album(self) -> None:
        if self._active_key is not None:
            self._show(self._active_key, self._album_state.get(self._active_key, "new"))
            self._active_key = None

    def clear_activity(self) -> None:
        """Nach dem Lauf: keine Hervorhebung mehr."""
        self._clear_category()
        self._clear_active_album()

    def set_finished(self, key: str, complete: bool) -> None:
        """Album fertig heruntergeladen. Ein vollständiges wird abgewählt, damit
        ein weiterer Download nur noch den Rest holt."""
        self._show(key, "done" if complete else "incomplete")
        if complete and key in self._album_items:
            self._album_items[key].setCheckState(0, Qt.CheckState.Unchecked)
        if self._active_key == key:
            self._active_key = None

    def clear_tree(self) -> None:
        self._reveal_target = None          # gehört zu den Einträgen, die gleich verschwinden
        self.clear()
        self._node_cache.clear()
        self._album_items.clear()
        self._albums.clear()
        self._album_state.clear()
        self._active_key = None
        self._active_category = None
        self._schedule_count()
