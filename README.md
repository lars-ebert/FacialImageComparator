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

1. **Vorbereitung.** Einen neuen Fall in einem lokalen Ordner anlegen. Material in die entsprechende Bildfläche ziehen oder über «Dateien hinzufügen» übernehmen. Links steht Spurenmaterial, rechts Referenzmaterial. Bei Videos ein Einzelbild suchen und übernehmen. Ein erkanntes Gesicht kontrollieren oder ein Auswahlrechteck von Hand aufziehen. Für einen Befund die Gesichtsregion wählen und ihren Bildausschnitt vorbereiten. Die Ansicht kann vergrössert oder verschoben werden. Eine verbindliche Bearbeitungsfassung wird separat gespeichert.
2. **Befunderhebung.** Unter «Merkmalsbeschreibung» eine Region wählen. Spuren- und Referenzbefund getrennt erfassen und Sichtbarkeit, Beurteilbarkeit sowie Bearbeitungsstand dokumentieren. Bei einer späteren Änderung der Befundgrundlage bleibt der frühere Eintrag an seiner Bildfassung. Die Option zum anfänglichen Ausblenden von Referenzmaterial unterstützt die getrennte Beschreibung.
3. **Bewertung.** Unterschiede in erfassten Merkmalsausprägungen anhand der Bildgrundlage prüfen und die vergleichende Beurteilung von Hand festlegen. Relevante Übereinstimmungen, Unterschiede, Einschränkungen, Schlussfolgerung und Begründung erfassen. Eine unabhängige Überprüfung wird als eigene Untersuchungssitzung geführt.
4. **Berichterstellung.** Eine PDF-Vorschau für den aktuellen Untersuchungsstand erstellen. Den Bericht, die Untersuchungsdaten mit Bildern oder das vollständige ZIP-Paket exportieren. Ein Paket kann über den Paketimport in einen neuen lokalen Fallordner eingelesen werden. Die Integritätsprüfung vergleicht Dateigrössen und Hashwerte.

Der mitgelieferte **Demonstrationskatalog** enthält Beispielbeschreibungen. Für eine institutseigene Fassung die Katalogdatei mit einer eigenen Versionsnummer und stabilen Kennungen bereitstellen. Eine Bewertungsskala kann über das Feld `scale` mit Einträgen aus `id` und `label` hinterlegt werden. Jeder Fall speichert die verwendete Katalogfassung.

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

Den Build auf jedem Zielbetriebssystem separat erstellen. PyInstaller schreibt nach `dist/windows/Gesichtsbildvergleich` beziehungsweise `dist/linux/Gesichtsbildvergleich`. Den vollständigen Ordner weitergeben und die ausführbare Datei aus einem Arbeitsordner mit den lokal eingerichteten Modellen starten. Für Linux lassen sich Qt-Tests ohne sichtbaren Desktop mit `QT_QPA_PLATFORM=offscreen` ausführen. Modellintegrationstests verwenden den in der [Prüfdokumentation](docs/technik.md) beschriebenen separaten Testdatensatz.

Weitere Angaben zu Datenformat, Koordinaten, Prüfung und Einsatzgrenzen stehen in der [technischen Dokumentation](docs/technik.md). Der [Fortschrittsstand](FORTSCHRITT.md) hält die überprüften Schritte fest.
