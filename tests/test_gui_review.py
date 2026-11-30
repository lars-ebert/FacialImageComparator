from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QInputDialog, QPlainTextEdit

from fic.demo import create_demo
from fic.gui import MainWindow, localize, qt_environment

qt_environment()


def test_review_reveals_primary_only_after_own_findings(qapp, qtbot, tmp_path, monkeypatch):
    case = create_demo(tmp_path / "Unabhängige Überprüfung")
    primary_id = case.data["active_session_id"]
    primary_findings = case.snapshot()["findings"]
    primary_text = case.data["sessions"][primary_id]["conclusion"]["text"]
    root = case.root
    case.close()
    localize(qapp)
    window = MainWindow(model_directory=tmp_path / "Ohne Modelle")
    qtbot.addWidget(window)
    window.show()
    window.open_case_at(root)
    qtbot.waitUntil(lambda: not window.jobs.active, timeout=10_000)
    monkeypatch.setattr(QInputDialog, "getText", lambda *args: ("Fachperson Überprüfung", True))
    revealed = []

    def read_dialog(dialog):
        revealed.extend(widget.toPlainText() for widget in dialog.findChildren(QPlainTextEdit))
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QDialog, "exec", read_dialog)
    window.begin_review()
    review = window.active_session()
    assert review["kind"] == "review"
    assert review["id"] != primary_id
    assert not window.finding_history("trace", "eye_left")
    assert not window.can_view_reports()
    window.show_primary()
    assert not revealed

    window.tabs.setCurrentIndex(2)
    window.comparison_page.conclusion["text"].setPlainText("Die eigene Beobachtung bleibt eingeschränkt.")
    window.comparison_page.conclusion["reasoning"].setPlainText("Grundlage ist eine synthetische Zeichnung.")
    window.complete_session()
    assert window.active_session()["status"] == "draft"

    window.tabs.setCurrentIndex(1)
    regions = window.findings_page.regions
    row = next(i for i in range(regions.count()) if regions.item(i).data(Qt.ItemDataRole.UserRole) == "eye_left")
    regions.setCurrentRow(row)
    trace = window.findings_page.panes["trace"]
    for field, value in (("visibility", "hidden"), ("assessability", "not_assessable"),
                         ("work_status", "reviewed")):
        option = trace._general[field]
        option.setCurrentIndex(option.findData(value))
    trace._general["visibility_reason"].setText("Für diese Übung als verdeckt dokumentiert.")
    trace._general["confirmed"].setChecked(True)
    assert trace.flush()
    assert trace.record["status"] == "reviewed"
    assert trace.record["session_id"] == review["id"]
    window.complete_session()
    assert window.active_session()["status"] == "complete"
    assert window.can_view_reports()
    window.show_primary()
    assert len(revealed) == 1 and primary_text in revealed[0]
    assert all(window.case.data["findings"][key] == original for key, original in primary_findings.items())
    qtbot.waitUntil(lambda: not window.jobs.active, timeout=10_000)
    window.close()
