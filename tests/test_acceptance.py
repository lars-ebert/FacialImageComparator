import os
from pathlib import Path
from threading import Event
from zipfile import ZipFile

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt, QTimer
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QLineEdit

from fic.gui import MainWindow, localize
from fic.reporting import report_is_current, verify_package
from fic.store import history_index, sha256_file
from fic.ui_findings import ChoiceButtons
from fic.ui_history import HistoryDialog
from fic.ui_material import active_region, region_identity
from test_gui_workflow import idle, qt_environment, select

qt_environment()


def test_full_case_with_real_models_and_history(qapp, qtbot, tmp_path):
    photos = [os.environ.get(key) for key in ("FIC_TEST_FACE_IMAGE", "FIC_TEST_REF_IMAGE")]
    if not all(photos):
        pytest.skip("Zwei Quellen über FIC_TEST_FACE_IMAGE und FIC_TEST_REF_IMAGE bereitstellen.")
    localize(qapp)
    window = MainWindow(model_directory=Path(os.environ.get("FIC_MODEL_DIR", ".modelle")))
    qtbot.addWidget(window)
    window.resize(1400, 910)
    window.show()
    root = tmp_path / "Fall Historie"
    assert window.new_case_at(root, "QA A", "Sachbearbeitung",
                              assignment="Technischer Test\nZwei öffentliche Fotovorlagen",
                              question="Ist der Testablauf technisch reproduzierbar?")
    assert window.windowTitle() == "QA A"

    def rename(number):
        def edit():
            dialog = QApplication.activeModalWidget()
            dialog.findChild(QLineEdit, "properties_number").setText(number)
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()
        QTimer.singleShot(0, edit)
        window.edit_case_properties()
        assert window.windowTitle() == number
    for role, source in zip(("trace", "reference"), photos):
        window.add_files(role, [Path(source)])
    idle(window, qtbot)
    for role, pane in window.panes.items():
        frame = window.case.data["frames"][pane.frame_id]
        face = window.case.data["faces"][pane.face_id]
        assert frame["localization"] == "complete" and face["processing"] == "complete", pane.info.text()
        assert face["mask_asset_id"] and face["landmarks_asset_id"]
        assert frame["view"]["rotation"] == pane.sliders["rotation"].value()
    assert window.alignment_status.text() == "Massstab Auge–Kinn"
    trace, reference = window.panes.values()
    assert not trace.viewer.alignment_lines()
    qtbot.mouseClick(window.guides_toggle, Qt.MouseButton.LeftButton)
    for pane in (trace, reference):
        lines = pane.viewer.alignment_lines()
        assert len(lines) == 2 and all(a.y() == b.y() for a, b in lines)
        eyes = [pane.viewer._transform.map(QPointF(*eye)).y()
                for eye in window.case.data["faces"][pane.face_id]["alignment"]["eyes"]]
        assert lines[0][0].y() < min(eyes) <= max(eyes) < lines[1][0].y()
    window.synchronizers[0].setChecked(True)
    assert window.synchronizers[1].isChecked()
    trace.viewer.apply_bookmark({"x": 0.16, "y": 0.22, "zoom": 94})
    trace.viewer.navigation.emit()
    assert abs(reference.viewer.bookmark()["zoom"] - 94) < 1e-6
    assert abs(reference.viewer.bookmark()["x"] - trace.viewer.bookmark()["x"]) < .05
    trace.viewer.navigation_done.emit()
    before = active_region(window.case.data, trace.frame_id, "eye_left", trace.face_id)
    logical = region_identity(window.case.data, before)
    node = window._nodes[("trace", "region", logical)]
    window.tree_clicked(node)
    window.edit_toggle.setChecked(True)
    idle(window, qtbot)
    assert window.loupe_role == "reference"
    assert "Spurenmaterial" in reference.heading.text()
    points = trace.viewer.geometry_points(before.get("quad") or before["rect"])
    vertex = trace.viewer.mapFromScene(trace.viewer._transform.map(points[2]))
    qtbot.mousePress(trace.viewer.viewport(), Qt.MouseButton.LeftButton, pos=vertex)
    qtbot.mouseMove(trace.viewer.viewport(), pos=vertex + QPoint(17, 10))
    qtbot.mouseRelease(trace.viewer.viewport(), Qt.MouseButton.LeftButton, pos=vertex + QPoint(17, 10))
    idle(window, qtbot)
    after = active_region(window.case.data, trace.frame_id, "eye_left", trace.face_id)
    assert after["id"] != before["id"] and after["previous_id"] == before["id"]
    assert region_identity(window.case.data, after) == logical and after["quad"]
    assert window._nodes[("trace", "region", logical)]
    window.edit_toggle.setChecked(False)
    idle(window, qtbot)
    assert window.loupe_role is None and reference.heading.text() == "Referenzmaterial"
    window.tabs.setCurrentIndex(1)
    for region_id in ("eye_left", "nose"):
        listing = window.findings_page.regions
        row = next(i for i in range(listing.count()) if listing.item(i).data(Qt.ItemDataRole.UserRole) == region_id)
        listing.setCurrentRow(row)
        for role, pane in window.findings_page.panes.items():
            for field, value in (("visibility", "visible"), ("assessability", "assessable")):
                select(pane._general[field], value)
            pane._general["confirmed"].setChecked(True)
            key = "palpebral_fissure" if region_id == "eye_left" else "dorsum"
            combo = pane.findChild(ChoiceButtons, role + "_question_" + key)
            select(combo, ("rising" if role == "trace" else "level") if region_id == "eye_left" else "straight")
            pane._general["observations"].setPlainText(f"Testbefund {role} · {region_id}")
            assert pane.flush()
    window.tabs.setCurrentIndex(2)
    table = window.comparison_page.table
    row = next(i for i in range(table.rowCount()) if table.item(i, 0).text() == "Linke Augenregion · Lidspalte")
    table.setCurrentCell(row, 0)
    assert "Unterschiedliche" in table.item(row, 3).text()
    select(window.comparison_page.result, "unexplained_difference")
    window.comparison_page.explanation.setPlainText("Die Angaben dieses Softwaretests unterscheiden sich.")
    window.comparison_page.conclusion["text"].setPlainText("Erste kontrollierte Testfassung")
    window.comparison_page.conclusion["reasoning"].setPlainText("Zwei Testbilder und vier Regionsbefunde protokolliert.")
    assert window.flush_pending()
    b = history_index(window.case.data["events"])[0]
    window.request_report("pdf", target=tmp_path / "A.pdf")
    idle(window, qtbot)
    report = next(iter(window.case.data["reports"].values()))
    archive = tmp_path / "A.zip"
    window.request_report("package", target=archive)
    idle(window, qtbot)
    assert report_is_current(report, window.case.data)
    first = verify_package(archive)
    assert len(first["findings"]) == 4
    assert {sha256_file(Path(path)) for path in photos} == {
        first["assets"][row["asset_id"]]["sha256"] for row in first["materials"].values()}
    rename("QA C")
    c = window.case.data["revision"]
    window.close_case()
    assert window.open_case_at(root)
    idle(window, qtbot)
    assert window.windowTitle() == "QA C"
    assert window.guides_toggle.isChecked()
    original = window.case.snapshot()
    history = HistoryDialog(window)
    history.show()
    index = next(i for i in range(history.steps.rowCount()) if history.steps.item(i, 0).text() == str(b))
    history.steps.setCurrentCell(index, 0)
    idle(window, qtbot)
    assert "QA A" in history.details.toPlainText() and window.case.snapshot() == original
    history.reject()

    def confirm():
        warning = QApplication.activeModalWidget()
        assert "danach ausgeführten Schritte" in warning.text()
        next(button for button in warning.buttons() if button.text() == "Zurückspringen").click()
    QTimer.singleShot(0, confirm)
    assert window.return_to_history(b)
    rename("QA D")
    d = history_index(window.case.data["events"])[0]
    assert history_index(window.case.data["events"])[1][d] == b and c not in window.case.active_history()
    assert window.case.snapshot_at(c)["number"] == "QA C"
    new_report = tmp_path / "D.pdf"
    window.request_report("pdf", target=new_report)
    idle(window, qtbot)
    assert sha256_file(new_report) != sha256_file(tmp_path / "A.pdf")
    if target := os.environ.get("FIC_ACCEPTANCE_OUT"):
        out = Path(target)
        out.mkdir(exist_ok=True, parents=True)
        (out / "A.pdf").write_bytes((tmp_path / "A.pdf").read_bytes())
        (out / "D.pdf").write_bytes(new_report.read_bytes())
        with ZipFile(archive) as bundle:
            (out / "paketbericht.pdf").write_bytes(bundle.read("bericht.pdf"))
        window.tabs.setCurrentIndex(0)
        idle(window, qtbot)
        window.grab().save(str(out / "vorbereitung.png"))
        window.tabs.setCurrentIndex(1)
        idle(window, qtbot)
        window.grab().save(str(out / "befunderhebung.png"))
    window.close()


def test_stale_result_is_discarded_after_fork_and_case_change(qapp, qtbot, tmp_path):
    localize(qapp)
    window = MainWindow()
    qtbot.addWidget(window)
    assert window.new_case_at(tmp_path / "Fall A", "A", "QA")
    window.case.update_case(number="B")
    done = []
    barrier = Event()
    window.run_job(barrier.wait, (10,), done=lambda result: done.append(result))
    window.replay(False)
    assert window.case.data["number"] == "A"
    assert window.new_case_at(tmp_path / "Fall X", "X", "QA")
    barrier.set()
    idle(window, qtbot)
    assert done == [] and window.case.data["number"] == "X"
    window.close()
