"""Vergleichsansicht mit manueller Beurteilung und Untersuchungssitzungen."""

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFormLayout, QHBoxLayout, QHeaderView, QScrollArea,
    QSplitter, QStyledItemDelegate, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .domain import detailed_comparison_hint, feature_state
from .store import new_id, now
from .terms import format_time, label
from .ui_findings import answer_text, combo, make_text
from .ui_material import ROLES, load_region_picture
from .ui_prepare import bar, button, field_label
from .ui_text import T
from .ui_view import ImageView

CONCLUSION_FIELDS = (
    ("agreements", "relevant_similarities"), ("differences", "relevant_differences"),
    ("limitations", "limitations"), ("text", "conclusion"), ("reasoning", "reasoning"),
)


class ComparisonDelegate(QStyledItemDelegate):
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if index.data(Qt.ItemDataRole.UserRole) == "different":
            option.palette.setColor(QPalette.ColorRole.Highlight, QColor("#efc786"))
            option.palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#49320e"))


def comparison_description(finding, question):
    row = finding or {}
    key = question["id"]
    answer = row.get("answers", {}).get(key)
    detail = row.get("features", {}).get(key, {})
    text = answer_text(answer, question)
    additional = detail.get("description")
    lines = [text] if answer not in (None, [], "") else []
    if additional and additional != text:
        lines.append(additional)
    presence = detail.get("presence")
    if presence not in (None, "unknown"):
        lines.append(label("presence", presence))
    return "\n".join(lines) or T["no_answer"]


class ComparisonPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.rows = []
        self.current = None
        self.loading = False
        self.conclusion_dirty = self.comparison_dirty = False
        self._image_serial = 0
        outer = QVBoxLayout(self)
        heading = field_label(T["comparison"])
        heading.setProperty("heading", True)
        outer.addWidget(heading)
        outer.addWidget(field_label(T["compare_note"]))
        split = QSplitter(Qt.Orientation.Vertical)
        self.table = QTableWidget(0, 7)
        self.table.setObjectName("comparison_table")
        self.table.setHorizontalHeaderLabels((*T["comparison_headers"], "Spur beurteilbar", "Referenz beurteilbar"))
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setItemDelegate(ComparisonDelegate(self.table))
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.currentCellChanged.connect(self.select_row)
        split.addWidget(self.table)
        self.table.setMinimumHeight(180)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        scrolled = QVBoxLayout(content)
        row = QHBoxLayout()
        self.details = {}
        for role in ROLES:
            panel = QVBoxLayout()
            panel.addWidget(field_label(label("image_role", role)))
            image = ImageView()
            image.setMinimumHeight(125)
            panel.addWidget(image)
            text = field_label("")
            panel.addWidget(text)
            row.addLayout(panel, 1)
            self.details[role] = image, text
        scrolled.addLayout(row)
        comparison = QFormLayout()
        comparison.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        comparison.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.result = combo("comparison_result", "pending")
        self.result.setObjectName("comparison_result")
        self.result.currentIndexChanged.connect(self.comparison_changed)
        comparison.addRow(T["comparison_headers"][-1], self.result)
        self.explanation = make_text()
        self.explanation.textChanged.connect(self.comparison_changed)
        comparison.addRow(T["comparison_explanation"], self.explanation)
        scrolled.addLayout(comparison)

        conclusion = QFormLayout()
        conclusion.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        conclusion.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.conclusion = {}
        for key, title in CONCLUSION_FIELDS:
            widget = make_text()
            widget.setObjectName("conclusion_" + key)
            widget.textChanged.connect(self.conclusion_changed)
            self.conclusion[key] = widget
            conclusion.addRow(T[title], widget)
        self.scale = QComboBox()
        self.scale.currentIndexChanged.connect(self.conclusion_changed)
        self.scale_label = field_label(T["scale"])
        conclusion.addRow(self.scale_label, self.scale)
        scrolled.addLayout(conclusion)
        self.open_items = field_label("")
        scrolled.addWidget(self.open_items)
        self.complete_primary = button("complete_primary", window.complete_session)
        self.begin_review = button("review_start", window.begin_review)
        self.complete_review = button("review_complete", window.complete_session)
        self.previous_review = button("review_previous", window.show_primary)
        bar(scrolled, self.complete_primary, self.begin_review, self.complete_review, self.previous_review)
        scroll.setWidget(content)
        split.addWidget(scroll)
        split.setSizes([350, 380])
        outer.addWidget(split, 1)
        self.autosave_comparison = QTimer(self, interval=450, singleShot=True)
        self.autosave_comparison.timeout.connect(self.flush_comparison)
        self.autosave_conclusion = QTimer(self, interval=450, singleShot=True)
        self.autosave_conclusion.timeout.connect(self.flush_conclusion)

    def reload_if_current(self):
        if self.window.tabs.currentIndex() == 2 and not self.comparison_dirty:
            self.refresh()

    def refresh(self):
        if not self.flush():
            return
        self.loading = True
        current = (self.current[0]["id"], self.current[1]["id"]) if self.current else None
        self.rows = []
        session = self.window.active_session()
        if session:
            snapshot = self.window.case.data
            for region in snapshot["catalog"]["regions"]:
                left, right = [self.window.finding_for_compare(role, region["id"]) for role in ROLES]
                for question in region["questions"]:
                    candidates = [record for record in snapshot["comparisons"].values()
                                  if record["session_id"] == session["id"] and record["region_id"] == region["id"]
                                  and record["question_id"] == question["id"]
                                  and record["trace_finding_id"] == (left or {}).get("id")
                                  and record["reference_finding_id"] == (right or {}).get("id")]
                    selected = max(candidates, key=lambda record: record.get("revision", 0), default=None)
                    self.rows.append((region, question, left, right, selected))
        choose = 0
        with QSignalBlocker(self.table):
            self.table.setRowCount(len(self.rows))
            for index, row in enumerate(self.rows):
                region, question, left, right, comparison = row
                hint = "review" if (comparison or {}).get("requires_review") else detailed_comparison_hint(left, right, question)
                if current == (region["id"], question["id"]):
                    choose = index
                fields = (region["label"] + " · " + question["label"],
                          comparison_description(left, question),
                          comparison_description(right, question),
                          label("comparison_hint", hint),
                          label("comparison_result", (comparison or {}).get("result", "pending")),
                          label("assessability", feature_state(left, question["id"])),
                          label("assessability", feature_state(right, question["id"])))
                for col, value in enumerate(fields):
                    item = QTableWidgetItem(value)
                    item.setToolTip(value)
                    if hint == "different":
                        item.setBackground(QColor("#ffdfaa"))
                        item.setForeground(QColor("#49320e"))
                        item.setData(Qt.ItemDataRole.UserRole, "different")
                    self.table.setItem(index, col, item)
            if self.rows:
                self.table.setCurrentCell(choose, 0)
        self.table.resizeRowsToContents()
        issues = sum(detailed_comparison_hint(left, right, question) in {"open", "unilateral", "review"}
                     or bool((comparison or {}).get("requires_review"))
                     for _, question, left, right, comparison in self.rows)
        self.open_items.setText((f"{issues} offene, einseitige oder erneut zu prüfende Merkmale."
                                + (" Schlussfolgerung erneut prüfen." if (session or {}).get("conclusion_review_required") else ""))
                                if session else "")
        current_conclusion = (session or {}).get("conclusion", {})
        for key, widget in self.conclusion.items():
            widget.setEnabled(bool(session))
            widget.setPlainText(current_conclusion.get(key, ""))
        options = self.window.case.data["catalog"].get("scale", []) if session else []
        self.scale.clear()
        self.scale.addItem(T["no_answer"], None)
        for option in options:
            self.scale.addItem(option["label"], option["id"])
        self.scale.setCurrentIndex(max(0, self.scale.findData(current_conclusion.get("scale_id"))))
        self.scale.setVisible(bool(options))
        self.scale_label.setVisible(bool(options))
        primary = (session or {}).get("kind") == "primary"
        completed = (session or {}).get("status") == "complete"
        self.complete_primary.setVisible(primary and not completed)
        self.begin_review.setVisible(primary and completed)
        self.complete_review.setVisible(bool(session) and not primary and not completed)
        self.previous_review.setVisible(bool(session) and not primary and completed)
        self.loading = False
        self.select_row(choose if self.rows else -1, 0, force=True)

    def select_row(self, row, column=0, previous_row=-1, previous_column=-1, *, force=False):
        if self.loading:
            return
        if not force and not self.flush_comparison():
            return
        self.loading = True
        self._image_serial += 1
        serial = self._image_serial
        self.current = self.rows[row] if 0 <= row < len(self.rows) else None
        current = self.current
        usable = bool(current and (current[2] or current[3]))
        self.result.setEnabled(usable)
        self.explanation.setEnabled(usable)
        existing = current[4] if current else None
        self.result.setCurrentIndex(max(0, self.result.findData((existing or {}).get("result", "pending"))))
        self.explanation.setPlainText((existing or {}).get("explanation", ""))
        for index, role in enumerate(ROLES):
            picture, description = self.details[role]
            finding = current[index + 2] if current else None
            picture.show_message(T["no_region"])
            description.setText(T["no_answer"])
            if not finding:
                continue
            data = self.window.case.data
            frame = data["frames"].get(finding["frame_id"])
            region = data["regions"].get(finding["region_version_id"], {})
            view = finding.get("view", {})
            view_asset = self.window.path(view.get("asset_id"))
            if view_asset:
                def show(image, viewer=picture):
                    if self._image_serial == serial:
                        viewer.set_picture(image)
                source = self.window.path(frame["asset_id"]) if frame else None
                self.window.run_job(load_region_picture, (source, region, bool(view.get("original")), view_asset),
                                    key=("compared", role), done=show)
            texts = [self.window.frame_title(frame) if frame else T["no_frame"]]
            if region:
                texts += [self.window.short_version(region), label("side", region.get("side_assignment"))]
                texts.extend(n["text"] for n in region.get("annotations", []))
            if finding["observations"]:
                texts.append(finding["observations"])
            history = self.window.finding_history(role, finding["region_id"])
            if len(history) > 1:
                texts.append(T["history"])
                texts.extend(f"{format_time(entry['updated_at'])} · {label('finding_status', entry['status'])} · {entry['observations']}"
                             for entry in history if entry["id"] != finding["id"])
            description.setText("\n".join(texts))
        self.loading = False

    def comparison_changed(self):
        if not self.loading and self.current:
            self.comparison_dirty = True
            self.window.set_save_state("saving")
            self.autosave_comparison.start()

    def conclusion_changed(self):
        if not self.loading and self.window.case:
            self.conclusion_dirty = True
            self.window.set_save_state("saving")
            self.autosave_conclusion.start()

    def flush_comparison(self):
        if not self.comparison_dirty or not self.current or not self.window.case:
            return True
        self.autosave_comparison.stop()
        region, question, left, right, previous = self.current
        record = {
            "id": previous["id"] if previous else new_id(), "session_id": self.window.active_session()["id"],
            "region_id": region["id"], "question_id": question["id"],
            "trace_finding_id": (left or {}).get("id"), "reference_finding_id": (right or {}).get("id"),
            "result": self.result.currentData(), "explanation": self.explanation.toPlainText(), "requires_review": False,
        }
        try:
            saved = self.window.case.put("comparisons", record, "save_comparison")
        except (ValueError, OSError, RuntimeError) as error:
            self.window.save_error(error)
            return False
        self.current = region, question, left, right, saved
        index = next((i for i, row in enumerate(self.rows) if row[:2] == self.current[:2]), None)
        if index is not None:
            self.rows[index] = self.current
            self.table.item(index, 4).setText(label("comparison_result", saved["result"]))
            self.table.item(index, 3).setText(label("comparison_hint", detailed_comparison_hint(left, right, question)))
        self.comparison_dirty = False
        self.window.set_save_state("saved")
        return True

    def flush_conclusion(self):
        if not self.conclusion_dirty or not self.window.case:
            return True
        self.autosave_conclusion.stop()
        session = self.window.active_session()
        conclusion = {key: widget.toPlainText() for key, widget in self.conclusion.items()}
        conclusion.update(scale_id=self.scale.currentData(), examiner=session["examiner"], recorded_at=now())
        try:
            self.window.case.put("sessions", dict(session, conclusion=conclusion), "save_conclusion")
        except (ValueError, OSError, RuntimeError) as error:
            self.window.save_error(error)
            return False
        self.conclusion_dirty = False
        self.window.set_save_state("saved")
        return True

    def flush(self):
        a = self.flush_comparison()
        b = self.flush_conclusion()
        return a and b
