# progress.py
#
# Die Fortschrittsanzeige, wie im LeechForum:
#
#   Gesamtfortschritt   Album, aufgelöste URLs und erledigte Dateien
#   Aktive Downloads    ein fester Balken je Slot (= paralleler Download);
#                       jeder zeigt Datei, Bytes und Ergebnis
#
# Früher kam für jede Datei eine neue Zeile in eine Liste. Die Zeile erschien
# erst mit der Antwort des Servers und war bei kleinen Bildern im selben
# Moment voll. Ein Slot dagegen steht fest, zeigt "startet …", sobald er
# eine Datei übernimmt, und behält sein Ergebnis, bis die nächste kommt.

from __future__ import annotations

from PyQt6.QtCore import QEvent, QSize, Qt
from PyQt6.QtWidgets import QLabel, QProgressBar, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from core.models import SLOT_FAILED, SLOT_OK, SLOT_RETRY, SLOT_SKIPPED, AlbumInfo, AlbumProgress
from ui.controls import Group, ScrollBar

# Höchstens so viele Slots sind ohne Bildlauf zu sehen
VISIBLE_SLOTS = 10

# Farben der Balken je Ergebnis; RUNNING = laufend (Signalfarbe)
RUNNING = "run"
_STATE_COLORS = {
    RUNNING: "#5a8cff",
    SLOT_OK: "#3abf6a",
    SLOT_SKIPPED: "#5f6b7a",
    SLOT_RETRY: "#d0a030",
    SLOT_FAILED: "#bf3a3a",
}
_LABEL_COLORS = {SLOT_RETRY: "#f0c040", SLOT_FAILED: "#f06060"}

_STYLE = """
QProgressBar {
    border: 1px solid rgba(255, 255, 255, 45); border-radius: 0;
    background: #222; color: #e0e0e0; text-align: center; font-size: 11px;
}
""" + "".join(
    f'QProgressBar[state="{state}"]::chunk {{ background: {color}; }}\n'
    for state, color in _STATE_COLORS.items()
)


def fmt_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


class ElidedLabel(QLabel):
    """Einzeilige Beschriftung, die zu langen Text in der Mitte mit „…“ kürzt.

    Ein gewöhnliches QLabel verlangt Platz für seinen ganzen Text. Ein langer
    Albumpfad oder Dateiname machte so das ganze Fenster breiter, und es
    sprang bei jedem neuen Album. Diese Beschriftung nimmt die Breite, die das
    Layout ihr gibt; Anfang und Ende des Textes bleiben sichtbar.
    text() liefert immer den vollen Text.
    """

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full = ""
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setText(text)

    def setText(self, text: str) -> None:
        self._full = text
        self._elide()

    def text(self) -> str:
        return self._full

    def shown_text(self) -> str:
        """Was tatsächlich dasteht (gekürzt, wenn der Platz nicht reicht)."""
        return super().text()

    def _elide(self) -> None:
        width = self.contentsRect().width()
        if width <= 0:          # noch nicht im Layout – erst beim ersten resizeEvent kürzen
            shown = self._full
        else:
            shown = self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideMiddle, width)
        if shown != super().text():
            super().setText(shown)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._elide()        # andere Schrift (Stylesheet) – neu kürzen

    def minimumSizeHint(self) -> QSize:
        return QSize(0, super().minimumSizeHint().height())

    def sizeHint(self) -> QSize:
        return QSize(0, super().sizeHint().height())


def _set_state(bar: QProgressBar, state: str) -> None:
    if bar.property("state") == state:
        return
    bar.setProperty("state", state)
    bar.style().unpolish(bar)
    bar.style().polish(bar)


class SlotView(QWidget):
    """Ein Download-Slot: Zeile mit Datei und Stand, darunter der Balken."""

    def __init__(self, index: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.index = index
        self.filename = ""
        self._label_color: str | None = ""      # "" = noch nie gesetzt
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        self.label = ElidedLabel()
        self.bar = QProgressBar()
        self.bar.setFixedHeight(14)
        self.bar.setTextVisible(False)
        layout.addWidget(self.label)
        layout.addWidget(self.bar)
        self.set_idle()

    @property
    def prefix(self) -> str:
        return f"[Slot {self.index + 1}]"

    def _set_label(self, text: str, state: str = "") -> None:
        self.label.setText(text)
        self.label.setToolTip(text)
        color = _LABEL_COLORS.get(state)
        if color != self._label_color:          # Stylesheet nur bei neuer Farbe – es ist teuer
            self._label_color = color
            self.label.setStyleSheet(f"font-size: 11px; color: {color};" if color else "font-size: 11px;")

    def set_idle(self) -> None:
        self.filename = ""
        self._set_label(f"{self.prefix} frei")
        _set_state(self.bar, RUNNING)
        self.bar.setRange(0, 100)
        self.bar.setValue(0)

    def start(self, filename: str) -> None:
        self.filename = filename
        self._set_label(f"{self.prefix} {filename}  – startet …")
        _set_state(self.bar, RUNNING)
        self.bar.setRange(0, 0)      # unbestimmt, bis der Server antwortet

    def update_progress(self, received: int, total: int) -> None:
        if total > 0:
            pct = min(100.0, received / total * 100)
            self.bar.setRange(0, 100)
            self.bar.setValue(int(pct))
            self._set_label(
                f"{self.prefix} {self.filename}  {fmt_bytes(received)} / {fmt_bytes(total)}  ({pct:.0f}%)"
            )
        else:
            self.bar.setRange(0, 0)
            self._set_label(f"{self.prefix} {self.filename}  {fmt_bytes(received)} (unbekannte Größe)")

    def finish(self, filename: str, state: str, text: str) -> None:
        self.filename = filename
        self._set_label(f"{self.prefix} {filename}  – {text}", state)
        _set_state(self.bar, state)
        self.bar.setRange(0, 100)
        self.bar.setValue(100 if state in (SLOT_OK, SLOT_SKIPPED) else 0)


class ProgressPanel(QWidget):
    """Gesamtfortschritt und die Slots der aktiven Downloads."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setStyleSheet(_STYLE)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        # ---- Gesamtfortschritt ----
        total_group = Group("Gesamtfortschritt")
        total = QVBoxLayout(total_group)
        total.setSpacing(4)
        self.album_label = ElidedLabel("bereit.")
        self.resolve_bar = self._total_bar("URLs aufgelöst: %v / %m")
        self.files_bar = self._total_bar("Dateien erledigt: %v / %m  (%p%)")
        self.detail_label = ElidedLabel("")
        self.detail_label.setStyleSheet("color: #9aa4b0; font-size: 11px;")
        total.addWidget(self.album_label)
        total.addWidget(self.resolve_bar)
        total.addWidget(self.files_bar)
        total.addWidget(self.detail_label)
        layout.addWidget(total_group)

        # ---- Slots ----
        self.slots_group = Group("Aktive Downloads")
        slots_layout = QVBoxLayout(self.slots_group)
        slots_layout.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBar(ScrollBar(self.scroll))
        self._slot_host = QWidget()
        self._slot_layout = QVBoxLayout(self._slot_host)
        self._slot_layout.setContentsMargins(0, 0, 4, 0)
        self._slot_layout.setSpacing(6)
        self._slot_layout.addStretch()
        self.scroll.setWidget(self._slot_host)
        slots_layout.addWidget(self.scroll)
        layout.addWidget(self.slots_group)

        self.slots: list[SlotView] = []
        self.set_slot_count(3)

    @staticmethod
    def _total_bar(fmt: str) -> QProgressBar:
        bar = QProgressBar()
        bar.setFixedHeight(18)
        bar.setFormat(fmt)
        bar.setRange(0, 1)
        bar.setValue(0)
        bar.setProperty("state", RUNNING)
        return bar

    # ------------------------------------------------------------------

    def set_slot_count(self, count: int) -> None:
        """Legt count Slots an (einen je parallelem Download), alle frei."""
        for slot in self.slots:
            self._slot_layout.removeWidget(slot)
            slot.setParent(None)      # sofort weg, nicht erst beim nächsten Durchlauf der Ereignisschleife
            slot.deleteLater()
        self.slots = []
        for index in range(count):
            slot = SlotView(index)
            self._slot_layout.insertWidget(index, slot)
            self.slots.append(slot)
        self.slots_group.setTitle(f"Aktive Downloads ({count} parallel)")
        # Höhe für bis zu VISIBLE_SLOTS Slots, darüber Bildlauf
        row = self.slots[0].sizeHint().height() + self._slot_layout.spacing() if self.slots else 0
        self.scroll.setFixedHeight(min(count, VISIBLE_SLOTS) * row + 4)

    def reset(self, slot_count: int) -> None:
        """Zustand vor einem neuen Lauf."""
        self.set_slot_count(slot_count)
        self.album_label.setText("startet …")
        self._reset_totals()

    def _reset_totals(self) -> None:
        for bar in (self.resolve_bar, self.files_bar):
            bar.setRange(0, 1)
            bar.setValue(0)
        self.detail_label.setText("")

    def set_headline(self, text: str) -> None:
        """Kopfzeile des Gesamtfortschritts, z.B. beim Laden der Struktur."""
        self.album_label.setText(text)
        self.album_label.setToolTip("")

    def finish(self, text: str) -> None:
        """Nach dem Lauf: Slots wieder frei, Gesamtstand bleibt stehen."""
        self.album_label.setText(text)
        for slot in self.slots:
            if slot.bar.maximum() == 0:     # mitten im Download abgebrochen
                slot.set_idle()

    # ---- Ereignisse des Laufs -----------------------------------------

    def album_started(self, album: AlbumInfo, number: int, total: int) -> None:
        prefix = f"Album {number}/{total}: " if total > 1 else "Album: "
        self.album_label.setText(prefix + album.breadcrumb)
        # Gekürzt steht der Pfad nicht ganz da – im Tooltip schon, mit Zielordner
        self.album_label.setToolTip(f"{prefix}{album.breadcrumb}\n{album.dest_folder}")
        self._reset_totals()
        for slot in self.slots:
            slot.set_idle()

    def set_progress(self, p: AlbumProgress) -> None:
        expected = max(p.expected, 1)
        self.resolve_bar.setRange(0, expected)
        self.resolve_bar.setValue(p.resolved)
        self.files_bar.setRange(0, expected)
        self.files_bar.setValue(p.files_done)
        parts = [f"{p.downloaded} geladen"]
        if p.skipped:
            parts.append(f"{p.skipped} schon vorhanden")
        if p.failed:
            parts.append(f"{p.failed} fehlgeschlagen")
        if p.no_image:
            parts.append(f"{p.no_image} ohne Bild")
        if p.resolve_failed:
            parts.append(f"{p.resolve_failed} nicht auflösbar")
        self.detail_label.setText(" · ".join(parts))

    def slot_started(self, slot: int, filename: str) -> None:
        if 0 <= slot < len(self.slots):
            self.slots[slot].start(filename)

    def slot_progress(self, slot: int, received: int, total: int) -> None:
        if 0 <= slot < len(self.slots):
            self.slots[slot].update_progress(received, total)

    def slot_finished(self, slot: int, filename: str, state: str, text: str) -> None:
        if 0 <= slot < len(self.slots):
            self.slots[slot].finish(filename, state, text)
