# ui.py
#
# Das Hauptfenster: Einstellungen in Reitern, Start/Stopp, Fortschritt mit
# einem Balken je Download-Slot, Log; rechts die Gallery-Struktur.
# Die eigentliche Arbeit steckt in core/; das Fenster sammelt die Eingaben,
# startet den DownloadThread und zeigt, was er meldet.

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QCloseEvent, QColor, QIcon, QPalette
from PyQt6.QtWidgets import (
    QApplication, QFileDialog, QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QSplitter,
    QStyleFactory, QVBoxLayout, QWidget,
)
from qt_controls_pyrs import HaloMessageBox, StatusBar, flash_taskbar
from qt_splash import SplashConfig

from core.build_info import BuildInfo
from core.config import AppConfig, ConfigError
from core.models import AlbumInfo, AlbumProgress, JobSettings
from core.paths import resource_path
from ui.controls import (
    Field, FloatSpin, Group, InfoButton, IntSpin, OptionCheckBox, SmallButton, StartButton, Tabs,
)
from ui.logview import LogView
from ui.progress import ProgressPanel
from ui.splash import build_splash_config, show_splash
from ui.tree import LEGEND, GalleryTreeWidget
from ui.workers import DownloadThread, QueueReporter, coalesce

ICON_PATH = "assets/fotostapel.ico"

START_TEXT = "▶  Start"
STOP_TEXT = "⏹  Stopp"
STOPPING_TEXT = "Wird gestoppt …"

# So oft holt das Fenster die Meldungen des Laufs ab (wie im LeechForum)
PUMP_INTERVAL_MS = 50

PROXY_PRESETS = [
    ("Tor", "socks5://127.0.0.1:9050"),
    ("Burp / mitmproxy", "http://127.0.0.1:8080"),
    ("Squid", "http://127.0.0.1:3128"),
]
FLARESOLVERR_PRESETS = [
    ("FlareSolverr (Docker)", "http://localhost:8191/v1"),
    ("FlareSolverr (custom)", "http://localhost:1234"),
]


# ==========================
# Farbschema
# ==========================

def apply_dark_theme(app: QApplication) -> None:
    """Dunkles Fusion-Schema – der Gallery Downloader war schon immer dunkel."""
    app.setStyle(QStyleFactory.create("Fusion"))
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window,          QColor(30, 30, 30))
    palette.setColor(QPalette.ColorRole.WindowText,      QColor(224, 224, 224))
    palette.setColor(QPalette.ColorRole.Base,            QColor(25, 25, 25))
    palette.setColor(QPalette.ColorRole.AlternateBase,   QColor(35, 35, 35))
    palette.setColor(QPalette.ColorRole.ToolTipBase,     QColor(45, 45, 45))
    palette.setColor(QPalette.ColorRole.ToolTipText,     QColor(224, 224, 224))
    palette.setColor(QPalette.ColorRole.Text,            QColor(224, 224, 224))
    palette.setColor(QPalette.ColorRole.Button,          QColor(45, 45, 45))
    palette.setColor(QPalette.ColorRole.ButtonText,      QColor(224, 224, 224))
    palette.setColor(QPalette.ColorRole.Highlight,       QColor(90, 140, 255))
    palette.setColor(QPalette.ColorRole.HighlightedText, Qt.GlobalColor.black)
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Button,     QColor(35, 35, 35))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor(120, 120, 120))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text,       QColor(120, 120, 120))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, QColor(120, 120, 120))
    app.setPalette(palette)


def _label(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setStyleSheet("color:#aaaaaa; font-size:11px;")
    return lbl


# ==========================
# Hauptfenster
# ==========================

class MainWindow(QWidget):
    def __init__(self, config: AppConfig, build_info: BuildInfo) -> None:
        super().__init__()
        self.config = config
        self.build_info = build_info

        self._reporter = QueueReporter()
        self._worker: DownloadThread | None = None
        self._stopping = False
        self._close_when_stopped = False
        self._aborted_by_errors = False

        self.setWindowTitle(build_info.window_title)
        self.setWindowIcon(QIcon(str(resource_path(ICON_PATH))))
        self.resize(1080, 900)

        self._build_ui()
        self._load_config()

        self._pump_timer = QTimer(self)
        self._pump_timer.setInterval(PUMP_INTERVAL_MS)
        self._pump_timer.timeout.connect(self._pump)
        self._pump_timer.start()

    # ------------------------------------------------------------------
    # Aufbau
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 6)
        root.setSpacing(6)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        root.addWidget(splitter, 1)

        # ===================== LINKS =====================
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 8, 0)
        lv.setSpacing(6)

        self.tabs = Tabs()
        self.tabs.addTab(self._build_download_tab(), "⬇  Download")
        self.tabs.addTab(self._build_proxy_tab(), "🔀  Proxy")
        # Nur so hoch wie nötig; den Rest der Höhe bekommt das Log
        self.tabs.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        lv.addWidget(self.tabs)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(0)
        self.start_btn = StartButton(START_TEXT)
        self.start_btn.setBusyText(STOP_TEXT)
        self.start_btn.clicked.connect(self._on_start_clicked)
        self.info_btn = InfoButton("ℹ")
        self.info_btn.setBusyText("ℹ")
        self.info_btn.setToolTip("Info / About")
        self.info_btn.clicked.connect(self._show_splash)
        btn_row.addWidget(self.start_btn, 1)
        btn_row.addWidget(self.info_btn)
        lv.addLayout(btn_row)

        self.progress_panel = ProgressPanel()
        lv.addWidget(self.progress_panel)

        log_group = Group("Log")
        log_layout = QVBoxLayout(log_group)
        self.log = LogView()
        self.log.setMinimumHeight(120)
        log_layout.addWidget(self.log)
        lv.addWidget(log_group, 1)

        # ===================== RECHTS =====================
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(8, 0, 0, 0)
        tree_group = Group("Gallery-Struktur")
        tree_layout = QVBoxLayout(tree_group)
        self.tree = GalleryTreeWidget()
        tree_layout.addWidget(self.tree, 1)
        legend_row = QHBoxLayout()
        for color, text in LEGEND:
            dot = QLabel("●")
            dot.setStyleSheet(f"color:{color}; font-size:14px;")
            lbl = QLabel(text)
            lbl.setStyleSheet("color:#888; font-size:10px; margin-right:8px;")
            legend_row.addWidget(dot)
            legend_row.addWidget(lbl)
        legend_row.addStretch()
        tree_layout.addLayout(legend_row)
        rv.addWidget(tree_group)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([660, 420])

        # ---------- Statuszeile ----------
        # Schwebt über dem Platzhalter und klappt lange Meldungen nach oben
        # auf, statt das Fenster zu vergrößern.
        self.status_slot = QWidget()
        self.status_slot.setFixedHeight(20)
        self.status_slot.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        root.addWidget(self.status_slot)
        self.status = StatusBar(self.status_slot, self)
        self.status.setText("Bereit")

    def _build_download_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(4, 10, 4, 4)
        lay.setSpacing(4)

        lay.addWidget(_label("Gallery URL  (thumbnails.php?album=X  oder  index.php)"))
        self.url_input = Field()
        lay.addWidget(self.url_input)

        lay.addWidget(_label("Zielordner"))
        dest_row = QHBoxLayout()
        self.dest_input = Field()
        self.dest_btn = SmallButton("📂")
        self.dest_btn.setToolTip("Zielordner wählen")
        self.dest_btn.clicked.connect(self._pick_folder)
        dest_row.addWidget(self.dest_input, 1)
        dest_row.addWidget(self.dest_btn)
        lay.addLayout(dest_row)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(2)
        cfg = self.config

        self.prefix_input = Field()
        self.prefix_input.setToolTip("Dateiname im Album-Modus: <Prefix>_001.jpg, _002.jpg …")

        self.parallel_spin = IntSpin()
        self.parallel_spin.setRange(*cfg.PARALLEL_RANGE)
        self.parallel_spin.setToolTip("So viele Bilder werden gleichzeitig geladen – je eines pro Slot.\n"
                                      "Bei schwachen Servern auf 1–2 reduzieren.")

        self.resolve_spin = IntSpin()
        self.resolve_spin.setRange(*cfg.RESOLVE_PARALLEL_RANGE)
        self.resolve_spin.setToolTip("So viele Display-Seiten werden gleichzeitig aufgelöst.\n"
                                     "Bei DB-Fehlern auf 1 reduzieren.")

        self.delay_spin = IntSpin()
        self.delay_spin.setRange(*cfg.DOWNLOAD_DELAY_RANGE)
        self.delay_spin.setToolTip("Pause eines Slots nach jedem Bild (s) – erhöhen bei ConnectErrors")

        self.rl_spin = FloatSpin()
        self.rl_spin.setRange(*cfg.RATE_LIMIT_RANGE)
        self.rl_spin.setSingleStep(0.5)
        self.rl_spin.setDecimals(1)
        self.rl_spin.setToolTip(
            "0 = deaktiviert\n"
            "> 0 = adaptiver Rate-Limiter (AIMD)\n"
            "Mindestabstand in Sekunden zwischen zwei Anfragen – über alle\n"
            "Slots zusammen. Erhöht sich automatisch bei Verbindungsfehlern,\n"
            "verringert sich bei Erfolg."
        )

        columns = [
            ("Datei-Prefix (Album-Modus)", self.prefix_input),
            ("Parallele Downloads", self.parallel_spin),
            ("Parallele URL-Auflösung", self.resolve_spin),
            ("Download-Delay (s)", self.delay_spin),
            ("Rate-Limit (s)", self.rl_spin),
        ]
        for col, (text, widget) in enumerate(columns):
            grid.addWidget(_label(text), 0, col)
            grid.addWidget(widget, 1, col)
            grid.setColumnStretch(col, 1)
        lay.addSpacing(4)
        lay.addLayout(grid)

        check_row = QHBoxLayout()
        check_row.setSpacing(24)
        self.ssl_check = OptionCheckBox("SSL verifizieren")
        self.dryrun_check = OptionCheckBox("Dry-Run")
        self.dryrun_check.setToolTip("Nur crawlen, nichts herunterladen")
        check_row.addWidget(self.ssl_check)
        check_row.addWidget(self.dryrun_check)
        check_row.addStretch()
        lay.addSpacing(6)
        lay.addLayout(check_row)
        lay.addStretch()
        return tab

    def _build_proxy_tab(self) -> QWidget:
        # Kompakt gehalten: Die Reiter sind so hoch wie die höchste Seite, und
        # jeder Pixel mehr hier stünde im Reiter Download als leerer Platz.
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(4, 10, 4, 4)
        lay.setSpacing(4)

        lay.addWidget(_label("HTTP-Proxy  (leer = kein Proxy)"))
        self.proxy_input = Field()
        self.proxy_input.setPlaceholderText("http://benutzer:passwort@host:port  oder  http://host:port")
        self.proxy_input.setToolTip(
            "Alle ausgehenden Verbindungen werden über diesen Proxy geleitet.\n"
            "Unterstützte Formate:\n"
            "  http://host:port\n"
            "  http://user:pass@host:port\n"
            "  socks5://host:port\n"
            "Leer lassen für direkte Verbindung.\n"
            "'SSL verifizieren' abschalten, wenn der Proxy das Zertifikat ersetzt (mitmproxy)."
        )
        lay.addLayout(self._field_with_presets(self.proxy_input, PROXY_PRESETS))

        lay.addSpacing(4)
        lay.addWidget(_label("FlareSolverr API  (leer = nicht verwenden)"))
        self.flaresolverr_input = Field()
        self.flaresolverr_input.setPlaceholderText("http://localhost:8191/v1")
        self.flaresolverr_input.setToolTip(
            "FlareSolverr ist KEIN Proxy sondern eine API, die Bot-Schutz-Seiten\n"
            "(Cloudflare, RynGuard) in einer echten Browser-Sitzung löst.\n\n"
            "Installation:\n"
            "  docker run -d --name flaresolverr -p 8191:8191 ghcr.io/flaresolverr/flaresolverr:latest\n\n"
            "Standard-Endpoint:\n"
            "  http://localhost:8191/v1\n\n"
            "Langsam (~2–30 s pro Seite). Bei RynGuard wartet FlareSolverr beim\n"
            "ersten Aufruf einige Sekunden, bis die Browser-Prüfung durch ist;\n"
            "danach kommen die Seiten derselben Sitzung ohne Wartezeit.\n"
            "Bild-Downloads laufen immer direkt (mit den Cookies aus FlareSolverr)."
        )
        lay.addLayout(self._field_with_presets(self.flaresolverr_input, FLARESOLVERR_PRESETS))

        self.fs_hybrid_check = OptionCheckBox(
            "Hybrid-Modus  (schnell, aber kann bei aggressivem Schutz fehlschlagen)"
        )
        self.fs_hybrid_check.setToolTip(
            "AUS (Default, empfohlen): Alle HTML-Anfragen laufen über\n"
            "  FlareSolverr. Zuverlässig auch bei TLS-Fingerprint-Detection,\n"
            "  Bot-Score-Checks und RynGuard.\n\n"
            "AN: Erste Anfrage geht direkt, FlareSolverr nur wenn ein\n"
            "  Bot-Schutz antwortet. Sehr schnell, wenn die Site nur\n"
            "  Standard-Cloudflare hat. Bei aggressivem Schutz\n"
            "  (TLS-Fingerprint, leere 200-Antworten) → 0 Alben gefunden."
        )
        lay.addSpacing(6)
        lay.addWidget(self.fs_hybrid_check)
        lay.addStretch()
        return tab

    @staticmethod
    def _field_with_presets(field: Field, presets: list[tuple[str, str]]) -> QHBoxLayout:
        """Eingabefeld, rechts daneben die Knöpfe der Schnellauswahl."""
        row = QHBoxLayout()
        row.setSpacing(4)
        row.addWidget(field, 1)
        for text, value in presets:
            btn = SmallButton(text)
            btn.setToolTip(f"Schnellauswahl: {value}")
            btn.clicked.connect(lambda _checked=False, v=value: field.setText(v))
            row.addWidget(btn)
        return row

    # ------------------------------------------------------------------
    # Einstellungen
    # ------------------------------------------------------------------

    def _load_config(self) -> None:
        c = self.config
        self.url_input.setText(c.url)
        self.dest_input.setText(str(c.dest_folder))
        self.prefix_input.setText(c.prefix)
        self.parallel_spin.setValue(c.parallel)
        self.resolve_spin.setValue(c.resolve_parallel)
        self.delay_spin.setValue(c.download_delay_s)
        self.rl_spin.setValue(c.rate_limit_s)
        self.ssl_check.setChecked(c.verify_ssl)
        self.dryrun_check.setChecked(c.dry_run)
        self.proxy_input.setText(c.proxy_url)
        self.flaresolverr_input.setText(c.flaresolverr_url)
        self.fs_hybrid_check.setChecked(c.flaresolverr_hybrid)

    def _save_config(self) -> None:
        c = self.config
        c.url = self.url_input.text().strip()
        c.dest_folder = Path(self.dest_input.text().strip() or str(c.DEFAULT_DEST_FOLDER))
        c.prefix = self.prefix_input.text().strip()
        c.parallel = self.parallel_spin.value()
        c.resolve_parallel = self.resolve_spin.value()
        c.download_delay_s = self.delay_spin.value()
        c.rate_limit_s = self.rl_spin.value()
        c.verify_ssl = self.ssl_check.isChecked()
        c.dry_run = self.dryrun_check.isChecked()
        c.proxy_url = self.proxy_input.text().strip()
        c.flaresolverr_url = self.flaresolverr_input.text().strip()
        c.flaresolverr_hybrid = self.fs_hybrid_check.isChecked()
        try:
            c.save()
        except ConfigError as exc:
            self.status.show_message(f"Einstellungen konnten nicht gespeichert werden: {exc}", "warning")

    def job_settings(self) -> JobSettings:
        """Die Eingaben des Fensters als Auftrag für einen Lauf."""
        return JobSettings(
            url=self.url_input.text().strip(),
            dest=Path(self.dest_input.text().strip()),
            prefix=self.prefix_input.text().strip(),
            parallel=self.parallel_spin.value(),
            resolve_parallel=self.resolve_spin.value(),
            download_delay_s=float(self.delay_spin.value()),
            rate_limit_s=float(self.rl_spin.value()),
            verify_ssl=self.ssl_check.isChecked(),
            dry_run=self.dryrun_check.isChecked(),
            proxy_url=self.proxy_input.text().strip(),
            flaresolverr_url=self.flaresolverr_input.text().strip(),
            flaresolverr_hybrid=self.fs_hybrid_check.isChecked(),
        )

    def _pick_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Zielordner wählen", self.dest_input.text())
        if folder:
            self.dest_input.setText(folder)

    # ------------------------------------------------------------------
    # Start / Stopp
    # ------------------------------------------------------------------

    def is_running(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def _on_start_clicked(self) -> None:
        if self.is_running():
            self._stop()
        else:
            self._start()

    def _start(self) -> None:
        settings = self.job_settings()
        if not settings.url:
            self.status.show_message("Bitte eine URL eingeben.", "warning")
            return
        if not self.dest_input.text().strip():
            self.status.show_message("Bitte einen Zielordner angeben.", "warning")
            return
        self._save_config()

        self.log.clear()
        self.tree.clear_tree()
        self.progress_panel.reset(settings.parallel)
        self._reporter.drain()          # Reste eines früheren Laufs verwerfen
        self._stopping = False
        self._aborted_by_errors = False

        self._worker = DownloadThread(settings, self._reporter)
        self._worker.finished.connect(self._on_finished)
        self._set_inputs_enabled(False)
        self.start_btn.setEnabled(True)
        self.start_btn.start_busy(STOP_TEXT)
        self.status.setText("Läuft …")
        self._worker.start()

    def _stop(self) -> None:
        if not self.is_running() or self._stopping:
            return
        self._stopping = True
        self.start_btn.setEnabled(False)
        self.start_btn.setBusyText(STOPPING_TEXT)
        self.log.append_line("⏹ Abbruch angefordert – laufende Anfragen werden beendet …", "warning")
        self.status.setText("Wird gestoppt …")
        assert self._worker is not None
        self._worker.stop()

    def _on_finished(self) -> None:
        self._pump()   # letzte Meldungen des Laufs noch anzeigen
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.deleteLater()

        self.start_btn.stop_busy()
        self.start_btn.setBusyText(STOP_TEXT)
        self.start_btn.setEnabled(True)
        self._set_inputs_enabled(True)

        if self._aborted_by_errors:
            text = "Abgebrochen wegen zu vieler Fehler"   # Statuszeile zeigt schon den Grund
        else:
            text = "Abgebrochen" if self._stopping else "Fertig"
            self.status.setText(text)
        self.progress_panel.finish(text)
        self.tree.clear_activity()
        self._stopping = False
        flash_taskbar(int(self.winId()))

        if self._close_when_stopped:
            self.close()

    def _set_inputs_enabled(self, enabled: bool) -> None:
        for page in range(self.tabs.count()):
            self.tabs.widget(page).setEnabled(enabled)

    # ------------------------------------------------------------------
    # Meldungen des Laufs
    # ------------------------------------------------------------------

    def _pump(self) -> None:
        for name, *args in coalesce(self._reporter.drain()):
            getattr(self, f"_on_{name}")(*args)

    def _on_info(self, text: str) -> None:
        self.log.append_line(text, "info")

    def _on_warning(self, text: str) -> None:
        self.log.append_line(text, "warning")

    def _on_error(self, text: str) -> None:
        self.log.append_line(text, "error")

    def _on_abort(self, text: str) -> None:
        self._aborted_by_errors = True
        self.log.append_line(text, "error")
        self.status.show_message(text, "error")

    def _on_category_started(self, path_parts: list[str]) -> None:
        self.tree.show_category(path_parts)

    def _on_album_found(self, album: AlbumInfo) -> None:
        self.tree.add_album(album)

    def _on_album_started(self, album: AlbumInfo, number: int, total: int) -> None:
        self.tree.set_active(str(album.dest_folder))
        self.progress_panel.album_started(album, number, total)
        self.status.setText(f"Album {number}/{total}: {album.breadcrumb}")

    def _on_album_finished(self, album: AlbumInfo, complete: bool) -> None:
        self.tree.set_finished(str(album.dest_folder), complete)

    def _on_progress(self, progress: AlbumProgress) -> None:
        self.progress_panel.set_progress(progress)

    def _on_slot_started(self, slot: int, filename: str) -> None:
        self.progress_panel.slot_started(slot, filename)

    def _on_slot_progress(self, slot: int, received: int, total: int) -> None:
        self.progress_panel.slot_progress(slot, received, total)

    def _on_slot_finished(self, slot: int, filename: str, state: str, text: str) -> None:
        self.progress_panel.slot_finished(slot, filename, state, text)

    # ------------------------------------------------------------------
    # Splash
    # ------------------------------------------------------------------

    def _show_splash(self) -> None:
        try:
            splash_config = build_splash_config(self.config)
        except ValueError as exc:
            self.status.show_message(
                f"[Splash] in config.ini ungültig ({exc}) – Standardwerte werden verwendet.", "warning"
            )
            splash_config = SplashConfig()
        show_splash(self, splash_config, self.build_info)

    # ------------------------------------------------------------------
    # Fenster
    # ------------------------------------------------------------------

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.is_running():
            if not self._close_when_stopped:
                answer = HaloMessageBox.ask(
                    self, "Beenden", "Ein Download läuft noch.",
                    "Abbrechen und das Programm beenden?", kind="question",
                    buttons=(("quit", "Abbrechen und beenden"), ("cancel", "Weiterlaufen lassen")),
                    default="cancel",
                )
                if answer != "quit":
                    event.ignore()
                    return
                self._close_when_stopped = True
                self._stop()
            # Das Fenster schließt, sobald der Thread fertig ist (_on_finished)
            event.ignore()
            return
        self._save_config()
        self._pump_timer.stop()
        event.accept()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        # resizeEvent kommt schon während __init__, bevor die Statuszeile existiert.
        if hasattr(self, "status"):
            self.status.sync_geometry()
