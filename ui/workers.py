# workers.py
#
# Der Hintergrund-Thread eines Laufs und der Weg seiner Meldungen ins Fenster.
#
# Wie im LeechForum: Der Lauf legt jede Meldung als Ereignis in eine
# Warteschlange, das Fenster holt sie alle 50 ms ab (MainWindow._pump). So
# kommen die Balken in einem ruhigen Takt nach, egal wie viele Slots
# gleichzeitig melden, und der Lauf wartet nie auf die Oberfläche.

from __future__ import annotations

import asyncio
import queue
from dataclasses import replace

from PyQt6.QtCore import QThread

from core.models import AlbumInfo, AlbumProgress, JobSettings, Reporter
from core.runner import run_job


class QueueReporter(Reporter):
    """Reporter, der jede Meldung als (name, *args) in eine Warteschlange legt.

    name ist der Methodenname; MainWindow ruft dafür seine Methode _on_<name> auf.
    """

    def __init__(self) -> None:
        self.events: queue.SimpleQueue[tuple] = queue.SimpleQueue()

    def _post(self, *event) -> None:
        self.events.put(event)

    def drain(self) -> list[tuple]:
        """Alle bisher eingegangenen Ereignisse, in ihrer Reihenfolge."""
        out = []
        try:
            while True:
                out.append(self.events.get_nowait())
        except queue.Empty:
            pass
        return out

    def info(self, text: str) -> None:
        self._post("info", text)

    def warning(self, text: str) -> None:
        self._post("warning", text)

    def error(self, text: str) -> None:
        self._post("error", text)

    def abort(self, text: str) -> None:
        self._post("abort", text)

    def category_started(self, path_parts: list[str]) -> None:
        self._post("category_started", list(path_parts))

    def album_found(self, album: AlbumInfo) -> None:
        self._post("album_found", replace(album, path_parts=list(album.path_parts)))

    def album_started(self, album: AlbumInfo, number: int, total: int) -> None:
        self._post("album_started", album, number, total)

    def album_finished(self, album: AlbumInfo, complete: bool) -> None:
        self._post("album_finished", album, complete)

    def progress(self, progress: AlbumProgress) -> None:
        self._post("progress", progress)

    def slot_started(self, slot: int, filename: str) -> None:
        self._post("slot_started", slot, filename)

    def slot_progress(self, slot: int, received: int, total: int) -> None:
        self._post("slot_progress", slot, received, total)

    def slot_finished(self, slot: int, filename: str, state: str, text: str) -> None:
        self._post("slot_finished", slot, filename, state, text)


def coalesce(events: list[tuple]) -> list[tuple]:
    """Fasst die Ereignisse eines Takts zusammen, ohne ihre Wirkung zu ändern.

    Von mehreren slot_progress desselben Slots zählt nur das letzte – es sei
    denn, dazwischen beginnt oder endet eine Datei. Ebenso zählt von mehreren
    progress-Ständen nur der letzte. So zeichnet jeder Balken höchstens einmal
    pro Takt neu.
    """
    out: list[tuple] = []
    last_progress_at: dict[int, int] = {}     # Slot → Index in out
    last_album_progress: int | None = None
    for event in events:
        name = event[0]
        if name == "slot_progress":
            slot = event[1]
            if slot in last_progress_at:
                out[last_progress_at[slot]] = event
                continue
            last_progress_at[slot] = len(out)
        elif name in ("slot_started", "slot_finished"):
            last_progress_at.pop(event[1], None)
        elif name == "progress":
            if last_album_progress is not None:
                out[last_album_progress] = event
                continue
            last_album_progress = len(out)
        elif name == "album_started":
            last_album_progress = None
        out.append(event)
    return out


class DownloadThread(QThread):
    """Führt einen Lauf (core.runner.run_job) in einer eigenen asyncio-Schleife aus."""

    def __init__(self, settings: JobSettings, reporter: Reporter) -> None:
        super().__init__()
        self.settings = settings
        self.reporter = reporter
        self._loop: asyncio.AbstractEventLoop | None = None
        self._abort: asyncio.Event | None = None
        self._stop_requested = False

    def stop(self) -> None:
        """Bittet den Lauf aufzuhören. Kehrt sofort zurück; finished folgt,
        sobald laufende Anfragen abgebrochen und .part-Dateien weggeräumt sind."""
        self._stop_requested = True    # falls die Schleife noch gar nicht läuft
        loop, abort = self._loop, self._abort
        if loop is not None and abort is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(abort.set)
            except RuntimeError:
                pass   # Schleife hat sich gerade geschlossen

    def run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._abort = asyncio.Event()
        self._loop = loop
        if self._stop_requested:       # Stopp kam, bevor die Schleife stand
            self._abort.set()
        try:
            loop.run_until_complete(run_job(self.settings, self.reporter, self._abort))
        except Exception as e:
            self.reporter.error(f"Kritischer Fehler: {type(e).__name__}: {e}")
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
                loop.run_until_complete(loop.shutdown_default_executor())
            finally:
                self._loop = None
                loop.close()
