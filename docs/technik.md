# Technik und Prüfung

## Architektur

Die Qt-Oberfläche verwaltet die Auswahl und Entwürfe. Fachliches Datenmodell, lokale Speicherung, Bildverarbeitung, Medien- und Modelladapter sowie der Datenaustausch sind separat aufgebaut. Native Dekodierung und Inferenz laufen in einem wiederverwendeten, mit `spawn` gestarteten Prozess. Dateiaufgaben laufen in einem begrenzten Threadpool. Nur der Hauptprozess verwaltet die geöffnete SQLite-Schreibinstanz. Aufträge für Ansichten können durch eine aktuellere Auswahl überholt werden. Änderungen an einer fachlich angenommenen Fassung führen zu einer neuen Regionsversion.

Der lokale Fallordner enthält `untersuchung.sqlite3` und unveränderliche Original- und Ableitungsdateien. Die Datenbank führt eine Schemafassung, eine aktuelle Fallfassung und Änderungseinträge für Rückgängig und Wiederholen. Die Sperre gilt pro Fallordner. SQLite verwendet WAL und atomare Transaktionen. Die Sicherung über die SQLite-Backup-API enthält einen konsistenten Stand. Für vollständige Übergaben das Untersuchungspaket verwenden. Die Fallordner nach Möglichkeit ausserhalb eines Git-Arbeitsverzeichnisses und auf einem lokalen Dateisystem ablegen.

Alle Anwendungszeitpunkte werden als ISO 8601 mit UTC-Versatz gespeichert, beispielsweise `2025-12-03T10:55:21.000+00:00`. Die Anzeige verwendet Europe/Zurich mit Sommerzeit. Bekannte Zeitangaben aus Quellen behalten ihre Herkunft und gegebenenfalls ihre Zeitzone. Videozeitpositionen beziehen sich auf die Präsentationszeitachse der Videospur. Dezimalzeichen und Gruppierung folgen ausdrücklich `QLocale("de_CH")`. JSON speichert Zahlen als Zahlen, die deutschen Anzeigebezeichnungen liegen zusätzlich zur stabilen Kennung vor.

Die deutschen Qt-Ressourcen werden zusammen mit der Schweizer Ergänzung `qt_de_CH.qm` über den nativen Qt-Übersetzer geladen. Den bearbeitbaren Katalog `fic/resources/qt_de_CH.ts` nach einer Änderung mit `pyside6-lrelease fic/resources/qt_de_CH.ts -qm fic/resources/qt_de_CH.qm` neu kompilieren.

## Bild- und Befundgrundlage

Das Basisbild verwendet die volle dekodierte Auflösung nach Anwendung der dokumentierten Bildorientierung. Der Ursprung liegt an der oberen linken Pixelkante. Die x-Achse verläuft nach rechts, die y-Achse nach unten. Bei einem Pixel mit Index `(x,y)` liegt die Mitte bei `(x+0.5,y+0.5)`. Rechtecke verwenden `[x0,y0,x1,y1]` mit nach aussen gerundeten Grenzen und exklusiver rechter und unterer Kante. Vergrössern und Verschieben in Qt ändern die Bildkoordinaten nicht. Die Modelladapter dokumentieren ihre Abbildungen aus dem jeweiligen Modellraum. Einzelheiten zu Dekodierung, Farbverarbeitung, Koordinaten und zulässigen Formaten stehen in [Bildverarbeitung und Modelle](bildverarbeitung.md).

PDF-Abbildungen werden für die Anzeige auf höchstens 1’400 × 1’000 Pixel verkleinert und mit 8 Bit je Kanal eingebettet. Zur Prüfung in der gespeicherten Auflösung und Bittiefe dienen die verlustfreien Bilddateien im Untersuchungspaket.

Die Beschreibung bleibt mit Sitzung, Materialrolle, Einzelbild, Regionsversion und Bearbeitungsfassung verbunden. Veränderliche UI-Auswahl und dokumentierter Befund sind getrennte Zustände. Das Änderungsprotokoll enthält Akteur, Zeitpunkt, Revision sowie betroffene Datensätze. Eine gleiche Eintragung in beiden Rollen ist eine Aussage über die gespeicherten Merkmalsausprägungen. Die fachliche Bewertung bleibt bei der untersuchenden Fachperson.

## Datenaustausch

Der versionierte Austausch enthält `untersuchung.json`, `pruefsummen.json`, das Bearbeitungsprotokoll und referenzierte Objekte. Das ZIP enthält zusätzlich den Bericht und wird mit einer externen `.sha256`-Datei für das ganze Archiv exportiert. Eine ausgelassene Originalvideodatei wird mit Materialkennung und Prüfsumme geführt. Enthaltene und übernommene Einzelbilder stehen beim Wiederöffnen weiterhin zur Verfügung. Die JSON-Schemata der [Untersuchungsdaten](../fic/resources/untersuchung.schema.json) und der [Prüfsummenliste](../fic/resources/pruefsummen.schema.json) liegen zusammen mit der [Berichtsvorlage](../fic/resources/report.de_CH.json) im Quellcode.

Der Import prüft das Austauschschema, Pfade, Kollisionen, Herkunftsbezüge, Hashwerte und Grössen. Unzulässige ZIP-Pfade, Verknüpfungen und widersprüchliche Einträge werden vor der Veröffentlichung des Fallordners abgewiesen. Relative Pfade verwenden Schrägstriche. Pro Paket gelten 20’000 Dateien, 8 GiB insgesamt und 4 GiB pro Datei. Die beiden Hauptdateien im JSON-Format sind auf je 64 MiB begrenzt. SHA-256 prüft Byteintegrität. Authentizität und Beweismittelkette benötigen zusätzliche institutionelle Verfahren.

## Modelltests

Für einen echten Modelltest kann das öffentlich bereitgestellte NASA-Foto `astronaut.png` aus den scikit-image-Testdaten lokal bereitgestellt werden. Die geprüfte Datei hatte SHA-256 `88431cd9653ccd539741b555fb0a46b61558b301d4110412b5bc28b5e3ea6cb5`. Die Bilddatei und die etwa 98 MB Modelldateien bleiben ausserhalb der Versionsverwaltung. [scikit-image-Testdaten](https://github.com/scikit-image/scikit-image/blob/v0.24.0/skimage/data/astronaut.png)

Unter PowerShell:

```powershell
$env:FIC_TEST_FACE_IMAGE = '.laufzeit/astronaut.png'
.\.venv\Scripts\python.exe -m pytest -q -s
```

Unter Linux:

```sh
FIC_TEST_FACE_IMAGE=.laufzeit/astronaut.png QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q -s
```

YuNet wurde anhand von Bildern mit einem, zwei und keinem Gesicht geprüft. Die Integration prüft 478 Orientierungspunkte, die Ausdehnung der Maskenausgaben, Klassenwerte und die Rücktransformation ins Basisbild. Die Video-Regression prüft Präsentationszeitstempel bei variabler Bildrate. Hardware und Ausführungsergebnisse stehen in [Fortschritt](../FORTSCHRITT.md).

## Einsatzgrenzen

Der Demonstrationskatalog enthält keine freigegebene institutseigene Arbeitsanweisung und keine Bewertungsskala. Die hier dokumentierten Softwaretests prüfen technische Funktionen. Methodenvalidierung, Arbeitsanweisung, Einsatzfreigabe, Modelldatenrechte und Kontrollen für die unabhängige Überprüfung müssen in der Institution festgelegt werden. Das ENFSI-Handbuch ist eine fachliche Referenz. Die Reiternamen sind projektspezifische Begriffe. Die Anwendung berechnet keine Identitätsentscheidung. Die lokale Fallablage verwendet die Zugriffskontrolle des Betriebssystems. Die unabhängige Überprüfung trennt die Anzeige in der Anwendung und stellt keine separate Betriebssystem- oder Benutzerrechteverwaltung bereit.

[ENFSI-BPM-DI-01](https://enfsi.eu/wp-content/uploads/2017/06/ENFSI-BPM-DI-01.pdf) · [Forensisches Institut Zürich](https://www.for-zh.ch/fachbereiche/visuelle-personenidentifizierung-vip/) · [AGIB-Terminologie](https://bildidentifikation.de/agib-bildidentifikation-2/) · [Schweizer Rechtschreibleitfaden](https://www.bk.admin.ch/de/rechtschreibleitfaden) · [QLocale](https://doc.qt.io/qt-6/qlocale.html)
