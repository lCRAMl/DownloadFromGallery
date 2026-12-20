# logview.py
#
# Das Log: farbige Zeilen, höchstens MAX_LINES (ältere fallen von selbst
# heraus), und es rollt nur mit, solange man unten steht.

from __future__ import annotations

import html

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

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setReadOnly(True)
        self.setMaximumBlockCount(self.MAX_LINES)
        self.setFont(QFont("Consolas", 9))
        self.setVerticalScrollBar(ScrollBar(self))
        self.setStyleSheet("QPlainTextEdit { background: #111; border: 1px solid #333; }")

    def append_line(self, text: str, level: str = "info") -> None:
        bar = self.verticalScrollBar()
        at_bottom = bar.value() >= bar.maximum() - 4
        color = LEVEL_COLORS.get(level, LEVEL_COLORS["info"])
        body = html.escape(text).replace("\n", "<br>").replace("  ", "&nbsp; ")
        self.appendHtml(f'<span style="color:{color}; white-space:pre-wrap">{body}</span>')
        if at_bottom:
            bar.setValue(bar.maximum())
