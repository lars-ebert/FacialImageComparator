# Fortschritt

## Version 0.3.0 · 02.12.2026

- Die Bildansichten projizieren das Basisraster direkt auf die physischen Bildschirmpixel. Vergleiche mit unabhängig berechneten Polygonschnittflächen prüften schräge Drehung, Spiegelung und die Zellübergänge bei Vergrösserung. Die Darstellung wurde mit 125 Prozent Windows-Skalierung geprüft.
- Neue Ausschnitte werden verlustfrei per Nächster Nachbar auf einem höher aufgelösten PNG-Raster gespeichert. Der Test prüfte die 16-Bit-Werte, die Koordinatenabbildung und den vierfachen Rasterfaktor. Die Sättigung wird als zusätzlicher Bearbeitungsparameter gespeichert.
- Berichtsvorlage 2.0 beginnt mit den sieben vorgesehenen Seiten vor Dateiverzeichnis und Softwarebeschreibung, vorbehaltlich nötiger Folgeblätter. Alle zwölf gerenderten Seiten eines ZIP-Berichts mit echter Modellverarbeitung wurden visuell kontrolliert. Eine zusätzliche synthetische Probe füllte alle neun Ausschnittplätze. Der automatisierte Pakettest prüft die Dateihashes im PDF gegen das Prüfsummenmanifest.
- Je 53 Tests bestanden auf Windows und Ubuntu unter WSL2. Ubuntu lief ohne Netzwerkzugang. Im visuell geprüften Beispiel stimmten 57 im PDF aufgeführte Dateinamen und Hashwerte mit dem Paketmanifest überein. Ein separater Prüflauf bestätigte den Start des Windows-Builds mit diesem Testfall.

## Version 0.2.3 · 02.12.2026

- Schräge Drehungen verwenden vierfache Abtastung in beiden Achsen mit flächengewichteter Ausgabe. Die Prüfung verglich das kachelweise Ergebnis mit einer vollständig vervierfachten Rotationsfläche und kontrollierte transparente 16-Bit-Kanten, kategoriale Masken und die 1:1-Ansicht.
- Die Befunderhebung bietet direkte Auswahlschaltflächen. Der Fortschritt zählt die Befunde mit Eingaben. Die fachliche Bestätigung bleibt eine eigene Handlung. In der Vorbereitung lässt sich die Anzeige der aus Augenpunkten abgeleiteten Hilfslinien pro Fall einschalten.
- Je 49 Tests bestanden auf Windows und unter Ubuntu in WSL2 ohne Netzwerkzugang. Der zusätzliche native Windows-Durchlauf mit zwei öffentlichen Fotos prüfte die Position und Wiedergabe der Hilfslinien, die Befundansicht und den Export. Die Skalierungsprüfung unter Windows bestand auch bei 125 Prozent.

## Version 0.2.2 · 01.12.2026

- Die Ohrmuschel erhält eine eigene Maske. Abgetrennte Ohrpixel werden aus dem Vorschlag entfernt, und der Rand ihres Bildausschnitts beträgt fünf Prozent der kürzeren Seite, auf ganze Pixel aufgerundet.
- Beim NASA-Testbild aus scikit-image verkleinerte sich der Ausschnitt des fehlerhaft verteilten Ohrvorschlags von 146 × 58 auf 14 × 17 Pixel. In einem zweiten NASA-Porträt mit zwei sichtbaren Ohren wurden die Ausschnitte von 85 × 151 auf 47 × 113 Pixel und von 75 × 135 auf 39 × 99 Pixel verkleinert. Die Masken dieses zweiten Bildes behielten sämtliche vorhergesagten Ohrpixel. Die Qt-Prüfung zeigte nur die Maske der ausgewählten Ohrmuschel. [NASA-Porträt, SHA-256 `1ef2f93b6cc08b32241dd7d1e2847c45f2d99a82697dce940d05b5385e47038b`](https://images-assets.nasa.gov/image/jsc2005e20603/jsc2005e20603~medium.jpg)
- Die gesamte Testsuite bestand mit je 48 Tests auf Windows und unter Ubuntu in WSL2 ohne Netzwerkzugang.

## Version 0.2.1 · 01.12.2026

- Die gekoppelten Bildansichten verwenden einen gemeinsamen Mittelpunkt und Massstab. Das Einpassen berücksichtigt beide Bildfenster. Ohne geeignete Orientierungspunkte werden die längsten Bildkanten gleich lang dargestellt. Der zuletzt gewählte gemeinsame Ausschnitt bleibt beim Wiederöffnen erhalten.
- Der neue Qt-Test reproduzierte in Version 0.2.0 unterschiedliche Darstellungsgrössen. Er prüft beide Reiter mit ungleichen Bild- und Fenstergrössen, Mausgesten in beide Richtungen, den Bezug unter dem Mauszeiger, Einpassen, 1:1, den unabhängigen Modus und das Wiederöffnen. Die gesamte Testsuite bestand mit je 47 Tests auf Windows und unter Ubuntu in WSL2 ohne Netzwerkzugang. Der gezielte Test bestand auch mit 125 Prozent Skalierung unter Windows.

## Version 0.2.0 · 01.12.2026

- Die Vorbereitung verbindet den Regionsbaum, die Bildansichten, den gemeinsamen Bearbeitungsmodus und die gegenüberliegende Detailansicht. Orientierte Rechtecke behalten ihre Eckpunkte im Basisbild. Die Navigation kann in beiden Bild-Tabs auf einen gemeinsamen Gesichtsmassstab gekoppelt werden.
- Falleigenschaften, Merkmalsbefunde, primäre Belege und besondere Merkmale bleiben ihrer Bildfassung zugeordnet. Gebundene Befunde, Bewertungen und Schlussfolgerungen werden bei relevanten Änderungen zur erneuten Prüfung markiert.
- SQLite-Version 2 übernimmt Fälle aus Version 1. Historische Zustände sind schreibgeschützt einsehbar. Rücksprünge ändern die aktive Kette atomar. Exportpakete enthalten die vorhandenen historischen Mediendateien.
- Windows 11 mit Python 3.12.10 bestand alle 46 Tests in 24.14 s. Ubuntu 24.04 unter WSL2 mit Python 3.12.3 bestand alle 46 Tests in 25.62 s, mit Qt im Offscreen-Modus und isoliertem Netzwerk-Namensraum.
- Der Qt-Abnahmetest importierte zwei öffentliche NASA-Fotos, führte YuNet, MediaPipe und BiSeNet lokal aus, korrigierte ein Rechteck manuell und erfasste vier Befunde. Er erzeugte einen Bericht und ein prüfbares Paket, öffnete den Fall erneut, sprang nach Anzeige der Warnung zurück und erzeugte nach einer neuen Änderung eine zweite Berichtsfassung.
- Die Prüfungen schlossen variable Videozeitstempel, fehlende und fehlerhafte Modellgewichte, Originalhashes, eine orientierte ROI, die Nächster-Nachbar-Darstellung bei 125 Prozent Skalierung sowie verworfene Hintergrundresultate ein.
- Die 17 gerenderten Seiten der zweiten Berichtsfassung wurden visuell kontrolliert. Die Vergleichsbilder sind nach Gesichtsregion angeordnet, die Tabellenköpfe wiederholen sich und der Bericht nennt die Modellrevisionen mit den SHA-256-Werten der verwendeten Gewichte.
- Eine Sicherung eines SQLite-Falls der Version 1 behielt bei der Migration alle fünf Ereignisse, alle Kennungen und die SHA-256-Werte ihrer acht Dateien.
- Die separaten PyInstaller-Pakete wurden auf Windows und Ubuntu unter WSL2 gebaut und gestartet. Windows zeigte den geöffneten Demonstrationsfall. Der Ubuntu-Start lief im Offscreen-Modus ohne Netzwerkzugang.

Die Abschnitte unten dokumentieren den früheren Abnahmestand der Version 0.1.0.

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
