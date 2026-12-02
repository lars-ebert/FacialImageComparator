# Technik und Prüfung

## Architektur

Die Qt-Oberfläche verwaltet die Auswahl und Entwürfe. Fachliches Datenmodell, lokale Speicherung, Bildverarbeitung, Medien- und Modelladapter sowie der Datenaustausch sind separat aufgebaut. Native Dekodierung und Inferenz laufen in einem wiederverwendeten, mit `spawn` gestarteten Prozess. Dateiaufgaben laufen in einem begrenzten Threadpool. Nur der Hauptprozess verwaltet die geöffnete SQLite-Schreibinstanz. Aufträge für Ansichten können durch eine aktuellere Auswahl überholt werden. Änderungen an einer fachlich angenommenen Fassung führen zu einer neuen Regionsversion.

Der lokale Fallordner enthält `untersuchung.sqlite3` und unveränderliche Original- und Ableitungsdateien. Die Datenbank führt eine Schemafassung, eine aktuelle Fallfassung und Änderungseinträge für Rückgängig und Wiederholen. Die Sperre gilt pro Fallordner. SQLite verwendet WAL und atomare Transaktionen. Die Sicherung über die SQLite-Backup-API enthält einen konsistenten Stand. Für vollständige Übergaben das Untersuchungspaket verwenden. Die Fallordner nach Möglichkeit ausserhalb eines Git-Arbeitsverzeichnisses und auf einem lokalen Dateisystem ablegen.

Beim ersten Öffnen migriert SQLite-Version 1 auf Version 2. Die bestehenden Kennungen, Dateien, Ereignisse und Katalogfassungen werden übernommen. Das nur ergänzbare Journal und die aktive Zustandsreferenz werden getrennt gespeichert. Historische Zustände entstehen aus den alten und neuen Werten der Ereignisse. Die graue Kennzeichnung folgt den Vorgängerkanten der aktiven Kette. Verlassene Bilddateien bleiben erhalten und werden bei neuen Paketen als historische Dateiobjekte aufgenommen. Falls einem älteren wiederimportierten Paket historische Dateien fehlen, weist ein neuer Export sie einzeln aus. Die digitalen Sicherungskopien von Ordner- und ZIP-Exporten liegen lokal unter `exporte/`. Das Exportereignis enthält ihren relativen Pfad, SHA-256 und den ausgewerteten Stand.

Alle Anwendungszeitpunkte werden als ISO 8601 mit UTC-Versatz gespeichert, beispielsweise `2025-12-03T10:55:21.000+00:00`. Die Anzeige verwendet Europe/Zurich mit Sommerzeit. Bekannte Zeitangaben aus Quellen behalten ihre Herkunft und gegebenenfalls ihre Zeitzone. Videozeitpositionen beziehen sich auf die Präsentationszeitachse der Videospur. Dezimalzeichen und Gruppierung folgen ausdrücklich `QLocale("de_CH")`. JSON speichert Zahlen als Zahlen, die deutschen Anzeigebezeichnungen liegen zusätzlich zur stabilen Kennung vor.

Die deutschen Qt-Ressourcen werden zusammen mit der Schweizer Ergänzung `qt_de_CH.qm` über den nativen Qt-Übersetzer geladen. Den bearbeitbaren Katalog `fic/resources/qt_de_CH.ts` nach einer Änderung mit `pyside6-lrelease fic/resources/qt_de_CH.ts -qm fic/resources/qt_de_CH.qm` neu kompilieren.

## Bild- und Befundgrundlage

Das Basisbild verwendet die volle dekodierte Auflösung nach Anwendung der dokumentierten Bildorientierung. Der Ursprung liegt an der oberen linken Pixelkante. Die x-Achse verläuft nach rechts, die y-Achse nach unten. Bei einem Pixel mit Index `(x,y)` liegt die Mitte bei `(x+0.5,y+0.5)`. Rechtecke verwenden `[x0,y0,x1,y1]` mit nach aussen gerundeten Grenzen und exklusiver rechter und unterer Kante. Vergrössern und Verschieben in Qt ändern die Bildkoordinaten nicht. Die Modelladapter dokumentieren ihre Abbildungen aus dem jeweiligen Modellraum. Einzelheiten zu Dekodierung, Farbverarbeitung, Koordinaten und zulässigen Formaten stehen in [Bildverarbeitung und Modelle](bildverarbeitung.md).

PDF-Abbildungen werden auf die für das Layout passende Rastergrösse projiziert und mit 8 Bit je Kanal eingebettet. Die verlustfreien Bilddateien im Untersuchungspaket enthalten die dokumentierte Auflösung, Bittiefe und Transformation. Die Berichtsvorlage 2.0 beginnt mit der Fall- und Materialübersicht. Danach stehen die Vorbereitungs- und Ausschnittseiten für Referenz- und Spurenmaterial, die Befundtabelle und das Endergebnis. Ergänzende Seiten zeigen weitere Belege. Das Dateiverzeichnis und die technische Beschreibung schliessen den Bericht ab. Das PDF im ZIP führt die SHA-256-Werte der beiliegenden Dateien an. Die extern berechneten Hashwerte für das aktuelle PDF und die darauf verweisende Untersuchungs-JSON stehen in `pruefsummen.json`.

Die Beschreibung bleibt mit Sitzung, Materialrolle, Einzelbild, Regionsversion und Bearbeitungsfassung verbunden. Veränderliche UI-Auswahl und dokumentierter Befund sind getrennte Zustände. Das Änderungsprotokoll enthält Akteur, Zeitpunkt, Revision sowie betroffene Datensätze. Eine gleiche Eintragung in beiden Rollen ist eine Aussage über die gespeicherten Merkmalsausprägungen. Die fachliche Bewertung bleibt bei der untersuchenden Fachperson.

## Datenaustausch

Der versionierte Austausch enthält `untersuchung.json`, `pruefsummen.json`, das Bearbeitungsprotokoll und referenzierte Objekte. Das ZIP enthält zusätzlich den Bericht und wird mit einer externen `.sha256`-Datei für das ganze Archiv exportiert. Eine ausgelassene Originalvideodatei wird mit Materialkennung und Prüfsumme geführt. Enthaltene und übernommene Einzelbilder stehen beim Wiederöffnen weiterhin zur Verfügung. Die JSON-Schemata der [Untersuchungsdaten](../fic/resources/untersuchung.schema.json) und der [Prüfsummenliste](../fic/resources/pruefsummen.schema.json) liegen zusammen mit der [Berichtsvorlage](../fic/resources/report.de_CH.json) im Quellcode.

Der Import prüft das Austauschschema, Pfade, Kollisionen, Herkunftsbezüge, Hashwerte und Grössen. Unzulässige ZIP-Pfade, Verknüpfungen und widersprüchliche Einträge werden vor der Veröffentlichung des Fallordners abgewiesen. Relative Pfade verwenden Schrägstriche. Pro Paket gelten 20’000 Dateien, 8 GiB insgesamt und 4 GiB pro Datei. Die beiden Hauptdateien im JSON-Format sind auf je 64 MiB begrenzt. SHA-256 prüft Byteintegrität. Authentizität und Beweismittelkette benötigen zusätzliche institutionelle Verfahren.

## Modelltests

Für einen echten Modelltest kann das öffentlich bereitgestellte NASA-Foto `astronaut.png` aus den scikit-image-Testdaten lokal bereitgestellt werden. Die geprüfte Datei hatte SHA-256 `88431cd9653ccd539741b555fb0a46b61558b301d4110412b5bc28b5e3ea6cb5`. Die Bilddatei und die etwa 98 MB Modelldateien bleiben ausserhalb der Versionsverwaltung. [scikit-image-Testdaten](https://github.com/scikit-image/scikit-image/blob/v0.24.0/skimage/data/astronaut.png)

Der vollständige Qt-Abnahmetest verwendet zusätzlich die mittlere JPEG-Fassung von `jsc2025e063520_alt`. Die geprüfte Datei hat SHA-256 `f932131363bf85cc8720afd7940642ca15e6d6971af5b6dad93661473ee7504f`. [NASA-Testbild](https://images-assets.nasa.gov/image/jsc2025e063520_alt/jsc2025e063520_alt~medium.jpg)

Unter PowerShell:

```powershell
$env:FIC_TEST_FACE_IMAGE = '.laufzeit/astronaut.png'
$env:FIC_TEST_REF_IMAGE = '.laufzeit/nasa-portrait.jpg'
.\.venv\Scripts\python.exe -m pytest -q -s
```

Unter Linux:

```sh
FIC_TEST_FACE_IMAGE=.laufzeit/astronaut.png FIC_TEST_REF_IMAGE=.laufzeit/nasa-portrait.jpg QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q -s
```

YuNet wurde anhand von Bildern mit einem, zwei und keinem Gesicht geprüft. Die Integration prüft 478 Orientierungspunkte, die Ausdehnung der Maskenausgaben, Klassenwerte und die Rücktransformation ins Basisbild. Die Video-Regression prüft Präsentationszeitstempel bei variabler Bildrate. Hardware und Ausführungsergebnisse stehen in [Fortschritt](../FORTSCHRITT.md).

## Einsatzgrenzen

Der Demonstrationskatalog enthält keine freigegebene institutseigene Arbeitsanweisung und keine Bewertungsskala. Die hier dokumentierten Softwaretests prüfen technische Funktionen. Methodenvalidierung, Arbeitsanweisung, Einsatzfreigabe, Modelldatenrechte und Kontrollen für die unabhängige Überprüfung müssen in der Institution festgelegt werden. Das ENFSI-Handbuch ist eine fachliche Referenz. Die Reiternamen sind projektspezifische Begriffe. Die Anwendung berechnet keine Identitätsentscheidung. Die lokale Fallablage verwendet die Zugriffskontrolle des Betriebssystems. Die unabhängige Überprüfung trennt die Anzeige in der Anwendung und stellt keine separate Betriebssystem- oder Benutzerrechteverwaltung bereit.

[ENFSI-BPM-DI-01](https://enfsi.eu/wp-content/uploads/2017/06/ENFSI-BPM-DI-01.pdf) · [Forensisches Institut Zürich](https://www.for-zh.ch/fachbereiche/visuelle-personenidentifizierung-vip/) · [AGIB-Terminologie](https://bildidentifikation.de/agib-bildidentifikation-2/) · [Schweizer Rechtschreibleitfaden](https://www.bk.admin.ch/de/rechtschreibleitfaden) · [QLocale](https://doc.qt.io/qt-6/qlocale.html)
