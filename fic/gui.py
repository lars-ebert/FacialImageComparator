"""Lokale Qt-Desktopanwendung für den forensischen Gesichtsbildvergleich."""

import argparse
import os
import shutil
import sqlite3
import sys
from concurrent.futures.process import BrokenProcessPool
from copy import deepcopy
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QLibraryInfo, QPointF, QSettings, QSignalBlocker, QTimer, QTranslator
from PySide6.QtGui import QAction, QColor, QKeySequence, QPalette
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
    QFormLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMainWindow,
    QMessageBox, QSplitter, QTabWidget, QVBoxLayout, QWidget,
)

from . import reporting
from .store import CaseStore, historical_assets, history_index, new_id, now, safe_path, sha256_file, verify_assets, write_asset
from .terms import RESOURCE_DIR, TABS, TITLE, label, load_catalog, swiss_locale
from .ui_compare import ComparisonPage
from .ui_findings import FindingsPage, make_text
from .ui_history import HistoryDialog
from .ui_jobs import Jobs
from .ui_material import ROLES, Preparation, active_region
from .ui_prepare import MaterialPane, bar, button, field_label
from .ui_text import T
from .ui_workspace import Workspace

try:
    from PySide6.QtPdf import QPdfDocument
    from PySide6.QtPdfWidgets import QPdfView
except ImportError:
    QPdfDocument = QPdfView = None

APP_ERRORS = (OSError, ValueError, RuntimeError, sqlite3.Error)


def copy_pdf(source, target):
    target = Path(target)
    with TemporaryDirectory(dir=target.parent, prefix=".gesichtsbild-") as staging:
        temporary = Path(staging) / "bericht.pdf"
        shutil.copyfile(source, temporary)
        temporary.replace(target)


def create_report(root, snapshot, external=None):
    with TemporaryDirectory() as staging:
        source = Path(staging) / "bericht.pdf"
        report = reporting.generate_pdf(root, snapshot, source)
        identifier = report["id"]
        asset = write_asset(root, f"berichte/{identifier}.pdf", source, "application/pdf")
        if external:
            copy_pdf(source, external)
    metadata = {key: report[key] for key in ("case_revision", "template_version", "created_at", "status")}
    return asset, {"id": identifier, "asset_id": asset["id"], **metadata}


def export_frozen(kind, root, snapshot, target, include):
    exporter = reporting.export_package if kind == "package" else reporting.export_data
    result = exporter(root, snapshot, target, include_original_videos=include)
    archive = Path("exporte") / new_id()
    retained = safe_path(root, archive)
    retained.parent.mkdir(parents=True, exist_ok=True)
    if kind == "package":
        retained.mkdir()
        shutil.copy2(result, retained / result.name)
        checksum = result.with_name(result.name + ".sha256")
        shutil.copy2(checksum, retained / checksum.name)
    else:
        shutil.copytree(result.parent, retained)
    return {"filename": result.name, "sha256": sha256_file(result), "size": result.stat().st_size,
            "archived_path": (archive / result.name).as_posix(), "case_revision": snapshot["revision"],
            "state": history_index(snapshot["events"])[0], "format": kind}


def qt_environment():
    for key in ("QT_QPA_PLATFORM_PLUGIN_PATH", "QT_QPA_FONTDIR"):
        if "cv2" in os.environ.get(key, "").lower().replace("\\", "/"):
            os.environ.pop(key)


def localize(app):
    from PySide6.QtCore import QLocale

    QLocale.setDefault(swiss_locale())
    path = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    for previous in getattr(app, "translators", []):
        app.removeTranslator(previous)
    translators = []
    for catalog, directory in (("qt_de", path), ("qtbase_de", path), ("qt_de_CH", str(RESOURCE_DIR))):
        translator = QTranslator(app)
        if translator.load(catalog, directory):
            app.installTranslator(translator)
            translators.append(translator)
    app.translators = translators
    app.setStyle("Fusion")
    palette = QPalette()
    colours = {
        "Window": "#f3f6fa", "WindowText": "#233649", "Base": "#ffffff",
        "AlternateBase": "#f4f7fb", "ToolTipBase": "#ffffff", "ToolTipText": "#233649",
        "Text": "#213548", "Button": "#eef3f8", "ButtonText": "#233649",
        "BrightText": "#ffffff", "Link": "#1c6885", "LinkVisited": "#604f84",
        "Highlight": "#24748e", "HighlightedText": "#ffffff", "PlaceholderText": "#5e7283",
        "Light": "#f9fbff", "Midlight": "#e0e8f1", "Mid": "#9eaebc",
        "Dark": "#526779", "Shadow": "#273b4c",
    }
    for role, colour in colours.items():
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(colour))
    for role in ("WindowText", "Text", "ButtonText"):
        palette.setColor(QPalette.ColorGroup.Disabled, getattr(QPalette.ColorRole, role), QColor("#657789"))
    app.setPalette(palette)


class ReportPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.report_id = None
        layout = QVBoxLayout(self)
        heading = field_label(T["report"])
        heading.setProperty("heading", True)
        layout.addWidget(heading)
        self.tools = QWidget()
        actions = QVBoxLayout(self.tools)
        actions.setContentsMargins(0, 0, 0, 0)
        bar(actions, button("preview", lambda: window.request_report("preview")),
            button("pdf_export", lambda: window.request_report("pdf")),
            button("data_export", lambda: window.request_report("data")),
            button("package_export", lambda: window.request_report("package")))
        self.videos = QCheckBox(T["include_videos"])
        self.videos.setChecked(True)
        self.reports = QComboBox()
        self.reports.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.reports.setMinimumContentsLength(24)
        self.reports.setAccessibleName(T["report"])
        self.reports.currentIndexChanged.connect(lambda: self.display_report(self.reports.currentData()))
        bar(actions, self.videos, self.reports)
        layout.addWidget(self.tools)
        self.info = field_label(T["no_case"])
        layout.addWidget(self.info)
        self.viewer = None
        if QPdfView is not None:
            self.document = QPdfDocument(self)
            self.viewer = QPdfView(self)
            self.viewer.setDocument(self.document)
            self.viewer.setPageMode(QPdfView.PageMode.MultiPage)
            self.viewer.setZoomMode(QPdfView.ZoomMode.FitToWidth)
            self.navigation = QWidget()
            nav = QHBoxLayout(self.navigation)
            nav.setContentsMargins(0, 0, 0, 0)
            nav.addWidget(button("prev_page", lambda: self.jump(-1)))
            nav.addWidget(button("next_page", lambda: self.jump(1)))
            nav.addWidget(button("fit_page", lambda: self.viewer.setZoomMode(QPdfView.ZoomMode.FitInView)))
            nav.addWidget(button("fit_width", lambda: self.viewer.setZoomMode(QPdfView.ZoomMode.FitToWidth)))
            nav.addStretch()
            layout.addWidget(self.navigation)
            layout.addWidget(self.viewer, 1)
        else:
            layout.addStretch()

    def show_reports(self):
        permitted = self.window.can_view_reports()
        self.tools.setEnabled(permitted)
        if self.viewer:
            self.viewer.setVisible(permitted)
            self.navigation.setVisible(permitted)
        with QSignalBlocker(self.reports):
            self.reports.clear()
            if permitted:
                metadata = self.window.case.data["reports"].values()
                for report in sorted(metadata, key=lambda item: item.get("created_at"), reverse=True):
                    status = self.window.report_status(report)
                    self.reports.addItem(T["report_ready"].format(revision=report["case_revision"], status=status), report["id"])
            if self.report_id:
                self.reports.setCurrentIndex(max(0, self.reports.findData(self.report_id)))
        if permitted:
            identifier = self.reports.currentData()
            if identifier != self.report_id:
                self.display_report(identifier)
            elif identifier:
                report = self.window.case.data["reports"][identifier]
                self.info.setText(T["report_ready"].format(revision=report["case_revision"], status=self.window.report_status(report)))
            else:
                self.info.clear()
        else:
            self.display_report(None)
            self.info.setText(T["review_needed"] if self.window.case else T["no_case"])

    def display_report(self, identifier):
        self.report_id = identifier
        if self.viewer:
            self.document.close()
        if not identifier or not self.window.can_view_reports():
            return
        data = self.window.case.data["reports"].get(identifier)
        if data is None:
            return
        path = self.window.path(data["asset_id"])
        self.info.setText(T["report_ready"].format(revision=data["case_revision"], status=self.window.report_status(data)))
        if not path:
            self.info.setText(T["pdf_load"])
        elif self.viewer and self.document.load(str(path)) != QPdfDocument.Error.None_:
            self.info.setText(T["pdf_load"])
        elif not self.viewer:
            self.info.setText(self.info.text() + " · " + path.name)

    def jump(self, delta):
        if self.viewer and self.document.pageCount():
            navigator = self.viewer.pageNavigator()
            page = max(0, min(self.document.pageCount() - 1, navigator.currentPage() + delta))
            navigator.jump(page, QPointF(), 0)


class MainWindow(QMainWindow, Preparation, Workspace):
    def __init__(self, *, model_directory=None):
        super().__init__()
        self.setWindowTitle(TITLE)
        self.setObjectName("main_window")
        self.resize(1350, 900)
        self.setMinimumSize(760, 510)
        self.case = None
        self._catalog = load_catalog()
        self._closing_requested = self._swapping = False
        self._job_epoch = 0
        self.settings = QSettings("FacialImageComparator", "Desktop")
        configured = self.settings.value("model_directory", "", type=str)
        self.model_directory = Path(model_directory or os.environ.get("FIC_MODELS") or configured or Path.cwd() / ".modelle").resolve()
        self.jobs = Jobs(self)
        self.jobs.activity.connect(self.activity)

        container = QWidget()
        body = QVBoxLayout(container)
        body.setContentsMargins(14, 12, 14, 8)
        self.setCentralWidget(container)
        masthead = QHBoxLayout()
        title = self.case_title = QLabel(T["no_case"])
        title.setObjectName("title")
        masthead.addWidget(title)
        masthead.addStretch()
        self.session_badge = field_label("")
        self.session_badge.setObjectName("session_indicator")
        masthead.addWidget(self.session_badge)
        body.addLayout(masthead)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("workflow_tabs")
        body.addWidget(self.tabs, 1)
        self.panes = {role: MaterialPane(self, role) for role in ROLES}
        prep = self.setup_workspace()
        self.findings_page = FindingsPage(self)
        self.connect_image_pairs()
        self.comparison_page = ComparisonPage(self)
        self.report_page = ReportPage(self)
        for widget, title in zip((prep, self.findings_page, self.comparison_page, self.report_page), TABS):
            self.tabs.addTab(widget, title)
        self.tabs.currentChanged.connect(self.tab_changed)
        self.status = QLabel()
        self.status.setObjectName("save_state")
        self.background = QLabel(T["idle"])
        self.statusBar().addPermanentWidget(self.background)
        self.statusBar().addPermanentWidget(self.status)
        self._menus()
        self._style()
        self.refresh_case()

    def _style(self):
        self.setStyleSheet("""
            QMainWindow, QTabWidget::pane { background: #f5f7fa; }
            QLabel#title { font-size: 23px; font-weight: 650; color: #182b3c; }
            QLabel[heading="true"] { font-size: 16px; font-weight: 600; color: #1c3b4b; }
            QLabel[subtle="true"] { color: #385163; }
            QTabBar::tab { padding: 10px 20px; }
            QTabBar::tab:selected { background: #ffffff; color: #16586f; }
            QLineEdit, QComboBox, QPlainTextEdit { background: #ffffff; }
            QToolButton, QPushButton { padding: 3px 7px; }
            QToolButton[findingChoice="true"]:checked { background: #c3e5ee; color: #123646; font-weight: 600; }
            QSplitter::handle { background: #d9e1ea; }
            QHeaderView::section { background: #e3ebf3; padding: 4px; }
        """)

    def _menus(self):
        case = self.menuBar().addMenu(T["case"])
        edit = self.menuBar().addMenu(T["edit"])
        help_menu = self.menuBar().addMenu(T["help"])
        def add(menu, key, action, shortcut=None):
            entry = QAction(T[key], self)
            if shortcut:
                entry.setShortcut(shortcut)
            entry.triggered.connect(action)
            menu.addAction(entry)
            return entry

        add(case, "new", self.new_case, QKeySequence.StandardKey.New)
        add(case, "open", self.open_case, QKeySequence.StandardKey.Open)
        add(case, "save", self.save_case, QKeySequence.StandardKey.Save)
        case.addAction("Falleigenschaften…", self.edit_case_properties)
        case.addAction("Fall schliessen", self.close_case)
        add(case, "add", self.add_from_menu)
        case.addSeparator()
        add(case, "import_package", self.import_package)
        add(case, "verify_package", self.verify_package)
        add(case, "verify_case", self.verify_case)
        case.addSeparator()
        add(case, "close", self.close, QKeySequence.StandardKey.Quit)
        add(edit, "undo", lambda: self.replay(False), QKeySequence.StandardKey.Undo)
        add(edit, "redo", lambda: self.replay(True), QKeySequence.StandardKey.Redo)
        edit.addAction("History…", self.open_history)
        edit.addAction("Hintergrundaufträge abbrechen", self.cancel_background)
        add(edit, "settings", self.edit_settings)
        add(help_menu, "help", lambda: QMessageBox.information(self, T["help"], T["help_text"]), QKeySequence.StandardKey.HelpContents)

    def add_from_menu(self):
        if not self.require_case():
            return
        roles = [label("role", key) for key in ROLES]
        chosen, ok = QInputDialog.getItem(self, T["add"], T["choose_material"], roles, 0, False)
        if ok:
            self.select_files(ROLES[roles.index(chosen)])

    def dialog_paths(self, title, filter_key=None, *, multiple=False, directory=False, save=False, default=None):
        dialog = QFileDialog(self, T[title])
        dialog.setOption(QFileDialog.Option.DontUseNativeDialog)
        dialog.setLabelText(QFileDialog.DialogLabel.FileName, T["source"])
        dialog.setLabelText(QFileDialog.DialogLabel.Accept, T["save"] if save else T[title])
        dialog.setLabelText(QFileDialog.DialogLabel.Reject, T["cancel"])
        if directory:
            dialog.setFileMode(QFileDialog.FileMode.Directory)
            dialog.setOption(QFileDialog.Option.ShowDirsOnly)
        elif save:
            dialog.setFileMode(QFileDialog.FileMode.AnyFile)
        else:
            dialog.setFileMode(QFileDialog.FileMode.ExistingFiles if multiple else QFileDialog.FileMode.ExistingFile)
        if save:
            dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
            dialog.setLabelText(QFileDialog.DialogLabel.Accept, T[title])
        if filter_key:
            dialog.setNameFilter(T[filter_key])
        if default:
            dialog.selectFile(default)
            dialog.setDefaultSuffix(Path(default).suffix[1:])
        if dialog.exec():
            return [Path(path) for path in dialog.selectedFiles()]
        return []

    def require_case(self):
        if not self.case:
            self.message(T["case_missing"])
        return self.case is not None

    def message(self, text):
        self.statusBar().showMessage(text, 10000)

    def set_save_state(self, state):
        self.status.setText(T[state])

    def save_error(self, error):
        self.set_save_state("save_failed")
        self.handle_error(error)

    def handle_error(self, error, pane=None):
        explanation = str(error)
        if isinstance(error, BrokenProcessPool):
            message = T["native_failed"]
        elif isinstance(error, (ValueError, RuntimeError)) and "\n" not in explanation and explanation.startswith(
            ("Die ", "Das ", "Der ", "Eine ", "Ein ", "Kein", "Ungül", "Zu ", "Mehrere",
             "Schreib", "Unbekannt", "Datei", "Nur ", "Bitte", "«", "Dieser", "Bereich", "Modell"),
        ):
            message = explanation
        else:
            message = T["job_error"].format(kind=type(error).__name__)
        self.message(message)
        if pane:
            pane.notification = message
            pane.info.setText(message)

    def run_job(self, function, args, *, done, key=None, native=False, failure=None, failure_pane=None):
        case, epoch = self.case, self._job_epoch
        def finish(result):
            if self.case is case and self._job_epoch == epoch:
                try:
                    done(result)
                except APP_ERRORS as error:
                    fail(error)

        def fail(error):
            if self.case is case and self._job_epoch == epoch:
                if failure:
                    failure(error)
                else:
                    self.handle_error(error, failure_pane)

        self.jobs.run(function, args, done=finish, failed=fail, native=native,
                      key=(epoch, key) if key is not None else None)

    def activity(self, count):
        self.background.setText(T["busy"].format(count=count) if count else T["idle"])
        if not count and self._closing_requested:
            QTimer.singleShot(0, self.close)

    def may_switch(self):
        return self.flush_pending()

    def new_case(self):
        if not self.may_switch():
            return
        paths = self.dialog_paths("empty_directory", directory=True)
        if not paths:
            return
        properties = self.case_properties({})
        if properties:
            self.new_case_at(paths[0], **properties)

    def case_properties(self, previous):
        dialog = QDialog(self)
        dialog.setObjectName("case_properties")
        dialog.setWindowTitle("Falleigenschaften")
        dialog.resize(570, 390)
        form = QFormLayout(dialog)
        entries = {}
        for key, title in (("number", "Fallnummer"), ("examiner", "Sachbearbeiter"),
                           ("assignment", "Auftrag"), ("question", "Fragestellung")):
            value = previous.get(key, "")
            widget = QLineEdit(value) if key in {"number", "examiner"} else make_text(value, 90)
            widget.setObjectName("properties_" + key)
            entries[key] = widget
            form.addRow(title, widget)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        confirm = buttons.button(QDialogButtonBox.StandardButton.Ok)
        confirm.setEnabled(bool(entries["number"].text().strip()))
        entries["number"].textChanged.connect(lambda value: confirm.setEnabled(bool(value.strip())))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec():
            return {key: item.text() if isinstance(item, QLineEdit) else item.toPlainText()
                    for key, item in entries.items()}
        return None

    def edit_case_properties(self):
        if self.require_case() and self.flush_pending():
            changed = self.case_properties(self.case.data)
            if changed:
                try:
                    self.case.update_case(action="case_properties", **changed)
                    self.refresh_case()
                except APP_ERRORS as error:
                    self.save_error(error)

    def new_case_at(self, folder, number, examiner, *, catalog=None, assignment="", question=""):
        if not self.may_switch():
            return False
        try:
            catalog_path = str(self.settings.value("catalog_path", ""))
            selected_catalog = catalog if catalog else load_catalog(Path(catalog_path)) if catalog_path else None
            case = CaseStore.create(Path(folder), number, examiner, selected_catalog, assignment=assignment, question=question)
            self.attach_case(case)
            return True
        except APP_ERRORS as error:
            self.handle_error(error)
            return False

    def open_case(self):
        if self.may_switch():
            paths = self.dialog_paths("case_directory", directory=True)
            if paths:
                self.open_case_at(paths[0])

    def open_case_at(self, root):
        if not self.may_switch():
            return False
        try:
            if self.case and self.case.root == Path(root).resolve():
                return True
            self.attach_case(CaseStore.open(Path(root)))
            return True
        except APP_ERRORS as error:
            self.handle_error(error)
            return False

    def attach_case(self, case):
        self.invalidate_workspace()
        if self.case:
            self.case.close()
        self.case = case
        self.findings_page.reference_revealed = False
        self.report_page.display_report(None)
        for pane in self.panes.values():
            pane.notification = None
            pane.material_id = pane.frame_id = pane.face_id = None
            pane.thumbnails.clear()
            if case is None:
                pane.source.clear()
                pane.frames.clear()
                pane.video_panel.hide()
                pane.viewer.show_message(T["drop"])
        self.refresh_case()
        self.tabs.setCurrentIndex(0)

    def close_case(self):
        if self.case and self.may_switch():
            self.attach_case(None)

    def invalidate_workspace(self):
        self._job_epoch += 1
        self.jobs.cancel_pending()
        self.editing = False
        self.leave_detail(redraw=False)
        self._tree_key = None
        self._pair_keys.clear()
        self._pair_bookmarks.clear()
        self._last_view.clear()
        for pane in self.panes.values():
            pane.import_waiting.clear()
            pane.importing = False
            pane.localizing = pane.analysing = None
            pane.region_tokens.clear()
            pane.stop_video()
            pane.seek_timer.stop()
            pane.view_timer.stop()
            pane.render_timer.stop()
            pane.viewer._navigation_timer.stop()
        for pane in self.findings_page.panes.values():
            pane.picture._navigation_timer.stop()

    def cancel_background(self):
        if not self.require_case() or not self.jobs.active:
            return
        records = []
        for pane in self.panes.values():
            for group, field, identifier in (("frames", "localization", pane.localizing),
                                             ("faces", "processing", pane.analysing)):
                record = self.case.data[group].get(identifier)
                if record:
                    records.append((group, {**record, field: "cancelled"}))
        self.case.batch(records, action="cancel_processing")
        self.invalidate_workspace()
        self.refresh_case()
        self.message("Ausstehende Aufträge wurden abgebrochen. Laufende Ergebnisse werden verworfen.")

    def refresh_case(self):
        self._swapping = True
        try:
            data = self.case.data if self.case else {}
            title = data.get("number") or T["no_case"]
            self.case_title.setText(title)
            self.setWindowTitle(title)
            session = self.active_session()
            self.session_badge.setText(
                f"{label('session_kind', session['kind'])} · {session['examiner']}" if session else T["no_case"],
            )
            catalog = data.get("catalog", self._catalog)
            for pane in self.panes.values():
                previous = data.get("settings", {}).get("selected_regions", {}).get(pane.role, pane.region.currentData())
                with QSignalBlocker(pane.region):
                    pane.region.clear()
                    for region in catalog["regions"]:
                        pane.region.addItem(region["label"], region["id"])
                    pane.region.setCurrentIndex(max(0, pane.region.findData(previous)))
            self.refresh_sources(force=True)
            self.refresh_tree()
            selection = data.get("settings", {}).get("selected_node")
            if selection:
                self.mark_tree(tuple(selection))
            self.refresh_synchronization()
            self.refresh_alignment_guides()
            self.set_editing(False)
            self.findings_page.populate(catalog)
            self.comparison_page.refresh()
            self.report_page.show_reports()
            self.set_save_state("saved" if self.case else "no_case")
        finally:
            self._swapping = False

    def flush_pending(self):
        states = (self.findings_page.flush(), self.comparison_page.flush())
        return all(states)

    def save_case(self):
        if self.require_case() and self.flush_pending():
            self.set_save_state("saved")

    def replay(self, redo):
        if self.require_case() and self.flush_pending():
            try:
                if (self.case.redo if redo else self.case.undo)():
                    self.invalidate_workspace()
                    self.refresh_case()
            except APP_ERRORS as error:
                self.handle_error(error)

    def open_history(self):
        if not self.require_case() or not self.flush_pending():
            return
        dialog = HistoryDialog(self)
        if dialog.exec() and dialog.revision() is not None:
            self.return_to_history(dialog.revision())

    def return_to_history(self, revision):
        case = self.case
        active = history_index(case.data["events"])[0]
        if history_index(case.snapshot_at(revision)["events"])[0] == active:
            return False
        warning = QMessageBox(QMessageBox.Icon.Warning, "Zum Arbeitsschritt zurückkehren",
                              "Zum ausgewählten Arbeitsschritt zurückkehren? Die danach ausgeführten Schritte "
                              "werden aus dem aktiven Verlauf entfernt. Sie bleiben zur Dokumentation erhalten "
                              "und werden in der History grau angezeigt. Weitere Bearbeitungen beginnen beim ausgewählten Zustand.",
                              parent=self)
        confirm = warning.addButton("Zurückspringen", QMessageBox.ButtonRole.AcceptRole)
        warning.addButton("Abbrechen", QMessageBox.ButtonRole.RejectRole)
        warning.exec()
        if warning.clickedButton() is not confirm:
            return False
        try:
            if case.jump(revision):
                self.invalidate_workspace()
                self.refresh_case()
                return True
        except APP_ERRORS as error:
            self.handle_error(error)
        return False

    def change_settings(self, category, key, value):
        settings = deepcopy(self.case.data["settings"])
        if key is None:
            settings[category] = value
        else:
            settings.setdefault(category, {})[key] = value
        if settings != self.case.data["settings"]:
            self.case.update_case(settings=settings)

    def edit_settings(self):
        self.flush_pending()
        dialog = QDialog(self)
        dialog.setWindowTitle(T["settings"])
        layout = QFormLayout(dialog)
        blind = QCheckBox(T["blind_reference"])
        blind.setEnabled(bool(self.case))
        blind.setChecked(bool(self.case and self.case.data["settings"].get("blind_reference")))
        model_dir = QLineEdit(str(self.model_directory))
        catalog = QLineEdit(str(self.settings.value("catalog_path", "")))
        layout.addRow(T["settings_model"], model_dir)
        layout.addRow(T["catalog"], catalog)
        layout.addRow(blind)
        widget = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        widget.accepted.connect(dialog.accept)
        widget.rejected.connect(dialog.reject)
        layout.addRow(widget)
        if dialog.exec():
            try:
                if catalog.text():
                    load_catalog(Path(catalog.text()))
                self.model_directory = Path(model_dir.text()).resolve()
                self.settings.setValue("model_directory", str(self.model_directory))
                self.settings.setValue("catalog_path", catalog.text())
                if self.case:
                    self.change_settings("blind_reference", None, blind.isChecked())
                    self.findings_page.reference_revealed = False
                    self.refresh_findings()
            except APP_ERRORS as error:
                self.handle_error(error)

    def path(self, asset_id):
        asset = self.case.data["assets"].get(asset_id) if self.case and asset_id else None
        return safe_path(self.case.root, asset["path"]) if asset and not asset.get("omitted") else None

    def region(self, region_id):
        data = self.case.data["catalog"] if self.case else self._catalog
        return next((item for item in data["regions"] if item["id"] == region_id), None)

    def refresh_findings(self):
        if not self._swapping:
            self.findings_page.refresh()
            self.comparison_page.reload_if_current()

    def finding_history(self, role, region_id):
        if not self.case:
            return []
        session = self.active_session()["id"]
        return sorted((item for item in self.case.data["findings"].values()
                       if item["role"] == role and item["region_id"] == region_id and item["session_id"] == session),
                      key=lambda entry: entry.get("revision", 0), reverse=True)

    def finding_for_compare(self, role, region_id):
        history = self.finding_history(role, region_id)
        pane = self.panes[role]
        data = self.case.data
        selected = data["settings"].get("primary_evidence", {}).get(f"{role}:{region_id}")
        active = data["regions"].get(selected) or active_region(data, pane.frame_id, region_id, pane.face_id)
        current = next((item for item in history if active and item["region_version_id"] == active["id"]), None)
        return current or (history[0] if history else None)

    def active_session(self):
        if not self.case:
            return None
        return self.case.data["sessions"].get(self.case.data["active_session_id"])

    def complete_session(self):
        if not self.require_case() or not self.flush_pending():
            return
        session = self.active_session()
        own = [row for row in self.case.data["findings"].values() if row["session_id"] == session["id"] and row["status"] == "reviewed"]
        conclusion = session["conclusion"]
        if not own or not conclusion.get("text", "").strip() or not conclusion.get("reasoning", "").strip():
            self.message(T["review_needed"])
            return
        self.case.put("sessions", dict(session, status="complete", completed_at=now(), conclusion_review_required=False),
                      "complete_session")
        self.refresh_case()

    def begin_review(self):
        if not self.require_case() or not self.flush_pending() or self.jobs.active:
            return
        primary = self.active_session()
        if primary["kind"] != "primary" or primary["status"] != "complete":
            return
        examiner, ok = QInputDialog.getText(self, T["review_start"], T["reviewer"])
        if ok and examiner.strip() and examiner.strip().casefold() != primary["examiner"].strip().casefold():
            session = self.case.put("sessions", {"id": new_id(), "kind": "review", "examiner": examiner,
                                                 "status": "draft", "conclusion": {}}, "begin_review")
            self.case.update_case(active_session_id=session["id"])
            self.findings_page.reference_revealed = False
            self.refresh_case()
            self.tabs.setCurrentIndex(1)
        elif ok:
            self.message(T["different_reviewer"])

    def show_primary(self):
        active = self.active_session()
        if not active or active["kind"] != "review" or active["status"] != "complete":
            return
        data = self.case.data
        primary = next(item for item in data["sessions"].values() if item["kind"] == "primary")
        text = []
        for row in data["findings"].values():
            if row["session_id"] != primary["id"]:
                continue
            text.extend([f"{label('image_role', row['role'])} · {self.region(row['region_id'])['label']}", row["observations"], row["limitations"]])
            from .ui_findings import answer_text
            text.extend(f"{question['label']} · {answer_text(row['answers'].get(question['id']), question)}"
                        for question in self.region(row["region_id"])["questions"])
        text.extend([T["conclusion"], primary["conclusion"].get("text", ""), primary["conclusion"].get("reasoning", "")])
        dialog = QDialog(self)
        dialog.setWindowTitle(T["review_previous"])
        dialog.resize(730, 490)
        layout = QVBoxLayout(dialog)
        content = make_text("\n".join(text))
        content.setReadOnly(True)
        content.setMaximumHeight(16_000)
        layout.addWidget(content)
        layout.addWidget(button("close", dialog.accept))
        dialog.exec()

    def show_context(self, role, context):
        if not context or not self.flush_pending():
            return
        frame = context["frame"]
        pane = self.panes[role]
        with QSignalBlocker(pane.source):
            pane.source.setCurrentIndex(pane.source.findData(frame["material_id"]))
        pane.material_id = frame["material_id"]
        self.change_frame(pane, frame["id"], restore=True)
        region = context["region"]
        pane.face_id = region.get("face_id")
        pane.region.setCurrentIndex(pane.region.findData(region["region_id"]))
        self.prepare_region_changed(pane)
        pane.versions.setCurrentIndex(pane.versions.findData(region["id"]))
        self.tabs.setCurrentIndex(0)

    def can_view_reports(self):
        session = self.active_session()
        return bool(session and (session["kind"] != "review" or session["status"] == "complete"))

    def report_status(self, report):
        key = report["status"] if reporting.report_is_current(report, self.case.data) else "superseded"
        return label("report_status", key)

    def request_report(self, kind, *, target=None):
        if not self.require_case() or not self.flush_pending() or not self.can_view_reports():
            return
        include = self.report_page.videos.isChecked()
        if kind != "preview" and target is None:
            choices = {
                "pdf": ("pdf_export", "pdf_file", False, True, "bericht.pdf"),
                "data": ("empty_directory", None, True, False, None),
                "package": ("package_export", "packages", False, True, "untersuchung.zip"),
            }
            action, filter_key, directory, save, filename = choices[kind]
            result = self.dialog_paths(action, filter_key, directory=directory, save=save, default=filename)
            if not result:
                return
            target = result[0]
        root, snapshot = self.case.root, self.case.snapshot()
        if kind in ("preview", "pdf"):
            def registered(result):
                asset, report = result
                self.case.batch([("assets", asset), ("reports", report)], action="create_report")
                self.report_page.show_reports()
                self.report_page.reports.setCurrentIndex(self.report_page.reports.findData(report["id"]))
                self.report_page.display_report(report["id"])
            self.run_job(create_report, (root, snapshot, target), done=registered)
        else:
            def exported(metadata):
                self.case.audit("export", metadata)
                self.message(f"{T[kind + '_export']} · {metadata['filename']}")
            self.run_job(export_frozen, (kind, root, snapshot, target, include), done=exported)

    def import_package(self):
        if not self.may_switch():
            return
        files = self.dialog_paths("import_package", "all_files")
        if files:
            folders = self.dialog_paths("empty_directory", directory=True)
            if folders:
                self.import_at(files[0], folders[0])

    def import_at(self, source, target):
        if not self.may_switch():
            return
        def restored(snapshot):
            self.attach_case(CaseStore.restore(target, snapshot))
            self.message(T["import_complete"])
        self.run_job(reporting.import_package, (Path(source), Path(target)), done=restored)

    def verify_package(self):
        files = self.dialog_paths("verify_package", "all_files")
        if files:
            self.run_job(reporting.verify_package, (files[0],), done=lambda _: self.message(T["verified"]))

    def verify_case(self):
        if self.require_case():
            self.run_job(verify_assets, (self.case.root, historical_assets(self.case.snapshot())),
                         done=lambda issues: QMessageBox.warning(self, T["verify_case"], "\n".join(issues))
                         if issues else self.message(T["verified"]))

    def tab_changed(self, index):
        self.flush_pending()
        if index != 0:
            self.set_editing(False)
        if index == 1:
            self.findings_page.refresh()
        elif index == 2:
            self.comparison_page.refresh()
        elif index == 3:
            self.report_page.show_reports()

    def closeEvent(self, event):
        if not self.flush_pending():
            event.ignore()
            return
        for pane in self.panes.values():
            pane.stop_video()
            pane.seek_timer.stop()
            pane.render_timer.stop()
        if self.jobs.active:
            self._closing_requested = True
            self.message(T["work_remains"])
            event.ignore()
            return
        self.report_page.display_report(None)
        self.jobs.close()
        if self.case:
            self.case.close()
            self.case = None
        event.accept()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="gesichtsbildvergleich", description=TITLE)
    parser.add_argument("--fall", type=Path, help=T["case_directory"])
    parser.add_argument("--modelle", "--model-dir", type=Path, help=T["settings_model"])
    args = parser.parse_args(argv)
    qt_environment()
    app = QApplication([sys.argv[0]])
    app.setApplicationName(TITLE)
    app.setOrganizationName("FacialImageComparator")
    localize(app)
    window = MainWindow(model_directory=args.modelle)
    if args.fall:
        window.open_case_at(args.fall)
    window.show()
    return app.exec()
