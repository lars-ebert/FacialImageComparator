"""Unabhängig gebundene Befunde und kataloggesteuerte Merkmalsbeschreibung."""

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGridLayout, QHBoxLayout,
    QLineEdit, QListWidget, QListWidgetItem, QMenu, QPlainTextEdit, QPushButton, QScrollArea, QSplitter,
    QToolButton, QVBoxLayout, QWidget,
)

from .imaging import view_affine
from .store import new_id
from .terms import TERMS, format_number, label, parse_number
from .ui_material import ROLES, active_region
from .ui_prepare import bar, button, field_label
from .ui_text import T
from .ui_view import ImageView


def image_from_path(path):
    return QImage.fromData(path.read_bytes()) if path else None


def combo(group, default=None):
    result = QComboBox()
    for key, text in TERMS[group].items():
        result.addItem(text, key)
    result.setCurrentIndex(max(0, result.findData(default)))
    return result


class ChoiceButtons(QWidget):
    changed = Signal()

    def __init__(self, options, selected, *, multiple=False):
        super().__init__()
        self.multiple = multiple
        self.buttons = {}
        self.group = QButtonGroup(self)
        self.group.setExclusive(not multiple)
        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        columns = 1 if any(len(text) > 26 for _, text in options) else 2
        layout.setColumnStretch(columns, 1)
        for index, (key, text) in enumerate(options):
            choice = QToolButton()
            choice.setText(text)
            choice.setCheckable(True)
            choice.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            choice.setProperty("findingChoice", True)
            self.group.addButton(choice)
            self.buttons[key] = choice
            choice.setChecked(key in (selected or []) if multiple else key == selected)
            layout.addWidget(choice, index // columns, index % columns, Qt.AlignmentFlag.AlignLeft)
        self.setFocusProxy(self.group.checkedButton() or next(iter(self.buttons.values()), None))
        self.group.buttonClicked.connect(lambda _: self.changed.emit())

    def value(self):
        selected = [key for key, button in self.buttons.items() if button.isChecked()]
        return selected if self.multiple else next(iter(selected), None)


def finding_has_input(finding):
    return (any(value not in (None, [], "") for value in finding.get("answers", {}).values())
            or any(finding.get(key) for key in ("numeric_drafts", "features", "special_features", "observations",
                                                "limitations", "visibility_reason", "supporting_frame_ids"))
            or finding.get("visibility") not in (None, "unchecked")
            or finding.get("assessability") not in (None, "unchecked"))


def make_text(text="", height=65):
    editor = QPlainTextEdit(text)
    editor.setMinimumHeight(height)
    editor.setMaximumHeight(height + 70)
    return editor


def answer_text(value, question):
    if value is None or value == [] or value == "":
        return T["no_answer"]
    options = {option["id"]: option["label"] for option in question.get("options", [])}
    if isinstance(value, list):
        return ", ".join(options.get(item, label("answer_status", item)) for item in value)
    if type(value) in (int, float):
        return f"{format_number(value)} {question.get('unit') or ''}".rstrip()
    return options.get(value, value)


class FindingPane(QWidget):
    def __init__(self, page, role):
        super().__init__()
        self.page, self.window, self.role = page, page.window, role
        self.context = None
        self.record = None
        self.original = False
        self.dirty = False
        self._loading = False
        self._serial = 0
        self._support_frames = []
        self._support_regions = []
        self._answer_fields = []
        self._feature_fields = {}
        self._special = []
        self._copy_from = None
        self._general = {}
        top = QVBoxLayout(self)
        title = field_label(label("image_role", role))
        title.setProperty("heading", True)
        top.addWidget(title)
        self.picture = ImageView()
        self.picture.setMinimumHeight(225)
        self.picture.setObjectName(role + "_finding_image")
        top.addWidget(self.picture, 2)
        self.source = field_label(T["no_region"])
        top.addWidget(self.source)
        self.history = QListWidget()
        self.history.setAccessibleName(T["saved_observations"])
        self.history.currentItemChanged.connect(self.switch_history)
        self.history.hide()
        top.addWidget(self.history)
        self.picture.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.picture.customContextMenuRequested.connect(self.picture_menu)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMinimumHeight(190)
        self.scroll = scroll
        top.addWidget(scroll, 2)
        self.autosave = QTimer(self, interval=450, singleShot=True)
        self.autosave.timeout.connect(self.flush)

    def switched(self):
        if self._loading:
            return
        self.dirty = True
        self.window.set_save_state("saving")
        self.autosave.start()

    def make_state(self, form, name, key, default):
        widget = ChoiceButtons(list(TERMS[name].items()), default)
        widget.setObjectName(f"{self.role}_{key}")
        widget.setAccessibleName(T[key])
        form.addRow(field_label(T[key]))
        form.addRow(widget)
        widget.changed.connect(self.switched)
        self._general[key] = widget

    def plain_field(self, form, key, text=""):
        widget = make_text(text)
        widget.setObjectName(f"{self.role}_{key}")
        widget.textChanged.connect(self.switched)
        form.addRow(T[key], widget)
        self._general[key] = widget

    def fill(self, region_id, *, historical_id=None):
        if not self.flush():
            return
        self._loading = True
        self._serial += 1
        self._general = {}
        self._answer_fields = []
        self._feature_fields = {}
        with QSignalBlocker(self.history):
            self.history.clear()
            self.history.addItem(T["blank_finding"])
            row = 0
            if self.window.case:
                for item in self.window.finding_history(self.role, region_id):
                    frame = self.window.case.data["frames"].get(item["frame_id"], {})
                    source = self.window.frame_title(frame) if frame else T["no_frame"]
                    entry = QListWidgetItem(f"{source} · {label('finding_status', item['status'])} · {item.get('revision', '')}")
                    entry.setData(Qt.ItemDataRole.UserRole, item["id"])
                    self.history.addItem(entry)
                    if item["id"] == historical_id:
                        row = self.history.count() - 1
            self.history.setCurrentRow(row)
            self.history.setVisible(self.history.count() > 1)
            self.history.setFixedHeight(min(3, self.history.count()) * self.history.sizeHintForRow(0) + 6)
        body = QWidget()
        form = QFormLayout(body)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.scroll.setWidget(body)
        definition = self.window.region(region_id)
        data = self.window.case.data if self.window.case else None
        opened = data["findings"].get(historical_id) if data and historical_id else None
        preference = data["settings"].get("primary_evidence", {}).get(f"{self.role}:{region_id}") if data else None
        preferred = data["regions"].get(preference) if data else None
        frame = data["frames"].get(opened["frame_id"] if opened else
                                  preferred["frame_id"] if preferred else self.window.panes[self.role].frame_id) if data else None
        region = (data["regions"].get(opened["region_version_id"]) if opened
                  else preferred or active_region(data, frame["id"], region_id, self.window.panes[self.role].face_id)) if frame else None
        if not definition or not frame or not region:
            self.context = self.record = None
            self.source.setText(T["no_region"])
            self.picture.show_message(T["no_region"])
            form.addRow(field_label(T["no_region"]))
            self._loading = False
            return
        requested_original = bool(opened.get("view", {}).get("original")) if opened else self.original
        records = self.window.finding_history(self.role, region_id)
        matched = next((item for item in records if item["region_version_id"] == region["id"] and item["frame_id"] == frame["id"]
                        and bool(item.get("view", {}).get("original")) == requested_original), None)
        record = opened or matched
        self.record = record
        self.context = {"frame": frame, "region": region, "original": requested_original}
        model = self._copy_from or record or {}
        self._copy_from = None
        self._special = [dict(row) for row in model.get("special_features", [])]
        self._support_regions = list(model.get("supporting_region_ids", []))
        inferred_frames = {data["regions"][key]["frame_id"] for key in self._support_regions}
        self._support_frames = list(model.get("supporting_standalone_frame_ids",
                                    [key for key in model.get("supporting_frame_ids", []) if key not in inferred_frames]))
        frame_source = self.window.frame_title(frame)
        view_mode = T["original"] if requested_original else T["edited"]
        self.source.setText(f"{frame_source} · {self.window.short_version(region)} · {label('side', region.get('side_assignment'))} · {view_mode}")
        path = self.window.path(region.get("crop_asset_id") if requested_original else region.get("display_asset_id") or region.get("crop_asset_id"))
        if path:
            request = self._serial
            view = region.get("crop_transform" if requested_original else "display_transform")
            affine = view or view_affine(frame["width"], frame["height"], {} if requested_original else
                                         region.get("adjustments", {}), region.get("quad") or region.get("rect"))
            self.window.run_job(image_from_path, (path,), key=("observed", self.role),
                                done=lambda image: self.picture.set_picture(image, affine, (frame["width"], frame["height"]))
                                if request == self._serial else None)
        else:
            self.picture.show_message(T["source_hidden_reason"])
        form.addRow(field_label(definition["definition"]))
        for note in region.get("annotations", []):
            form.addRow(T["annotations"], field_label(note["text"]))
        self.make_state(form, "visibility", "visibility", model.get("visibility", region.get("visibility", "unchecked")))
        self.make_state(form, "assessability", "assessability", model.get("assessability", "unchecked"))
        stale = model.get("status") == "review_required"
        if stale:
            form.addRow(field_label(label("finding_status", "review_required")))
        for question in definition["questions"]:
            self.add_question(form, question, model.get("answers", {}).get(question["id"]),
                              model.get("numeric_drafts", {}).get(question["id"]), model.get("features", {}).get(question["id"], {}))
        if region_id == "special":
            self.special_summary = field_label("")
            self.update_special_summary()
            form.addRow(self.special_summary)
            positions = QPushButton("Besondere Merkmale erfassen…")
            positions.clicked.connect(self.edit_special)
            form.addRow(positions)
        self.plain_field(form, "observations", model.get("observations", ""))
        self.plain_field(form, "limitations", model.get("limitations", ""))
        confirmed = QCheckBox(T["confirmation"])
        confirmed.setObjectName(self.role + "_confirmation")
        confirmed.setChecked(bool(model.get("confirmed")) and not stale)
        confirmed.toggled.connect(self.switched)
        self._general["confirmed"] = confirmed
        form.addRow(confirmed)
        self._support_label = field_label("")
        self.update_support_label()
        form.addRow(T["support_label"], self._support_label)
        if opened and opened["status"] == "review_required":
            body.setEnabled(False)
        self._loading = False

    def add_question(self, form, question, value, draft, detail):
        title = field_label(question["label"])
        help_texts = [question["definition"], question["help"]]
        if question["views"]:
            help_texts.append(T["views"] + " · " + ", ".join(label("view", key) for key in question["views"]))
        if question.get("required"):
            help_texts.append(T["mandatory"])
        if question["type"] == "number":
            help_texts.append(f"{question['unit']} · {question['reference']}")
        help_text = field_label("\n".join(part for part in help_texts if part))
        help_text.setProperty("subtle", True)
        form.addRow(title)
        form.addRow(help_text)
        key = self.role + "_question_" + question["id"]
        kind = question["type"]
        if kind in ("single", "multiple"):
            options = [(option["id"], option["label"]) for option in question["options"]]
            if kind == "single":
                options.insert(0, (None, T["no_answer"]))
            editor = ChoiceButtons(options, value, multiple=kind == "multiple")
            editor.changed.connect(self.switched)
        elif kind == "number":
            current = draft if draft is not None else format_number(value) if value is not None else ""
            editor = QLineEdit(current)
            editor.textChanged.connect(self.switched)
        else:
            editor = make_text(value or "")
            editor.textChanged.connect(self.switched)
        title.setBuddy(editor)
        editor.setObjectName(key)
        editor.setAccessibleName(question["label"])
        form.addRow(editor)
        self._answer_fields.append((question, editor))
        fields = QFormLayout()
        assess = ChoiceButtons(list(TERMS["assessability"].items()), detail.get("assessability", "unchecked"))
        presence = ChoiceButtons(list(TERMS["presence"].items()), detail.get("presence", "unknown"))
        for caption, field in ((T["assessability"], assess), ("Vorhandensein", presence)):
            field.changed.connect(self.switched)
            field.setAccessibleName(caption)
            fields.addRow(field_label(caption))
            fields.addRow(field)
        free = None if kind == "text" else make_text(detail.get("description", ""), 40)
        if free:
            free.textChanged.connect(self.switched)
            fields.addRow("Beschreibung", free)
        restriction = QLineEdit(detail.get("limitations", ""))
        restriction.textChanged.connect(self.switched)
        fields.addRow(T["limitations"], restriction)
        form.addRow(fields)
        self._feature_fields[question["id"]] = assess, presence, free, restriction

    def picture_menu(self, point):
        menu = QMenu(self)
        for key, function in (("fit", self.picture.fit), ("actual", self.picture.actual),
                              ("original", lambda: self.switch_view(True)), ("edited", lambda: self.switch_view(False)),
                              ("show_source", lambda: self.window.show_context(self.role, self.context)),
                              ("supporting", self.select_supporting)):
            menu.addAction(T[key], function)
        menu.addAction("Primären Beleg wählen…", self.choose_primary)
        menu.addAction("Frühere Angaben zur erneuten Prüfung übernehmen", self.copy_previous)
        menu.exec(self.picture.viewport().mapToGlobal(point))

    def choose_evidence(self, title, caption, names):
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(640, 340)
        layout = QVBoxLayout(dialog)
        layout.addWidget(field_label(caption))
        listing = QListWidget()
        listing.setAccessibleName(caption)
        listing.addItems(names)
        listing.setCurrentRow(0)
        layout.addWidget(listing)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        listing.itemActivated.connect(dialog.accept)
        layout.addWidget(buttons)
        return listing.currentRow() if dialog.exec() else None

    def choose_primary(self):
        if not self.window.case or not self.flush():
            return
        from copy import deepcopy
        data = self.window.case.data
        region_id = self.page.region_id()
        rows = [row for row in data["regions"].values() if row["region_id"] == region_id and row.get("crop_asset_id")
                and data["materials"][data["frames"][row["frame_id"]]["material_id"]]["role"] == self.role]
        names = ["Aktuelle Quelle der Vorbereitung", *(self.support_region_text(row) for row in rows)]
        index = self.choose_evidence("Primärer Beleg", "Einzelbild und Regionsversion", names)
        if index is not None:
            settings = deepcopy(data["settings"])
            old = (self.context or {}).get("region", {}).get("id")
            new = rows[index - 1]["id"] if index else None
            settings.setdefault("primary_evidence", {})[f"{self.role}:{region_id}"] = new
            self.window.case.batch([], action="change_primary_evidence", fields={"settings": settings},
                                   invalidate={"role": self.role, "region_version_id": old} if old and old != new else None)
            self.fill(region_id)

    def copy_previous(self):
        if not self.context or not self.flush():
            return
        region_id = self.page.region_id()
        rows = [row for row in self.window.finding_history(self.role, region_id)
                if row["region_version_id"] != self.context["region"]["id"]]
        if rows:
            names = [f"{self.window.frame_title(self.window.case.data['frames'][row['frame_id']])} · Stand {row['revision']}"
                     for row in rows]
            index = self.choose_evidence("Frühere Angaben übernehmen", "Dokumentierter Befund", names)
            if index is not None:
                self._copy_from = {**rows[index], "status": "unreviewed", "confirmed": False}
                self.fill(region_id)
                self.switched()

    def update_special_summary(self):
        self.special_summary.setText("\n".join(f"{row['kind']} · {row['position']} · {row['description']}"
                                               for row in self._special) or "Keine besonderen Merkmale erfasst.")

    def edit_special(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Besondere Merkmale erfassen")
        form = QFormLayout(dialog)
        records = [dict(row) for row in self._special]
        listing = QListWidget()
        form.addRow(listing)
        kind, position, description = QLineEdit(), QLineEdit(), make_text()
        for caption, widget in (("Art", kind), ("Position im Bild", position), ("Beschreibung", description)):
            form.addRow(caption, widget)
        identifier = [None]
        def show():
            listing.clear()
            listing.addItems([f"{row['kind']} · {row['position']}" for row in records])
            identifier[0] = None
            for widget in (kind, position, description):
                widget.clear()
        def select(row):
            if row >= 0:
                value = records[row]
                identifier[0] = value["id"]
                kind.setText(value["kind"])
                position.setText(value["position"])
                description.setPlainText(value["description"])
        def save():
            if kind.text().strip() and position.text().strip():
                entry = {"id": identifier[0] or new_id(), "kind": kind.text(), "position": position.text(),
                         "description": description.toPlainText()}
                index = next((i for i, item in enumerate(records) if item["id"] == entry["id"]), len(records))
                records[index:index + 1] = [entry]
                show()
        def remove():
            if listing.currentRow() >= 0:
                records.pop(listing.currentRow())
                show()
        listing.currentRowChanged.connect(select)
        actions = QHBoxLayout()
        for caption, function in (("Übernehmen", save), ("Neuer Eintrag", show), ("Entfernen", remove)):
            control = QPushButton(caption)
            control.clicked.connect(function)
            actions.addWidget(control)
        form.addRow(actions)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        show()
        if dialog.exec():
            save()
            self._special = records
            self.update_special_summary()
            self.switched()

    def switch_history(self, current):
        if current and not self._loading and self.page.region_id():
            self.fill(self.page.region_id(), historical_id=current.data(Qt.ItemDataRole.UserRole))

    def switch_view(self, original):
        self.flush()
        self.original = original
        self.fill(self.page.region_id())

    def select_supporting(self):
        if not self.context:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(T["supporting"])
        dlg.resize(730, 410)
        layout = QVBoxLayout(dlg)
        listing = QListWidget()
        listing.setObjectName("supporting_choices")
        listing.setWordWrap(True)
        data = self.window.case.data

        def add(text, kind, identifier, selected):
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, [kind, identifier])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if selected else Qt.CheckState.Unchecked)
            listing.addItem(item)

        for frame in data["frames"].values():
            if data["materials"][frame["material_id"]]["role"] != self.role:
                continue
            if frame["id"] != self.context["frame"]["id"] or frame["id"] in self._support_frames:
                add(T["support_frame"] + " · " + self.window.frame_title(frame),
                    "frame", frame["id"], frame["id"] in self._support_frames)
            regions = [region for region in data["regions"].values()
                       if region["frame_id"] == frame["id"] and region["region_id"] == self.context["region"]["region_id"]
                       and region["id"] != self.context["region"]["id"] and region.get("crop_asset_id")]
            for region in sorted(regions, key=lambda row: row["revision"], reverse=True):
                add(self.support_region_text(region), "region", region["id"], region["id"] in self._support_regions)
        layout.addWidget(listing)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        layout.addWidget(buttons)
        if dlg.exec():
            chosen = [listing.item(i).data(Qt.ItemDataRole.UserRole) for i in range(listing.count())
                      if listing.item(i).checkState() == Qt.CheckState.Checked]
            self._support_frames = [identifier for kind, identifier in chosen if kind == "frame"]
            self._support_regions = [identifier for kind, identifier in chosen if kind == "region"]
            self.update_support_label()
            self.switched()

    def support_region_text(self, region):
        frame = self.window.case.data["frames"][region["frame_id"]]
        return (f"{T['support_crop']} · {self.window.frame_title(frame)} · "
                f"{self.window.short_version(region)} · {label('side', region.get('side_assignment'))}")

    def update_support_label(self):
        data = self.window.case.data
        descriptions = [self.window.frame_title(data["frames"][identifier]) for identifier in self._support_frames]
        descriptions.extend(self.support_region_text(data["regions"][identifier]) for identifier in self._support_regions)
        self._support_label.setText("\n".join(descriptions) or T["no_answer"])

    def flush(self):
        if not self.dirty or not self.context or not self.window.case:
            return True
        self.autosave.stop()
        answers, drafts = {}, {}
        for question, editor in self._answer_fields:
            kind = question["type"]
            if kind in ("single", "multiple"):
                value = editor.value()
            elif kind == "number":
                value = None
                if editor.text():
                    try:
                        value = parse_number(editor.text())
                        editor.setToolTip("")
                    except ValueError:
                        drafts[question["id"]] = editor.text()
                        editor.setToolTip(T["numeric_error"])
            else:
                value = editor.toPlainText()
            if value not in (None, [], ""):
                answers[question["id"]] = value
        controls = self._general
        region, frame = self.context["region"], self.context["frame"]
        original = self.context["original"]
        asset_id = region.get("crop_asset_id") if original else region.get("display_asset_id") or region.get("crop_asset_id")
        current = self.record or {}
        features = {}
        for key, (assess, presence, free, restrictions) in self._feature_fields.items():
            detail = {"status": "recorded", "assessability": assess.value(),
                      "presence": presence.value(), "description": free.toPlainText() if free else answers.get(key, ""),
                      "limitations": restrictions.text(), "frame_id": frame["id"], "region_version_id": region["id"]}
            if (key in answers or detail["assessability"] != "unchecked" or detail["presence"] != "unknown"
                    or detail["description"] or detail["limitations"]):
                features[key] = detail
        regions = self.window.case.data["regions"]
        supporting_frames = list(dict.fromkeys([*self._support_frames, *(regions[key]["frame_id"] for key in self._support_regions)]))
        updated = dict(current, id=current.get("id") or new_id(), session_id=self.window.active_session()["id"],
                       role=self.role, region_id=region["region_id"], region_version_id=region["id"],
                       frame_id=frame["id"], answers=answers, features=features, special_features=self._special, numeric_drafts=drafts,
                       visibility=controls["visibility"].value(), assessability=controls["assessability"].value(),
                       status="review_required" if current.get("status") == "review_required" else "unreviewed",
                       observations=controls["observations"].toPlainText(), limitations=controls["limitations"].toPlainText(),
                       confirmed=controls["confirmed"].isChecked(), supporting_frame_ids=supporting_frames,
                       supporting_region_ids=self._support_regions, supporting_standalone_frame_ids=self._support_frames,
                       view={"original": original, "asset_id": asset_id,
                             "adjustments": {} if original else region.get("adjustments", {}),
                             "transform": region.get("crop_transform" if original else "display_transform")})
        updated.pop("requested_status", None)
        if updated["confirmed"]:
            relevant = (updated["visibility"] in {"visible", "partial"}
                        and updated["assessability"] in {"assessable", "limited"})
            documented = updated["visibility"] != "unchecked" and updated["assessability"] != "unchecked"
            answered = all(not question["required"] or question["id"] in answers for question, _ in self._answer_fields)
            if documented and (not relevant or answered) and not drafts:
                updated["status"] = "reviewed"
                for feature in features.values():
                    feature["status"] = "reviewed"
            else:
                self.window.message(T["finding_incomplete"])
        if current or finding_has_input(updated):
            try:
                self.record = self.window.case.put("findings", updated, "save_finding")
            except (OSError, ValueError, RuntimeError) as error:
                self.window.save_error(error)
                return False
        self.dirty = False
        self.window.set_save_state("saved")
        self.window.comparison_page.reload_if_current()
        self.page.update_progress()
        return True


class FindingsPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.reference_revealed = False
        self._updating = False
        layout = QVBoxLayout(self)
        heading = field_label(T["description"])
        heading.setProperty("heading", True)
        layout.addWidget(heading)
        navigation = QHBoxLayout()
        navigation.addWidget(button("previous_region", lambda: self.advance(-1)))
        navigation.addWidget(button("next_region", lambda: self.advance(1)))
        navigation.addWidget(window.make_synchronizer())
        self.progress = field_label("")
        navigation.addWidget(self.progress)
        layout.addLayout(navigation)
        workspace = QSplitter()
        self.regions = QListWidget()
        self.regions.setWordWrap(True)
        self.regions.setMinimumWidth(145)
        self.regions.setMaximumWidth(245)
        self.regions.setAccessibleName(T["region"])
        self.regions.currentRowChanged.connect(self.select_region)
        workspace.addWidget(self.regions)
        self.panes = {role: FindingPane(self, role) for role in ROLES}
        workspace.addWidget(self.panes["trace"])
        self.reference_box = QWidget()
        right = QVBoxLayout(self.reference_box)
        right.setContentsMargins(0, 0, 0, 0)
        right.addWidget(self.panes["reference"])
        self.blind_notice = field_label(T["reference_hidden"])
        right.addWidget(self.blind_notice)
        self.reveal = button("reveal_reference", self.reveal_reference)
        right.addWidget(self.reveal)
        workspace.addWidget(self.reference_box)
        workspace.setStretchFactor(1, 1)
        workspace.setStretchFactor(2, 1)
        layout.addWidget(workspace, 1)

    def populate(self, catalog):
        current = self.window.case.data["settings"].get("findings_region", self.region_id()) if self.window.case else self.region_id()
        with QSignalBlocker(self.regions):
            self.regions.clear()
            for index, region in enumerate(catalog.get("regions", [])):
                item = QListWidgetItem(region["label"])
                item.setData(Qt.ItemDataRole.UserRole, region["id"])
                self.regions.addItem(item)
                if current == region["id"]:
                    self.regions.setCurrentRow(index)
            if self.regions.currentRow() < 0 and self.regions.count():
                self.regions.setCurrentRow(0)
        self.refresh()

    def region_id(self):
        current = self.regions.currentItem()
        return current.data(Qt.ItemDataRole.UserRole) if current else None

    def select_region(self):
        if self.window.case and self.region_id() and not self.window._swapping and self.flush():
            from copy import deepcopy
            settings = deepcopy(self.window.case.data["settings"])
            settings["findings_region"] = self.region_id()
            self.window.case.update_case(settings=settings, action="selection")
        self.refresh()

    def advance(self, increment):
        self.regions.setCurrentRow(max(0, min(self.regions.count()-1, self.regions.currentRow() + increment)))

    def reveal_reference(self):
        self.reference_revealed = True
        self.refresh()

    def refresh(self):
        if self._updating:
            return
        self._updating = True
        try:
            hidden = self.window.case and self.window.case.data["settings"].get("blind_reference") and not self.reference_revealed
            self.panes["reference"].setVisible(not hidden)
            self.blind_notice.setVisible(bool(hidden))
            self.reveal.setVisible(bool(hidden))
            for role, pane in self.panes.items():
                if role != "reference" or not hidden:
                    pane.fill(self.region_id())
            self.update_progress()
        finally:
            self._updating = False

    def flush(self):
        results = [pane.flush() for pane in self.panes.values()]
        return all(results)

    def update_progress(self):
        session = self.window.active_session()
        if not session:
            self.progress.clear()
            return
        recorded = {(row["role"], row["region_id"]) for row in self.window.case.data["findings"].values()
                    if row["session_id"] == session["id"] and row["status"] != "review_required" and finding_has_input(row)}
        self.progress.setText(f"{len(recorded)} von {2 * self.regions.count()} Regionsbefunden erfasst")
