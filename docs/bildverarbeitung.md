# Bildverarbeitung und Modelleinrichtung

## Basiskoordinaten und Bearbeitungsfassungen

Das vollaufgelöste Basisbild entsteht aus der übernommenen Originaldatei oder dem übernommenen Videoeinzelbild. Der Ursprung liegt an der linken oberen Pixelecke. x wächst nach rechts und y nach unten. Ein Pixel mit Index (x, y) hat seinen Mittelpunkt bei (x + 0.5, y + 0.5). Die Grenzen eines Auswahlrechtecks sind die Kanten x₀, y₀, x₁, y₁. Der Bildausschnitt umfasst die Pixel ab der abgerundeten unteren bis unterhalb der aufgerundeten oberen Grenze. Beide Grenzen werden auf das Bild begrenzt.

Die affine Abbildung ist in der Reihenfolge [a, b, c, d, e, f] gespeichert. Sie bildet (x, y) auf (ax + by + c, dx + ey + f) ab. Die Dekodierung dokumentiert EXIF-Orientierung oder Videodrehung und die Abbildung ins Basisbild. Bei Videos wird eine vorhandene Displaymatrix ebenfalls dokumentiert. Eine darin enthaltene Reflexion wird in der Vorschau erst nach einer ausdrücklichen Spiegelung durch die Fachperson berücksichtigt. Die Anwendung schliesst aus dem Bildinhalt nicht auf eine mögliche Spiegelung der Quelle.

Die Bearbeitung beginnt mit der optionalen Graustufenumwandlung für BGR. Danach folgen Helligkeit (−100 bis +100 als Verschiebung über die Tonwertspanne), Kontrast (−100 bis +100 als Multiplikator zwischen 0 und 2 um die Mitte), Begrenzung und Gamma (0.2 bis 5, Exponent 1/Gamma). Anschliessend folgt die geometrische Abbildung mit ausdrücklich gesetzter Spiegelung oder Drehung (−180° bis +180°, positiv im Uhrzeigersinn). Die Darstellung und die gespeicherten Ansichten verwenden Nächster-Nachbar-Interpolation. Modellinterne Resize-Schritte folgen den jeweiligen Modellverträgen. Ein in der gedrehten Ansicht aufgezogenes Rechteck speichert vier Eckpunkte im Basisbild. Der Ausschnitt wird aus dieser Geometrie direkt aus dem Basisbild erzeugt.

Die Originaldatei bleibt unverändert. JPEG, PNG, TIFF und BMP werden bis 32 Megapixel verarbeitet. Dekodierte Ansichts- und Ausschnittdateien bleiben als PNG mit 8 oder 16 Bit pro Kanal erhalten. Dateiformate mit nicht unterstützter Bit- oder Farbverarbeitung werden gemeldet. Eingebettete ICC-Profile werden bei unterstützten 8-Bit-Eingaben mit Pillow nach sRGB umgerechnet. Mehrkanalbilder mit 16 Bit und ICC-Profil sowie mehrseitige TIFF-Dateien werden gemeldet. Eine Modellrechnung quantisiert ihre Kopie auf 8 Bit. Technische Tonwert- und Schärfeangaben beziehen sich auf das dekodierte Raster und dienen der Beschreibung des Bilds.

Die einmalig übernommene automatische Drehung richtet die Augenlinie im Basisbild horizontal aus. Die Bezugsstrecke beider Seiten ist bevorzugt Augenmitte–Kinn. Fehlt sie auf einer Seite, wird beidseits der Augenabstand verwendet. Fehlen geeignete Orientierungspunkte, verwenden die gekoppelten Ansichten die längste Bildkante als gemeinsame Bezugsgrösse. Unterschiedliche Seitenverhältnisse bleiben erhalten. Im gekoppelten Modus verschieben und zoomen beide Ansichten gemeinsam. «An Fenster anpassen» passt beide Bilder an die verfügbaren Bildflächen an. «Originalpixel 1:1» verwendet die aufrufende Ansicht als Bezug für den gemeinsamen Massstab. Die homogene Skalierung und die proportionale Navigation dienen der Darstellung.

## Zeitposition und Videoeinzelbild

PyAV/FFmpeg arbeitet mit lokalen Videodateien. Unterstützt werden Videospuren in MP4/MOV, Matroska/WebM, AVI, MPEG, FLV, ASF, Ogg und MXF, soweit der eingebundene Decoder sie lesen kann. Ein Sprung beginnt am passenden vorangehenden Schlüsselbild. Die Auswahl verwendet den Präsentationszeitstempel und die Zeitbasis der Spur. Zeitpositionen sind relativ zum Spurstart. Die nominelle Bildrate bleibt eine technische Angabe. Entnommene Einzelbilder verwenden PNG in 8 oder 16 Bit mit dokumentierter RGB-Umrechnung. Die Metadaten enthalten die Spur, den Präsentationszeitstempel, die Zeitbasis, die relative Position, die Dekodierposition seit dem Sprung, Pixelgrösse und Decoderbibliotheken. Wiedergabe und Einzelschritte verwenden einen auf acht Einträge und 24 MB begrenzten Zwischenspeicher. [PyAV 15.1.0, Decoder und Suche](https://github.com/PyAV-Org/PyAV/blob/v15.1.0/av/container/input.pyx)

## Vortrainierte Modelle

Die Anwendung lädt dieselbe geprüfte Modelldatei pro Arbeitsprozess nur einmal. Die Dateien werden getrennt von der Fallbearbeitung bereitgestellt. Der Ordner `.modelle` ist standardmässig von der Versionsverwaltung ausgenommen.

```text
python scripts/setup_models.py herunterladen
python scripts/setup_models.py importieren --quelle <Ordner-mit-Modelldateien>
python scripts/setup_models.py pruefen
```

Mit `--modellordner` kann ein anderer Zielordner gewählt werden. `--modell` beschränkt die Aktion auf `yunet`, `mediapipe` oder `bisenet`. Dateigrösse und SHA-256 werden vor der Übernahme und beim erstmaligen Laden geprüft. Der installierte Stand, Quellen, Klassen, Eingabe- und Ausgabeverträge sowie bekannte Lizenzbedingungen stehen im [Modellmanifest](../fic/resources/models.json). Die vereinbarte nichtkommerzielle Verwendung ist für den jeweiligen Einsatzzweck mit den Bedingungen der Rechteinhaber abzugleichen. Ein gesonderter Lizenznachweis für die MediaPipe- und BiSeNet-Gewichtsdateien liegt hier nicht vor.

YuNet verarbeitet ein proportional skaliertes und mit Nullwerten aufgefülltes Raster. Die Abbildung zurück ins Basisbild schliesst die unterschiedlichen Rundungen für Breite und Höhe sowie die Auffüllränder ein. Der Detektionswert dient der Gesichtslokalisierung. MediaPipe Face Landmarker verarbeitet jede Aufnahme im Modus IMAGE. Die normalisierten x- und y-Koordinaten werden mit Ursprung und Grösse des Gesichtsausschnitts auf das Basisbild abgebildet. Das modellinterne z ist kein physisches Mass. BiSeNet ResNet34 verarbeitet dieselbe Auswahl mit anatomischem Umfeld. Die erste Ausgabe enthält 19 Klassen für das auf 512 × 512 skalierte Modellraster. Die aus den Logits abgeleitete rohe Klassenmaske bleibt von der zurücktransformierten Maske und den angenommenen fachlichen Fassungen unterscheidbar. [OpenCV FaceDetectorYN](https://docs.opencv.org/4.11.0/df/d20/classcv_1_1FaceDetectorYN.html), [MediaPipe Face Landmarker](https://developers.google.com/edge/mediapipe/solutions/vision/face_landmarker), [yakhyo/face-parsing ONNX-Aufbereitung](https://github.com/yakhyo/face-parsing/blob/313d1f9c9dbcb98fae12babdfea327369722682a/onnx_inference.py)

Die Modellseiten für Augen, Brauen und Ohrmuscheln verwenden die Konvention der Modellhersteller. Die anatomische Seitenzuordnung bleibt «Seitenzuordnung ungeklärt», bis sie fachlich festgelegt wird. Die Klassen für Ober- und Unterlippenrot stehen für die segmentierte sichtbare Farblippe. Die übrigen Untermerkmale werden fachlich beschrieben. Ein von Orientierungspunkten abgeleitetes Auswahlrechteck zeigt ein Untersuchungsfenster. Die Maske und das Rechteck treffen keine Aussage zur Beurteilbarkeit.

Für jede BiSeNet-Ohrklasse übernimmt der Vorschlag die grösste zusammenhängende Fläche ab 16 Pixeln im Modellraster. Dabei zählen auch diagonal benachbarte Pixel als zusammenhängend. Die Ohrmuschel erhält eine eigene Segmentierungsmaske. Ihr unmaskierter Bildausschnitt hat einen Rand von fünf Prozent der kürzeren Rechteckseite, auf den nächsten ganzen Pixel aufgerundet und an der Bildgrenze begrenzt. Die ursprüngliche Modellausgabe bleibt gespeichert. In bestehenden Fällen erzeugt «Ausgewähltes Gesicht verarbeiten» einen neuen Vorschlag. Manuelle oder bestätigte Festlegungen haben weiterhin Vorrang. [Klassenliste des Modellherstellers](https://github.com/yakhyo/face-parsing/blob/313d1f9c9dbcb98fae12babdfea327369722682a/utils/prepare_labels.py)

## Reproduzierbarer Modelltest

Der Test verwendet ein frei verfügbares NASA-Foto von Eileen Collins. Die Testkopie stammt aus scikit-image 0.24.0 und hat den SHA-256 `88431cd9653ccd539741b555fb0a46b61558b301d4110412b5bc28b5e3ea6cb5`. Speichern Sie die Datei lokal und setzen Sie `FIC_TEST_FACE_IMAGE` auf ihren Pfad. `FIC_MODEL_DIR` kann bei Bedarf auf einen vom Standard abweichenden Modellordner zeigen. [Datei](https://raw.githubusercontent.com/scikit-image/scikit-image/v0.24.0/skimage/data/astronaut.png), [Herkunft und Lizenzhinweis](https://scikit-image.org/docs/stable/api/skimage.data.html#skimage.data.astronaut)

```text
python -m pytest -q -s tests/test_imaging.py tests/test_imaging_models.py
```

Die Modellprüfung misst CPU-Laufzeiten und prüft eine, zwei sowie keine Detektionen, Orientierungspunkte, Maskengrössen, Klassennummern, Abbildungen und die räumliche Modellseitenkonvention beim verwendeten Bild. Die Laufzeitmessung umfasst beim ersten Aufruf das Laden und Prüfen der Modelle. Die Prüfung der Software dient der technischen Abnahme. Die institutseigene Validierung braucht geeignetes, repräsentatives Material und die freigegebenen Verfahrensregeln.
