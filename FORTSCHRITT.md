# Fortschritt

## Umgesetzt

- Der manuelle Ablauf führt durch die vier deutschen Reiter. SQLite, die Originaldateien, versionierte Bildausschnitte und das Bearbeitungsprotokoll bleiben im lokalen Fallordner.
- YuNet, MediaPipe Face Landmarker und BiSeNet ResNet34 laufen auf der CPU. Manuelle Festlegungen bleiben bei fehlenden Modellen und bei späteren Modellvorschlägen verfügbar.
- PyAV übernimmt Einzelbilder anhand der Präsentationszeitstempel. Befunde speichern die ausgewählte Regionsversion, die Bearbeitungsfassung und zusätzliche Einzelbilder oder unterstützende Bildausschnitte.
- Die unabhängige Überprüfung führt eine eigene Untersuchungssitzung. PDF, JSON mit Bildern und das ZIP-Paket verwenden einen festgehaltenen Fallstand. Der Wiederimport prüft Dateien und Hashwerte.
- Der Demonstrationskatalog, das Austauschschema, die Berichtsvorlage und ein synthetisches Untersuchungspaket liegen im Repository.

## Ausgeführt am 30.11.2026

| Umgebung | Prüfung | Ergebnis |
| --- | --- | --- |
| Windows 11 Pro, Python 3.12.10 | Gesamte Testsuite mit den drei echten Modellen und sichtbarer Qt-Oberfläche | 39 bestanden in 24.69 s |
| Ubuntu 24.04 unter WSL2, Python 3.12.3 | Gesamte Testsuite mit echter Modellinferenz, Qt im Offscreen-Modus und eigenem Netzwerk-Namensraum ohne Netzwerkzugang | 39 bestanden in 21.95 s |
| Windows, 125 Prozent Skalierung | Manueller Qt-Ablauf und Abbildung eines Bildpixels auf einen physischen Bildschirmpixel im 1:1-Modus | Bestanden |
| Windows, CPU-Modelle | Gesichtslokalisierung bei einem, zwei und keinem Gesicht. 478 Orientierungspunkte. Modellmaske und Rücktransformation mit einem öffentlichen Testbild | Bestanden |
| Windows, PDF | Alle sechs Seiten des im manuellen Qt-Ablauf erzeugten Berichts gerendert und visuell geprüft | Tabellen, Bilder und deutsche Schriftzeichen lesbar |
| Windows und Ubuntu unter WSL2 | Separate PyInstaller-Distributionen erstellt und gestartet | Anwendung startete auf beiden Plattformen |

Der Abnahmeablauf umfasste Import mit Unicode-Dateinamen, manuelle Augenregion ohne Modelle, Helligkeitsänderung, unabhängige Befunde und unterstützende Regionsversionen, markierten Unterschied, Schlussfolgerung, PDF-Vorschau, Export und Wiederimport. Weitere Prüfungen deckten die unabhängige Überprüfung, fehlende Originalvideos, Integrität, gefährliche Archive, EXIF- und Videodrehung sowie variable Bildraten ab.

Der Testrechner hat einen Intel Core i9-12900H mit 20 logischen Prozessoren und rund 64 GiB RAM. Gemessene CPU-Zeiten für das Testbild lagen bei ungefähr 0.06 bis 0.10 s für YuNet. MediaPipe und BiSeNet benötigten unter Windows beim ersten Aufruf etwa 2.1 bis 2.7 s und bei Wiederholung etwa 0.5 bis 0.6 s. Unter WSL lagen die beobachteten Zeiten bei etwa 3.6 bis 5.0 s beziehungsweise 0.36 bis 0.38 s. Diese Einzelmessungen beschreiben die Testumgebung.

Die Entwicklung prüfte die Softwarefunktionen. Die institutionelle Methodenvalidierung und die Rechte für den vorgesehenen Einsatz der Modellgewichte sind separat zu klären. Weitere Angaben stehen in der [technischen Dokumentation](docs/technik.md).
