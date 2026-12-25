# DownloadFromGallery

Windows-Desktopprogramm (PyQt6), das Bilder aus Coppermine-Galerien in voller
Auflösung herunterlädt: ein einzelnes Album (`thumbnails.php?album=X`) oder die
ganze Gallery (`index.php`) mit allen Kategorien und Unterkategorien als
Ordnerstruktur. Bot-Schutz (Cloudflare, RynGuard) wird über
[FlareSolverr](https://github.com/FlareSolverr/FlareSolverr) überwunden.

## Projektstruktur

```
DownloadFromGallery.py   Einstiegspunkt: Konfiguration laden, Qt starten, Fenster zeigen
AUTOBUILD.py             Baut die EXE mit PyInstaller (schreibt build_version.py)

core/                    Programmlogik, ohne Qt
  config.py              config.ini lesen/schreiben (AppConfig)
  paths.py               Pfade zu config.ini und Ressourcen (Quellcode vs. EXE)
  build_info.py          Name, Version, Commit (aus build_version.py)
  models.py              AlbumInfo, JobSettings, AlbumProgress, Reporter (Meldungen eines Laufs)
  runner.py              Die zwei Läufe: Struktur laden, ausgewählte Alben herunterladen
  crawler.py             Kategorien/Alben ab index.php, Display-Seiten eines Albums
  resolver.py            Display-Seite → URL des Vollbilds
  downloader.py          Album herunterladen: Auflösen und Laden gleichzeitig, Slots, Wiederholungen
  net.py                 Browser-Header, Rate-Limiter, fetch_text()
  protection.py          Cloudflare/RynGuard erkennen, FlareSolverr, HybridClient
  login.py               Anmeldung an der Gallery, nur wenn eine Seite sie verlangt
  parsing.py             Reine HTML-Auswertung (Seitenzahl, Links, Vollbild?)
  files.py               Ordner-/Dateinamen, Windows-Pfadlimit, Bildprüfung, .complete

ui/                      Qt-Oberfläche
  ui.py                  Hauptfenster (MainWindow), Farbschema
  controls.py            Bedienelemente aus qt-controls-pyrs, für dieses Programm eingestellt
  progress.py            Gesamtfortschritt und ein Balken je Download-Slot
  tree.py                Gallery-Struktur: Zustand der Alben, Vorauswahl (auf HaloTreeWidget)
  logview.py             Farbiges Log
  splash.py              Splash hinter dem ℹ-Knopf (Paket qt_splash)
  workers.py             JobThread und der Weg der Meldungen ins Fenster

assets/                  Icon
tests/                   pytest-Tests (mit kleinem Coppermine-Testserver)
```

`core/` importiert nichts aus `ui/` und kein Qt. Neue Logik gehört dorthin und
lässt sich ohne Fenster testen.

## Einrichten

```
git clone https://github.com/lCRAMl/DownloadFromGallery.git
cd DownloadFromGallery
pip install -r requirements-dev.txt
```

Die eigenen Pakete liegen als eigene Projekte neben diesem und werden für die
Entwicklung editierbar installiert (Änderungen wirken sofort):

```
pip install -e ..\QtControlsPyRS                  # qt_controls_pyrs: Bedienelemente
pip install -e ..\SplashScreenPython              # qt_splash: Splash-Screen
pip install -e ..\SplashScreenStudio --no-deps    # nur für AUTOBUILD: Splash-Text ins Video rechnen
```

Das Splash-Video `assets\splashvid\splash_ChristinaRicci.webp` und das
Splash-Projekt daneben (`splash_ChristinaRicci.splash.json`) liegen im
Programm, sind aber zu groß für git: In einem frischen Checkout dorthin
kopieren. Welches Video, steht in `ui/splash.py` (übernommen aus dem
APIImageGenerator; beide Programme benutzen dasselbe Video und Projekt).

Das Projekt beschreibt die Fläche im Video (das Schild des Pokals) und wie der
Text darauf aussieht (Schrift, Gravur, Licht). Hergestellt und bearbeitet wird
es mit [SplashScreenStudio](https://github.com/lCRAMl/SplashScreenStudio):

```
splash-studio assets\splashvid\splash_ChristinaRicci.webp
```

Beim Start aus dem Quellcode zeichnet der Splash den Text zur Laufzeit; er
folgt der Fläche. In der EXE ist er beim Build ins Video gerechnet (siehe Build).

## Starten

```
python DownloadFromGallery.py
```

## Bedienung

1. **📂 Struktur laden** – liest Kategorien und Alben der Gallery (bei
   `index.php`) und zeigt sie rechts im Baum. Heruntergeladen wird dabei nichts.
   Bei einer `thumbnails.php`-URL erscheint das eine Album, ohne Netzzugriff.
2. **Auswählen** – jedes Album und jede Kategorie hat ein Häkchen; eine
   Kategorie hakt alle Alben darunter an oder ab. Vorausgewählt sind neue und
   unvollständige Alben, fertige (`.complete`) nicht. Darunter: *Alle*,
   *Keine*, *Neue + unvollständige* und die Anzahl der gewählten Alben.
3. **⬇ Download** – lädt die angehakten Alben. Der Knopf ist erst frei, wenn
   die Struktur zur aktuellen URL und zum aktuellen Zielordner geladen und
   mindestens ein Album angehakt ist; nach einer Änderung von URL oder
   Zielordner muss neu geladen werden. Fertig geladene Alben werden danach
   abgewählt, ein zweiter Download holt also nur noch den Rest.

**Rechtsklick** auf eine Kategorie oder ein Album, dessen Ordner es schon
gibt (also sobald dort etwas heruntergeladen ist): **📂 Im Explorer öffnen**.

Der Baum ist der `HaloTreeWidget` aus qt-controls-pyrs; `ui/tree.py` setzt
nur die Gallery-Teile darauf (Zustand, Symbole, Vorauswahl).

Solange ein Lauf läuft, wird sein Knopf zu **⏹ Stopp**, der andere ist
gesperrt, und die Häkchen lassen sich nicht ändern. Auch ein abgebrochenes
Laden lässt sich herunterladen – mit dem, was bis dahin gefunden wurde.

Ein fertiges Album, das man wieder anhakt, wird erneut geprüft: Seine
Display-Seiten werden aufgelöst, vorhandene Dateien übersprungen.

## Ablauf eines Albums

1. Alle Thumbnail-Seiten laden und die Display-Seiten (`displayimage.php?pid=…`) sammeln.
2. **Gleichzeitig** Display-Seiten auflösen (Feld „Parallele URL-Auflösung") und
   Bilder herunterladen (Feld „Parallele Downloads" = Anzahl der Slots, Standard 6;
   bis zu 10 sind ohne Bildlauf zu sehen). Ein Bild wird geladen, sobald seine
   Seite aufgelöst ist.
3. Jedes Bild landet erst als `.part`-Datei und wird nach der Bildprüfung
   umbenannt. Nach einem Abbruch liegt also nie eine halbe Bilddatei herum.
4. Sind alle gefundenen Bilder da, bekommt der Ordner eine `.complete`-Datei und
   ist beim nächsten Laden nicht mehr vorausgewählt.

Wiederholungen: Vorübergehende Fehler (Verbindung, Timeout, HTTP 5xx/429,
Datenbank-Überlastung) bis zu 20-mal mit 15 s, 30 s … bis 300 s Pause.
Dauerhafte Fehler (HTTP 404, Seite ohne erkennbares Bild, HTML statt Bild,
Bot-Schutz) nur 3-mal mit kurzer Pause. Werden 5 Bilder hintereinander wegen
eines Server-Problems aufgegeben, bricht der Lauf ab.

Stopp bricht laufende Anfragen und Wartezeiten sofort ab.

Im Fenster rollt das Log immer mit; wer hochscrollt, um nachzulesen, hält es
an – es läuft weiter, sobald man wieder unten ist oder 15 s nicht gescrollt hat.
Die Gallery-Struktur zeigt immer, wo gerade gearbeitet wird: beim Crawlen die
Kategorie und das zuletzt gefundene Album, beim Herunterladen das aktive Album.

## Anmeldung an der Gallery

Im Reiter **Proxy / Login** stehen *Benutzername* und *Passwort*. Beide sind
beim Start leer und werden nicht gespeichert, auch nicht in der `config.ini`.

Angemeldet wird **nur, wenn eine Seite es verlangt**: Coppermine leitet auf
`login.php` um (Gallery nur für Mitglieder), oder eine Seite zeigt das
Anmeldeformular zusammen mit „keine Berechtigung“ bzw. HTTP 401/403. Dann
liest das Programm das Formular (samt versteckter Felder), schickt die
Zugangsdaten über denselben Weg wie die Seiten – im Vollmodus durch
FlareSolverrs Browser – und lädt die Seite neu.

- Felder leer: einmal ein Hinweis im Log, sonst alles wie ohne Anmeldung.
- Zugangsdaten falsch: Der Lauf bricht mit einer Meldung ab.
- Geht es ohne Anmeldung, meldet sich das Programm nicht an. Alben, die
  eine Gallery Gästen gar nicht erst anzeigt (statt den Zugriff zu
  verweigern), bemerkt es deshalb nicht.

## Bot-Schutz und FlareSolverr

Im Reiter **Proxy** die FlareSolverr-API eintragen (meist `http://localhost:8191/v1`).

- **Vollmodus** (Standard): Alle HTML-Seiten laufen über FlareSolverr, Bilder direkt
  mit dessen Cookies und User-Agent.
- **Hybrid-Modus**: Seiten erst direkt; nur wenn ein Bot-Schutz antwortet, über FlareSolverr.

**RynGuard** (z. B. christina-ricci.com) leitet jede PHP-Seite auf
`/browser-check/` um, wo ein Frame von `*.rynguard.net` den Browser prüft.
FlareSolverr erkennt das nicht von selbst („Challenge not detected!") und gibt
sonst sofort die Prüfseite zurück. Das Programm erkennt die Prüfseite und fragt
noch einmal mit `waitInSeconds` an (erst 8 s, dann 15 s): FlareSolverrs Browser
wartet, bis die Prüfung durch ist, und liefert die echte Seite samt Pass-Cookie.
Alle weiteren Seiten derselben FlareSolverr-Sitzung kommen ohne Wartezeit
(getestet mit FlareSolverr 3.5.2: erste Seite ~14 s, danach ~1–2 s je Seite). Die
Bilder selbst prüft RynGuard nicht. `waitInSeconds` braucht eine neuere
FlareSolverr-3.x-Version; eine ältere ignoriert den Parameter, dann meldet das
Log „RynGuard-Prüfung auch nach Wartezeit nicht bestanden".

**Cloudflare auf Deutsch** (z. B. margotsource.net): FlareSolverr erkennt
Cloudflares Prüfseite nur am englischen Titel „Just a moment...“. Auf einem
deutschen Windows bekommt sein Browser „Nur einen Moment…“, meldet
„Challenge not detected!“ und gibt die ungelöste Prüfseite zurück. Das
Programm erkennt sie trotzdem (an Turnstile- und Challenge-Merkmalen) und
fragt wie bei RynGuard mit Wartezeit erneut an; nach ~8 s ist die echte Seite
samt `cf_clearance` da. Hier schützt Cloudflare auch die Bilder: Sie laufen
direkt, aber mit diesem Cookie und FlareSolverrs User-Agent – Seiten und
Bilder teilen sich dafür einen httpx-Client.

## Konfiguration (`config.ini`)

Beim Start aus dem Quellcode liegt sie im Projektordner, bei der EXE neben der
EXE. Das Fenster schreibt seine Eingaben beim Start eines Laufs und beim
Schließen hinein. `AUTOBUILD.py` kopiert die `config.ini` aus dem
Projektordner nach `output/`. Sie ist nicht im Repository.

| Abschnitt    | Schlüssel                                                       | Bedeutung                                            |
|--------------|-----------------------------------------------------------------|------------------------------------------------------|
| `[Download]` | `url`, `dest_folder`, `prefix`                                  | Zuletzt benutzte URL, Zielordner, Datei-Prefix (Album-Modus) |
|              | `parallel`, `resolve_parallel`                                  | Parallele Downloads (1–20, Standard 6), parallele URL-Auflösung (1–10) |
|              | `download_delay_s`, `rate_limit_s`                              | Pause je Slot nach einem Bild; Rate-Limiter (0 = aus) |
|              | `verify_ssl`                                                    | SSL-Zertifikate prüfen                               |
| `[Proxy]`    | `proxy_url`, `flaresolverr_url`, `flaresolverr_hybrid`          | HTTP-/SOCKS-Proxy, FlareSolverr-API, Hybrid-Modus    |
| `[Splash]`   | `font_family`, `font_size_pt`, `text_color`, `outline_color`    | Schrift im Splash beim Start aus dem Quellcode (Standard Aptos, 18 pt); leer = Systemschrift |

Der Rate-Limiter gilt für alle Anfragen zusammen: Mit 1 s kommt höchstens eine
Anfrage pro Sekunde, egal wie viele Slots laufen. Er wird bei Fehlern langsamer
und bei Erfolg wieder schneller.

## Tests

```
python -m pytest
```

Die GUI-Tests laufen ohne sichtbares Fenster (Qt-Plattform `offscreen`). Die
Download-Tests starten einen kleinen Coppermine-Server auf `127.0.0.1`.

## Build

```
python AUTOBUILD.py
```

Erzeugt `output/GalleryDownloader_<git-version>.exe`, kopiert die `config.ini`
aus dem Projektordner daneben und legt eine Startmenü-Verknüpfung an. Die
Version kommt aus `git describe --tags`. Das Splash-Video kommt mit dem
Ordner `assets` in die EXE.

**Splash-Text im Video:** Vor PyInstaller rechnet `AUTOBUILD.py` den Text des
Splash (Name, Version, Build-Zeit, Commit, genau wie ihn die EXE zeigt) mit
dem Splash-Projekt auf das Schild im Video (SplashScreenStudio, ca. 15–20 s)
und packt das Ergebnis als Overlay neben das Video in die EXE. Das Video
selbst bleibt unverändert.

Geht das nicht (Projekt fehlt, keine Text-/Look-Einstellungen darin, Text
passt nicht, SplashScreenStudio nicht installiert), **bricht der Build ab**,
bevor etwas geschrieben wird. Ausprobieren ohne Build: im Splash Studio,
Tab „Splash“, „Testlauf wie AUTOBUILD“ (F6). Bewusst ohne gerechneten Text
bauen:

```
python AUTOBUILD.py --allow-no-overlay
```

Dann zeichnet der Splash in der EXE den Text zur Laufzeit, wie beim Start aus
dem Quellcode.

`AUTOBUILD.py` und `ui/splash.py` sind aus dem APIImageGenerator übernommen.
Ändert sich dort etwas, wird es hier von Hand nachgezogen; anders sind nur
Einstiegsdatei, Icon, keine `.ui`-Datei, keine C2PA-DLL und keine
nachgeladenen Module.
