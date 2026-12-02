"""Schreibgeschützte Vorschau der archivierten Fallzustände."""

import json

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel, QPlainTextEdit,
    QSplitter, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .imaging import view_affine
from .alignment import documented_reference
from .store import safe_path
from .terms import format_time, label
from .ui_material import ROLES, active_region, region_identity, render_scene
from .ui_view import ImageView

ACTIONS = {
    "create_case": "Fallbeginn", "update_case": "Fallangaben geändert", "case_properties": "Falleigenschaften",
    "navigation": "Bildausschnitt navigiert", "synchronization": "Synchronisierung geändert",
    "alignment_guides": "Anzeige der Ausrichtungslinien geändert",
    "change_selected_frame": "Arbeitsquelle gewechselt", "manual_face": "Gesicht manuell festgelegt",
    "localize_faces": "Gesichtskandidaten bestimmt", "analyse_face": "Orientierung und Masken erzeugt",
    "manual_region": "Region bearbeitet", "view_commit": "Bildparameter übernommen",
    "alignment_points": "Ausrichtungspunkte festgelegt", "save_finding": "Befund gespeichert",
    "save_comparison": "Bewertung gespeichert", "save_conclusion": "Schlussfolgerung erfasst",
    "create_report": "Bericht erzeugt", "export": "Export erstellt", "undo": "Rückgängig",
    "redo": "Wiederholen", "jump": "Zu einem Arbeitsschritt zurückgesprungen",
    "import_original": "Original übernommen", "store_frame": "Einzelbild übernommen",
    "tree_visibility": "Sichtbarkeit einer Region geändert", "replace_face": "Gesichtsauswahl geändert",
    "complete_session": "Untersuchung abgeschlossen", "begin_review": "Unabhängige Überprüfung begonnen",
    "localize_failed": "Gesichtslokalisierung fehlgeschlagen", "analyse_failed": "Gesichtsanalyse fehlgeschlagen",
}


class HistoryDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.case = window.case
        self.state = None
        self.serial = dict.fromkeys(ROLES, 0)
        self.setWindowTitle("History · schreibgeschützte Vorschau")
        self.resize(1150, 800)
        layout = QVBoxLayout(self)
        self.overlays = QCheckBox("Gespeicherte Masken und Orientierungspunkte anzeigen")
        self.overlays.toggled.connect(lambda _: [self.show_image(role) for role in ROLES])
        layout.addWidget(self.overlays)
        split = QSplitter(Qt.Orientation.Vertical)
        self.steps = QTableWidget(0, 5)
        self.steps.setHorizontalHeaderLabels(["Nr.", "Zeit", "Aktion", "Quelle", "Status"])
        self.steps.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.steps.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.steps.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.steps.currentCellChanged.connect(lambda *_: self.show_state())
        split.addWidget(self.steps)
        sections = QTabWidget()
        images = QWidget()
        pair = QHBoxLayout(images)
        self.views = {}
        self.sources = {}
        self.captions = {}
        for role in ROLES:
            column = QVBoxLayout()
            column.addWidget(QLabel(label("role", role)))
            source = self.sources[role] = QComboBox()
            source.currentIndexChanged.connect(lambda _, key=role: self.show_image(key))
            column.addWidget(source)
            view = self.views[role] = ImageView()
            column.addWidget(view)
            self.captions[role] = QLabel()
            column.addWidget(self.captions[role])
            pair.addLayout(column, 1)
        sections.addTab(images, "Bilder und Regionen")
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        sections.addTab(self.details, "Falldaten und Befunde")
        self.record = QPlainTextEdit()
        self.record.setReadOnly(True)
        sections.addTab(self.record, "Strukturierter Fallzustand")
        split.addWidget(sections)
        split.setSizes([240, 510])
        layout.addWidget(split)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        events = list(reversed(self.case.data["events"]))
        chain = self.case.active_history()
        with QSignalBlocker(self.steps):
            self.steps.setRowCount(len(events))
            for index, event in enumerate(events):
                revision = event["revision"]
                in_chain = revision in chain or (
                    event.get("history_kind") in {"audit", "undo", "redo", "jump"}
                    and event.get("target_state") in chain)
                values = (str(revision), format_time(event["timestamp"]),
                          ACTIONS.get(event["action"], event["action"].replace("_", " ")),
                          self.source_text(event), "Aktiv" if in_chain else "Nicht im aktiven Verlauf")
                for col, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    if not in_chain:
                        item.setForeground(QColor("#7d8790"))
                    self.steps.setItem(index, col, item)
        if events:
            self.steps.setCurrentCell(0, 0)

    def source_text(self, event):
        for delta in event.get("changes", []):
            value = delta.get("after") or delta.get("before") or {}
            if delta.get("collection") == "materials":
                return value.get("name", "")
            if delta.get("collection") in {"frames", "regions", "faces", "findings"}:
                frame = self.case.data["frames"].get(value.get("frame_id"), value)
                material = self.case.data["materials"].get(frame.get("material_id"), {})
                return material.get("name") or value.get("frame_id") or value.get("id", "")
        return (event.get("details") or {}).get("filename") or event.get("actor", "")

    def revision(self):
        cell = self.steps.item(self.steps.currentRow(), 0)
        return int(cell.text()) if cell else None

    def show_state(self):
        revision = self.revision()
        if revision is None:
            return
        self.state = state = self.case.snapshot_at(revision)
        self.details.setPlainText(self.describe(state))
        self.record.setPlainText(json.dumps({key: value for key, value in state.items() if key != "events"},
                                           ensure_ascii=False, indent=2, sort_keys=True))
        for role, selector in self.sources.items():
            with QSignalBlocker(selector):
                selector.clear()
                for frame in state["frames"].values():
                    if state["materials"][frame["material_id"]]["role"] == role:
                        selector.addItem(self.window.frame_title(frame, state), frame["id"])
                selected = state["settings"].get("selected_frames", {}).get(role)
                selector.setCurrentIndex(max(0, selector.findData(selected)))
            self.show_image(role)

    def describe(self, state):
        from .ui_findings import answer_text

        lines = [f"Fallnummer · {state['number']}", f"Sachbearbeiter · {state['examiner']}",
                 f"Auftrag · {state.get('assignment', '')}", f"Fragestellung · {state.get('question', '')}", ""]
        regions = {row["id"]: row for row in state["catalog"]["regions"]}
        for finding in state["findings"].values():
            definition = regions[finding["region_id"]]
            lines += [f"{label('role', finding['role'])} · {definition['label']}",
                      f"Bild {finding.get('frame_id')} · Regionsfassung {finding.get('region_version_id')}",
                      f"{label('finding_status', finding.get('status'))} · {label('assessability', finding.get('assessability'))}"]
            for question in definition["questions"]:
                key = question["id"]
                if key in finding.get("answers", {}) or key in finding.get("features", {}):
                    lines.append(f"{question['label']} · {answer_text(finding.get('answers', {}).get(key), question)}")
            lines += [finding.get("observations", ""), finding.get("limitations", ""), ""]
        for comparison in state["comparisons"].values():
            definition = regions[comparison["region_id"]]
            question = next(q for q in definition["questions"] if q["id"] == comparison["question_id"])
            lines += [f"{definition['label']} · {question['label']} · {label('comparison_result', comparison['result'])}",
                      comparison.get("explanation", "")]
        for session in state["sessions"].values():
            conclusion = session.get("conclusion") or {}
            if conclusion:
                lines += ["", f"Schlussfolgerung · {session['examiner']}", conclusion.get("text", ""),
                          conclusion.get("reasoning", "")]
        return "\n".join(lines)

    def show_image(self, role):
        self.serial[role] += 1
        serial = self.serial[role]
        state = self.state
        frame = state["frames"].get(self.sources[role].currentData()) if state else None
        view = self.views[role]
        if not frame:
            view.show_message("In diesem Zustand ist kein Bild vorhanden.")
            self.captions[role].clear()
            return
        face_id = state["settings"].get("selected_faces", {}).get(frame["id"])
        bounds = frame["width"], frame["height"]
        adjustments = frame.get("view", {})
        self.captions[role].setText(" · ".join(
            f"{caption} {adjustments.get(key, default)}" for key, caption, default in
            (("brightness", "Helligkeit", 0), ("contrast", "Kontrast", 0), ("gamma", "Gamma", 1),
             ("rotation", "Drehung", 0), ("saturation", "Sättigung", 0))))
        rectangles = []
        face = state["faces"].get(face_id, {})
        for candidate in state["faces"].values():
            if candidate["frame_id"] == frame["id"]:
                rectangles.append((candidate["id"], candidate["rect"], candidate["id"] == face_id))
        hidden = state["settings"].get("hidden_regions", {})
        for definition in state["catalog"]["regions"]:
            row = active_region(state, frame["id"], definition["id"], face_id)
            if row and row.get("rect") and not hidden.get(region_identity(state, row)):
                rectangles.append((row["id"], row.get("quad") or row["rect"], False))
        affine = view_affine(*bounds, adjustments)
        def ready(result):
            if self.isVisible() and self.serial[role] == serial:
                view.set_picture(result[0], affine, bounds, rectangles=rectangles, points=result[2], mask=result[1])
                aligned = documented_reference(state)
                normal = aligned.get("roles", {}).get(role, {})
                if normal.get("frame_id") == frame["id"]:
                    view.set_reference(normal["center"], normal["length"])
                    basis = aligned["method"]
                else:
                    view.set_reference()
                    basis = "image"
                bookmark = state["settings"].get("navigation", {}).get("preparation", {}).get(role, {})
                if bookmark.get("frame") == frame["id"] and bookmark.get("face") == face_id:
                    view.apply_bookmark(view.compatible_bookmark(bookmark, basis))
        source = safe_path(self.case.root, state["assets"][frame["asset_id"]]["path"])
        def overlay(key):
            asset = state["assets"].get(face.get(key))
            return safe_path(self.case.root, asset["path"]) if asset and self.overlays.isChecked() else None
        self.window.run_job(render_scene, (source, adjustments, overlay("mask_asset_id"), overlay("landmarks_asset_id")), done=ready,
                            failure=lambda _: view.show_message("Die historische Bilddatei ist nicht verfügbar."),
                            key=("history", role))
