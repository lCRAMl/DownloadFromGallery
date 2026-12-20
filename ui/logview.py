# logview.py
#
# Das Log: farbige Zeilen, höchstens MAX_LINES (ältere fallen von selbst
# heraus), und es rollt immer mit der neuesten Zeile mit.
#
# Wer selbst nach oben scrollt, um etwas nachzulesen, hält das Mitrollen an.
# Es geht weiter, sobald man wieder unten ist – oder nach RESUME_S Sekunden
# ohne eigenes Scrollen, damit das Log nicht versehentlich stehen bleibt.

from __future__ import annotations

import html
import time
from contextlib import contextmanager

from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QPlainTextEdit, QWidget

from ui.controls import ScrollBar

LEVEL_COLORS = {
    "info":    "#e0e0e0",
    "warning": "#f0c040",
    "error":   "#f04040",
}


class LogView(QPlainTextEdit):
    MAX_LINES = 2000
    # Nach so vielen Sekunden ohne eigenes Scrollen rollt das Log wieder mit
    RESUME_S = 15.0
    # So nah am Ende (in Zeilen) zählt als "unten"
    BOTTOM_SLACK = 2

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setReadOnly(True)
        self.setMaximumBlockCount(self.MAX_LINES)
        self.setFont(QFont("Consolas", 9))
        self.setVerticalScrollBar(ScrollBar(self))
        self.setStyleSheet("QPlainTextEdit { background: #111; border: 1px solid #333; }")
        self._follow = True
        self._user_scrolled_at = 0.0
        # Wertänderungen, die das Log selbst auslöst (neue Zeile, alte fällt
        # heraus, Größe ändert sich), sind kein Scrollen des Benutzers.
        self._internal = False
        bar = self.verticalScrollBar()
        bar.valueChanged.connect(self._on_value_changed)
        # Rechnet Qt das Layout erst nach dem Anhängen nach, wächst nur der
        # Bereich – dann hier ans Ende.
        bar.rangeChanged.connect(self._on_range_changed)

    @contextmanager
    def _self_scrolling(self):
        """Alles darin ist Scrollen des Logs selbst, nicht des Benutzers."""
        previous, self._internal = self._internal, True
        try:
            yield
        finally:
            self._internal = previous

    @property
    def following(self) -> bool:
        return self._follow

    def _on_value_changed(self, value: int) -> None:
        if self._internal:
            return
        bar = self.verticalScrollBar()
        self._follow = value >= bar.maximum() - self.BOTTOM_SLACK
        self._user_scrolled_at = time.monotonic()

    def _on_range_changed(self, _minimum: int, _maximum: int) -> None:
        if self._follow:
            with self._self_scrolling():
                self.scroll_to_end()

    def append_line(self, text: str, level: str = "info") -> None:
        color = LEVEL_COLORS.get(level, LEVEL_COLORS["info"])
        body = html.escape(text).replace("\n", "<br>").replace("  ", "&nbsp; ")
        with self._self_scrolling():
            self.appendHtml(f'<span style="color:{color}; white-space:pre-wrap">{body}</span>')
            if not self._follow and time.monotonic() - self._user_scrolled_at >= self.RESUME_S:
                self._follow = True
            if self._follow:
                self.scroll_to_end()

    def scroll_to_end(self) -> None:
        bar = self.verticalScrollBar()
        bar.setValue(bar.maximum())

    def resizeEvent(self, event) -> None:
        with self._self_scrolling():
            super().resizeEvent(event)
            if self._follow:
                self.scroll_to_end()

    def clear(self) -> None:
        with self._self_scrolling():
            super().clear()
        self._follow = True
