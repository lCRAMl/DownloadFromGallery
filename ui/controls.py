# controls.py
#
# Die Bedienelemente aus qt-controls-pyrs, auf dieses Programm eingestellt.
# Was hier von der Sammlung abweicht, steht an einer Stelle statt an jeder
# Fundstelle im Fenster.
#
# Das Formular ist dicht (fünf Zahlenfelder in einer Reihe), deshalb bauen
# die Felder auf den Compact-Fassungen der Sammlung auf. Start/Stopp und ℹ
# sind die großen Halo-Knöpfe wie im APIImageGenerator.

from __future__ import annotations

from qt_controls_pyrs import (
    CompactButton, CompactCheckBox, CompactDoubleSpinBox, CompactGroupBox, CompactLineEdit,
    CompactSpinBox, HaloScrollBar, HaloTabWidget, HaloTreeWidget, PulseHaloButton,
)

# Dieselbe Farbe wie QPalette.Highlight des Programms (ui.py).
ACCENT = "#5a8cff"


class StartButton(PulseHaloButton):
    """Der große Knopf: Start, und solange ein Lauf läuft, Stopp.

    Während des Laufs lösen sich ruhig Striche aus dem Rahmen und wandern nach
    außen, und die Beschriftung blendet auf "⏹ Stopp" über. Ein Klick darauf
    beendet den Lauf.
    """

    # Die Beschriftung bleibt so stehen, wie sie geschrieben ist.
    UPPERCASE = False
    HEIGHT = 40
    # Das Fenster schaltet die Anzeige selbst ein und aus: ein Klick allein
    # soll noch nichts starten – sonst liefe sie auch, wenn die URL fehlt.
    AUTO_BUSY = False
    ACCENT = ACCENT
    # Ein Durchlauf der wandernden Striche. Länger heißt ruhiger.
    CYCLE_MS = 2800
    RADIUS = 0


class InfoButton(StartButton):
    """ℹ neben dem Start-Knopf: zeigt den Splash mit Version und Commit."""


class Field(CompactLineEdit):
    """Einzeilige Eingabe (URL, Zielordner, Proxy, FlareSolverr)."""
    RADIUS = 0


class IntSpin(CompactSpinBox):
    """Ganzzahl-Feld (parallele Downloads, Auflösung, Delay)."""
    RADIUS = 0
    ACCENT = ACCENT


class FloatSpin(CompactDoubleSpinBox):
    """Kommazahl-Feld (Rate-Limit)."""
    RADIUS = 0
    ACCENT = ACCENT


class OptionCheckBox(CompactCheckBox):
    """Die Kästchen: SSL und Hybrid-Modus.

    Angehakt füllt sich innen ein Kern, und einmal läuft ein Strich aus dem
    Rahmen nach außen – die Bewegung des Start-Knopfes, im Kleinen.
    """
    RADIUS = 0
    ACCENT = ACCENT


class SmallButton(CompactButton):
    """Kleine Knöpfe: 📂 und die Schnellauswahl im Reiter Proxy."""
    RADIUS = 0
    UPPERCASE = False


class Group(CompactGroupBox):
    """Rahmen um Gesamtfortschritt, aktive Downloads, Log und Gallery-Struktur."""
    RADIUS = 0


class Tabs(HaloTabWidget):
    """Reiter Download / Proxy mit gleitendem Strich."""
    ACCENT = ACCENT


class Tree(HaloTreeWidget):
    """Der Baum der Gallery-Struktur: Häkchen zum Auswählen, Hervorhebung,
    Rechtsklick "Im Explorer öffnen" (siehe ui/tree.py)."""
    ACCENT = ACCENT


class ScrollBar(HaloScrollBar):
    """Bildlaufleiste für Log, Slots und Gallery-Baum."""
