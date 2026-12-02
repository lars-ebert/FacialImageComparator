import os
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
import pytest
from PIL import Image, ImageDraw
from PySide6.QtCore import QLocale, QPointF, QTimer, Qt
from PySide6.QtWidgets import QComboBox, QDialogButtonBox, QFileDialog, QListWidget, QPlainTextEdit

from fic.gui import MainWindow, localize, qt_environment
from fic.reporting import verify_package
from fic.store import sha256_file
from fic.terms import swiss_locale
from fic.ui_findings import ChoiceButtons
from fic.ui_material import active_region

qt_environment()


def make_still(path, contrast):
    original = Image.new("RGB", (420, 320), "#dce9ed")
    draw = ImageDraw.Draw(original)
    draw.ellipse((94, 24, 333, 302), fill="#e8c5a8", outline="#536574", width=4)
    for x in (160, 254):
        draw.arc((x-24, 108, x+33, 150), 190, 350, fill=contrast, width=4)
        draw.ellipse((x, 129, x+11, 141), fill="#2f4858")
    draw.line((194, 160, 184, 208, 211, 208), fill="#8f6b5d", width=3)
    draw.arc((171, 212, 255, 249), 20, 160, fill="#935f6c", width=3)
    original.save(path)


def select(combo, value):
    if isinstance(combo, ChoiceButtons):
        combo.buttons[value].click()
        return
    position = combo.findData(value)
    assert position >= 0, (combo.objectName(), value)
    combo.setCurrentIndex(position)


def idle(window, qtbot):
    qtbot.waitUntil(lambda: window.jobs.active == 0, timeout=30_000)


def drag_region(window, qtbot, role):
    pane = window.panes[role]
    select(pane.region, "eye_left")
    idle(window, qtbot)
    window.start_rectangle(pane, "region")
    origin = pane.viewer.mapFromScene(QPointF(235, 98))
    corner = pane.viewer.mapFromScene(QPointF(308, 158))
    qtbot.mousePress(pane.viewer.viewport(), Qt.MouseButton.LeftButton, pos=origin)
    qtbot.mouseMove(pane.viewer.viewport(), pos=corner)
    qtbot.mouseRelease(pane.viewer.viewport(), Qt.MouseButton.LeftButton, pos=corner)
    idle(window, qtbot)
    region = active_region(window.case.data, pane.frame_id, "eye_left", pane.face_id)
    assert region and region["method"] == "manual"
    assert region["side_assignment"] == "left"
    assert abs(region["rect"][0] - 235) <= 3
    return region


def test_vollstaendiger_manueller_qt_arbeitsablauf(qapp, qtbot, tmp_path):
    QLocale.setDefault(QLocale("en_US"))
    localize(qapp)
    window = MainWindow(model_directory=tmp_path / "Keine Modelle")
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)
    assert window.windowTitle() == "Kein Fall geöffnet"
    assert [window.tabs.tabText(i) for i in range(4)] == ["Vorbereitung", "Befunderhebung", "Bewertung", "Berichtserstellung"]
    assert swiss_locale().decimalPoint() == "."
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Close)
    assert buttons.button(QDialogButtonBox.StandardButton.Cancel).text().replace("&", "") == "Abbrechen"
    assert buttons.button(QDialogButtonBox.StandardButton.Close).text().replace("&", "") == "Schliessen"
    dialog = QFileDialog()
    dialog.setOption(QFileDialog.Option.DontUseNativeDialog)
    assert "Datei" in dialog.labelText(QFileDialog.DialogLabel.FileName)
    trace = tmp_path / "Spüre – Original.png"
    reference = tmp_path / "Référence Original.png"
    make_still(trace, "#3b4e59")
    make_still(reference, "#738383")
    trace_hash, reference_hash = map(sha256_file, (trace, reference))
    assert window.new_case_at(tmp_path / "Untersuchung Zürich", "DEMO-001", "Fachperson Beispiel",
                              assignment="Synthetischer Demonstrationsfall",
                              question="Welche Ausprägungen wurden eingetragen?")
    window.add_files("trace", [trace])
    window.add_files("reference", [reference])
    idle(window, qtbot)
    original_regions = {}
    for role in ("trace", "reference"):
        assert window.panes[role].frame_id
        assert "manuell" in window.panes[role].info.text().lower()
        original_regions[role] = drag_region(window, qtbot, role)
    pane = window.panes["trace"]
    pane.sliders["brightness"].setValue(24)
    pane.sliders["saturation"].setValue(-35)
    qtbot.wait(100)
    idle(window, qtbot)
    window.commit_view(pane)
    idle(window, qtbot)
    bound = active_region(window.case.data, pane.frame_id, "eye_left", pane.face_id)
    assert bound["adjustments"]["brightness"] == 24
    assert bound["adjustments"]["saturation"] == -35
    assert bound["display_asset_id"] != bound["crop_asset_id"]
    window.tabs.setCurrentIndex(1)
    listing = window.findings_page.regions
    index = next(i for i in range(listing.count()) if listing.item(i).data(Qt.ItemDataRole.UserRole) == "eye_left")
    listing.setCurrentRow(index)
    trace_pane = window.findings_page.panes["trace"]
    form = trace_pane.scroll.widget()
    assert not form.findChildren(QComboBox)
    assert "work_status" not in trace_pane._general and "visibility_reason" not in trace_pane._general
    assert window.findings_page.progress.text().startswith("0 von")
    assert not window.case.data["findings"]
    choice = form.findChild(ChoiceButtons, "trace_question_palpebral_fissure")
    trace_pane.scroll.ensureWidgetVisible(choice.buttons["rising"])
    qtbot.mouseClick(choice.buttons["rising"], Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: trace_pane.record is not None, timeout=2000)
    assert trace_pane.record["features"]["palpebral_fissure"]["status"] == "recorded"
    assert window.findings_page.progress.text().startswith("1 von")
    for role, option, observation in (
        ("trace", "rising", "  Grösse geprüft.\nHeller Bildausschnitt.  "),
        ("reference", "level", "Äusserer Augenwinkel ungefähr gleich hoch."),
    ):
        widget = window.findings_page.panes[role]
        select(widget.findChild(ChoiceButtons, role + "_visibility"), "visible")
        select(widget.findChild(ChoiceButtons, role + "_assessability"), "assessable")
        select(widget.findChild(ChoiceButtons, role + "_question_palpebral_fissure"), option)
        widget.findChild(QPlainTextEdit, role + "_observations").setPlainText(observation)
        widget._general["confirmed"].setChecked(True)
    trace_finding = window.findings_page.panes["trace"]
    old_region = original_regions["trace"]

    def attach_earlier_version():
        choices = trace_finding.findChild(QListWidget, "supporting_choices")
        item = next(choices.item(i) for i in range(choices.count())
                    if choices.item(i).data(Qt.ItemDataRole.UserRole) == ["region", old_region["id"]])
        item.setCheckState(Qt.CheckState.Checked)
        choices.window().accept()

    QTimer.singleShot(0, attach_earlier_version)
    trace_finding.select_supporting()
    qtbot.waitUntil(lambda: len(window.case.data["findings"]) == 2
                    and trace_finding.record.get("supporting_region_ids") == [old_region["id"]], timeout=5000)
    saved_trace = window.case.data["findings"][trace_finding.record["id"]]
    assert saved_trace["observations"] == "  Grösse geprüft.\nHeller Bildausschnitt.  "
    assert saved_trace["supporting_region_ids"] == [old_region["id"]]
    assert saved_trace["supporting_frame_ids"] == [old_region["frame_id"]]
    window.tabs.setCurrentIndex(2)
    table = window.comparison_page.table
    row = next(i for i in range(table.rowCount()) if "Linke Augenregion · Lidspalte" == table.item(i, 0).text())
    table.setCurrentCell(row, 0)
    assert table.item(row, 3).text() == "Unterschiedliche Merkmalsausprägungen eingetragen"
    assert table.item(row, 3).background().color().name() == "#ffdfaa"
    select(window.comparison_page.result, "unexplained_difference")
    window.comparison_page.explanation.setPlainText("Der demonstrierte Unterschied ist nicht erklärt.")
    window.comparison_page.conclusion["text"].setPlainText("Die Demonstrationsaufnahmen zeigen unterschiedliche Einträge.")
    window.comparison_page.conclusion["reasoning"].setPlainText("Eine personenbezogene Schlussfolgerung ist für die Zeichnungen gegenstandslos.")
    window.tabs.setCurrentIndex(3)
    idle(window, qtbot)
    window.request_report("preview")
    idle(window, qtbot)
    assert window.case.data["reports"]
    assert window.report_page.viewer
    qtbot.waitUntil(lambda: window.report_page.document.pageCount() >= 2, timeout=10000)
    window.report_page.jump(1)
    pdf = tmp_path / "bericht.pdf"
    data = tmp_path / "Datenausgabe"
    archive = tmp_path / "untersuchung.zip"
    window.request_report("pdf", target=pdf)
    idle(window, qtbot)
    assert pdf.read_bytes().startswith(b"%PDF")
    window.request_report("data", target=data)
    window.request_report("package", target=archive)
    idle(window, qtbot)
    assert (data / "untersuchung.json").is_file(), window.statusBar().currentMessage()
    assert archive.is_file(), window.statusBar().currentMessage()
    snapshot = verify_package(archive)
    originals = {entry["sha256"] for entry in snapshot["assets"].values() if entry["path"].startswith("originale/")}
    assert originals == {trace_hash, reference_hash}
    evidence = os.environ.get("FIC_GUI_EVIDENCE_DIR")
    if evidence:
        target = Path(evidence)
        target.mkdir(parents=True, exist_ok=True)
        (target / "gui-bericht.pdf").write_bytes(pdf.read_bytes())
        for page in range(4):
            window.tabs.setCurrentIndex(page)
            if page == 1:
                listing.setCurrentRow(index)
            if page == 2:
                table.setCurrentCell(row, 0)
            idle(window, qtbot)
            window.grab().save(str(target / f"gui-{page + 1}.png"))
    saved_findings = window.case.snapshot()["findings"]
    window.import_at(archive, tmp_path / "Wiederhergestellte Untersuchung")
    idle(window, qtbot)
    assert window.case.root.name == "Wiederhergestellte Untersuchung"
    assert window.case.data["findings"] == saved_findings
    assert bound["id"] in window.case.data["regions"]
    assert window.case.verify() == []
    window.close()


def test_gui_video_mehrere_einzelbilder(qapp, qtbot, tmp_path):
    localize(qapp)
    window = MainWindow(model_directory=tmp_path / "Keine Modelle")
    qtbot.addWidget(window)
    window.show()
    assert window.new_case_at(tmp_path / "Video-Fall", "VFR", "Fachperson Beispiel")
    source = tmp_path / "Zeitpositionen ä.mp4"
    with av.open(str(source), "w") as container:
        stream = container.add_stream("libx264", rate=25)
        stream.width, stream.height, stream.pix_fmt = 80, 64, "yuv420p"
        stream.codec_context.time_base = Fraction(1, 1000)
        stream.options = {"g": "2", "bf": "0"}
        for index, pts in enumerate([0, 42, 103, 168, 240]):
            pixels = np.full((64, 80, 3), index * 30, dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(pixels, format="rgb24")
            frame.pts, frame.time_base = pts, Fraction(1, 1000)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    window.add_files("trace", [source])
    idle(window, qtbot)
    pane = window.panes["trace"]
    assert pane.preview and pane.preview[1]["seconds"] == 0, pane.info.text()
    for position, direction, expected in ((0.110, 0, 0.103), (None, 1, 0.168)):
        window.seek_video(pane, seconds=position, direction=direction)
        idle(window, qtbot)
        assert pane.preview[1]["seconds"] == expected
        window.capture_preview(pane)
        idle(window, qtbot)
    assert [frame["metadata"]["seconds"] for frame in window.case.data["frames"].values()] == [0.103, 0.168]
    package = tmp_path / "Video-Untersuchung.zip"
    window.report_page.videos.setChecked(False)
    window.request_report("package", target=package)
    idle(window, qtbot)
    assert package.is_file(), window.statusBar().currentMessage()
    case_data = verify_package(package)
    assert any(asset.get("omitted") for asset in case_data["assets"].values())
    window.import_at(package, tmp_path / "Wiederhergestellter Video-Fall")
    idle(window, qtbot)
    assert window.panes["trace"].frame_id
    assert len(window.case.data["frames"]) == 2
    assert window.case.verify() == []
    window.close()


def test_gui_echte_modelle_und_geschuetzte_fassung(qapp, qtbot, tmp_path):
    source_value = os.environ.get("FIC_TEST_FACE_IMAGE")
    if not source_value:
        pytest.skip("Für den echten Modelltest FIC_TEST_FACE_IMAGE setzen.")
    localize(qapp)
    window = MainWindow(model_directory=Path(os.environ.get("FIC_MODEL_DIR", ".modelle")))
    qtbot.addWidget(window)
    window.show()
    assert window.new_case_at(tmp_path / "Modell-Fall", "Modelltest", "Fachperson Beispiel")
    source = Path(source_value)
    window.add_files("trace", [source])
    idle(window, qtbot)
    pane = window.panes["trace"]
    face = window.case.data["faces"].get(pane.face_id)
    assert face and face["processing"] == "complete", pane.info.text()
    assert face["mask_asset_id"] and face["landmarks_asset_id"]
    automatic = active_region(window.case.data, pane.frame_id, "eye_left", pane.face_id)
    assert automatic and automatic["side_assignment"] == "unknown"
    select(pane.region, "eye_left")
    window.infer_face(pane, face["id"])
    window.add_region(pane, (220, 92, 243, 117))
    idle(window, qtbot)
    chosen = active_region(window.case.data, pane.frame_id, "eye_left", pane.face_id)
    assert chosen["method"] == "manual" and tuple(chosen["rect"]) == (220, 92, 243, 117)
    assert automatic["id"] in window.case.data["regions"]
    assert any(row.get("proposal_only") for row in window.case.data["regions"].values())
    assert window.case.verify() == []
    window.close()
