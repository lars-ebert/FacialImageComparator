# Forensischer Gesichtsbildvergleich

Lokale Desktopanwendung für den morphologischen Vergleich von Spurenmaterial und Referenzmaterial. Die untersuchende Fachperson erfasst Befunde unabhängig pro Materialrolle, beurteilt Unterschiede und verfasst die Schlussfolgerung. Die automatische Verarbeitung unterstützt die Bildvorbereitung mit Gesichtslokalisierung, anatomischen Orientierungspunkten und Segmentierungsmasken.

## Installation und Start

Python 3.12 und ein 64-Bit-System (x86-64) verwenden. Aus dem Verzeichnis des Repositorys starten.

### Windows mit PowerShell

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m fic
```

### Linux

Unter Ubuntu 24.04 gegebenenfalls die Systempakete `python3.12-venv`, `libatomic1`, `libgl1`, `libegl1`, `libglib2.0-0t64`, `libxkbcommon0`, `libxcb-cursor0`, `libxcb-icccm4`, `libxcb-keysyms1` und `libxcb-xkb1` installieren. Qt benötigt eine grafische Sitzung für interaktive Nutzung.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m fic
```

In den folgenden Befehlen steht `python` für den Interpreter dieser virtuellen Umgebung. Für eine Offline-Installation zuerst auf einer vernetzten Maschine mit demselben Betriebssystem, derselben Architektur und Python-Version `python -m pip download -r requirements.txt -d wheels` ausführen. Den Ordner übertragen und `python -m pip install --no-index --find-links wheels -r requirements.txt` verwenden.

### Modelldateien separat einrichten

Die Einrichtung verwendet die im [Modellmanifest](fic/resources/models.json) festgelegten Veröffentlichungen und prüft jeden SHA-256. Die Bereitstellung erfolgt getrennt von der Fallbearbeitung. Prüfen Sie die dokumentierten Rechte für die bei Ihnen vorgesehene Nutzung der Gewichte und Datensätze.

```sh
python scripts/setup_models.py herunterladen
python scripts/setup_models.py pruefen
```

Für eine bereits lokal erhaltene Kopie `python scripts/setup_models.py importieren --quelle PFAD` verwenden. Der Vorgabeordner ist `.modelle` im Arbeitsverzeichnis. Die Anwendung arbeitet nach der Installation lokal. Fehlende Modelle werden gemeldet, die manuelle Vorbereitung bleibt verfügbar.

Mit `python -m fic --fall PFAD` lässt sich ein vorhandener Fall direkt öffnen. `--modelle PFAD` wählt beim Start einen anderen Modellordner.

## Bedienung

1. **Vorbereitung.** Über «Fall → Neuer Fall» einen lokalen Fallordner und die Falleigenschaften wählen. Dateien per Drag-and-drop oder «Dateien hinzufügen» übernehmen. Links steht Spurenmaterial, rechts Referenzmaterial. Ein Videoeinzelbild auf der Zeitleiste wählen und übernehmen. Im linken Baum Medien, Frames, Gesichter und Regionen auswählen. Mit «Bearbeiten» Rechtecke aufziehen, verschieben und an den Griffen skalieren. Die andere Bildfläche zeigt dabei den Ausschnitt der bearbeiteten Quelle. «Ausrichtungslinien» blendet bei vorhandenen Augenpunkten horizontale Hilfslinien ein. Im Bildkontextmenü liegen Massstab, Originalansicht, Masken, manuelle Ausrichtung und Modellaktionen. In beiden Bild-Tabs koppelt «Synchronisieren» Pan und Zoom.
2. **Befunderhebung.** Eine Region wählen und die Angaben je Merkmal getrennt über die Auswahlschaltflächen und Textfelder erfassen. Der Fortschritt zählt Befunde mit Eingaben. Die fachliche Bestätigung erfolgt über das separate Kontrollkästchen. Das Bildkontextmenü wechselt den primären Beleg, fügt unterstützende Bilder hinzu oder übernimmt bewusst frühere Angaben zur erneuten Prüfung. Besondere Merkmale können einzeln mit Position und Beschreibung erfasst werden.
3. **Bewertung.** Unterschiede in erfassten Merkmalsausprägungen anhand der Bildgrundlage prüfen und die vergleichende Beurteilung von Hand festlegen. Relevante Übereinstimmungen, Unterschiede, Einschränkungen, Schlussfolgerung und Begründung erfassen. Eine unabhängige Überprüfung wird als eigene Untersuchungssitzung geführt.
4. **Berichtserstellung.** Eine PDF-Vorschau für den aktuellen Untersuchungsstand erstellen. Der Bericht beginnt mit Fall- und Dateiinformationen. Es folgen die Bildvorbereitung für Referenz- und Spurenbild, die verwendeten Ausschnitte in zwei Reihen je Rolle, die Befundtabelle und das Endergebnis. Am Ende stehen das Dateiverzeichnis mit SHA-256 und die technische Beschreibung zum Rendern, zum Einsatz der Modelle und zu manuellen Korrekturen. Umfangreiche Befunde und zusätzliche Belege erhalten Folgeblätter. Das ZIP enthält den Bericht, die Untersuchungsdaten und die dokumentierten Dateien. Beim Paketimport werden Dateigrössen und Hashwerte geprüft.

Unter «Bearbeiten → History…» einen protokollierten Zustand schreibgeschützt öffnen. «OK» und «Zurückspringen» setzen den aktiven Arbeitsstand auf die ausgewählte Fassung. Verlassene Zweige bleiben grau sichtbar und können erneut geöffnet werden. Strg+Z macht den letzten rücknehmbaren Schritt rückgängig.

Der mitgelieferte **Arbeitskatalog** ist eine eigene deutsche Fassung mit Quellenverweisen. Für eine institutseigene Fassung die Katalogdatei mit einer eigenen Versionsnummer und stabilen Kennungen bereitstellen. Eine Bewertungsskala kann über das Feld `scale` mit Einträgen aus `id` und `label` hinterlegt werden. Der Fall speichert die jeweils verwendete Katalogfassung.

### Synthetischer Demonstrationsfall

Das [fertige Untersuchungspaket](beispiel/untersuchung.zip) kann direkt importiert werden. Die [zugehörige SHA-256-Datei](beispiel/untersuchung.zip.sha256) überprüft die Byteintegrität des Archivs. Einen neuen Fall mit denselben Beispielinhalten erzeugt dieser Befehl.

```sh
python -m fic.demo .laufzeit/beispielfall --paket .laufzeit/beispiel.zip
```

Den Ordner als Fall öffnen oder die ZIP-Datei in einen leeren Zielordner importieren. Der Fall enthält zwei eigens gezeichnete Bilder, Befunde zur linken Augenregion, einen dokumentierten Unterschied sowie eine Beispielschlussfolgerung.

## Tests und Distribution

```sh
python -m pip install -r requirements-dev.txt
python -m pip check
python -m pytest -q
python scripts/build.py
```

Den Build auf jedem Zielbetriebssystem separat erstellen. PyInstaller schreibt nach `dist/windows/0.3.0/Gesichtsbildvergleich` beziehungsweise `dist/linux/0.3.0/Gesichtsbildvergleich`. Den vollständigen Ordner weitergeben und die ausführbare Datei aus einem Arbeitsordner mit den lokal eingerichteten Modellen starten. Für Linux lassen sich Qt-Tests ohne sichtbaren Desktop mit `QT_QPA_PLATFORM=offscreen` ausführen. Modellintegrationstests verwenden den in der [Prüfdokumentation](docs/technik.md) beschriebenen Testdatensatz.

Weitere Angaben zu Datenformat, Koordinaten, Prüfung und Einsatzgrenzen stehen in der [technischen Dokumentation](docs/technik.md). Der [Fortschrittsstand](FORTSCHRITT.md) hält die überprüften Schritte fest.
