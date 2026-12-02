"""Bedienelemente zur Vorbereitung von Spuren- und Referenzmaterial."""

from collections import deque

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QGridLayout, QHBoxLayout, QLabel, QMenu,
    QPushButton, QSlider, QToolButton, QVBoxLayout, QWidget,
)

from .ui_text import T
from .ui_view import ImageView
from .terms import swiss_locale


def button(key, action):
    widget = QPushButton(T[key])
    widget.clicked.connect(action)
    return widget


def field_label(text):
    label = QLabel(text)
    label.setWordWrap(True)
    return label


def bar(layout, *widgets):
    row = QHBoxLayout()
    for widget in widgets:
        row.addWidget(widget)
    row.addStretch()
    layout.addLayout(row)
    return row


class MaterialPane(QWidget):
    def __init__(self, window, role):
        super().__init__()
        self.window = window
        self.role = role
        self.material_id = self.frame_id = self.face_id = None
        self.preview = None
        self.detail_return = None
        self.detail_picture = None
        self.metadata = {}
        self.adjustments = {}
        self.rectangles = []
        self.draw_action = None
        self.region_tokens = {}
        self.import_waiting = deque()
        self.importing = False
        self.thumbnails = {}
        self.original_mode = False
        self.seek_serial = 0
        self.paint_serial = 0
        self.native_token = 0
        self.localizing = self.analysing = None

        layout = QVBoxLayout(self)
        heading = self.heading = QLabel(T["role_" + role])
        heading.setProperty("heading", True)
        heading.setAccessibleName(T["role_" + role])
        heading.setObjectName(role + "_heading")
        self.source = QComboBox()
        self.source.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.source.setMinimumContentsLength(14)
        self.source.setAccessibleName(T["choose_source"])
        self.source.setObjectName(role + "_source")
        self.source.setIconSize(QSize(44, 28))
        self.source.currentIndexChanged.connect(lambda: window.change_material(self, self.source.currentData()))
        self.frames = QComboBox()
        self.frames.setAccessibleName(T["choose_frame"])
        self.frames.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.frames.setMinimumContentsLength(12)
        self.frames.setIconSize(QSize(44, 28))
        self.frames.currentIndexChanged.connect(lambda: window.change_frame(self, self.frames.currentData()))
        bar(layout, heading, button("add", lambda: window.select_files(role)))
        sources = QHBoxLayout()
        sources.addWidget(self.source, 1)
        sources.addWidget(self.frames, 1)
        layout.addLayout(sources)

        self.viewer = ImageView(accept_files=True)
        self.viewer.setAccessibleName(T["role_" + role])
        self.viewer.setObjectName(role + "_viewer")
        self.viewer.files_dropped.connect(lambda paths: window.add_files(role, paths))
        self.viewer.selected.connect(lambda value: window.choose_overlay(self, value))
        self.viewer.rectangle.connect(lambda rect: window.rectangle_drawn(self, rect))
        self.viewer.polygon.connect(lambda points: window.save_mask(self, points))
        layout.addWidget(self.viewer, 1)
        self.info = field_label(T["drop"])
        self.info.setObjectName(role + "_info")
        self.info.setMinimumHeight(28)
        layout.insertWidget(2, self.info)

        self.video_panel = QWidget()
        video_layout = QVBoxLayout(self.video_panel)
        video_layout.setContentsMargins(0, 0, 0, 0)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setAccessibleName(T["position"])
        self.slider.setRange(0, 0)
        self.slider.valueChanged.connect(self._slider_moved)
        video_layout.addWidget(self.slider)
        self.play_timer = QTimer(self, interval=90)
        self.play_timer.timeout.connect(lambda: window.seek_video(self, direction=1))
        self.play = button("play", self._toggle_play)
        self.video_info = field_label(T["time_unknown"])
        bar(video_layout, self.play, button("previous_frame", lambda: window.seek_video(self, direction=-1)),
            button("next_frame", lambda: window.seek_video(self, direction=1)))
        bar(video_layout, button("capture", lambda: window.capture_preview(self)), self.video_info)
        layout.insertWidget(3, self.video_panel)
        self.video_panel.hide()

        self.region = QComboBox(self)
        self.region.hide()
        self.region.setAccessibleName(T["region"])
        self.region.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.region.setMinimumContentsLength(18)
        self.region.currentIndexChanged.connect(lambda: window.prepare_region_changed(self))
        self.versions = QComboBox(self)
        self.versions.hide()
        self.versions.setAccessibleName(T["region_version"])
        self.versions.currentIndexChanged.connect(lambda: window.render_material(self))
        self.versions.setMinimumContentsLength(8)
        self.tools = QToolButton(self)
        self.tools.hide()
        self.tools.setText(T["edit"])
        self.tools.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.tools)
        for key, action in (
            ("manual_face", lambda: window.start_rectangle(self, "face")),
            ("manual_region", lambda: window.start_rectangle(self, "region")),
            ("replace_rect", lambda: window.start_rectangle(self, "edit")),
            ("delete_rect", lambda: window.revise_region(self, deleted=True)),
            ("no_crop", lambda: window.add_region(self, None)),
            ("confirm_region", lambda: window.revise_region(self, method="manual", determination="confirmed")),
            ("side_assignment", lambda: window.set_side(self)),
            ("draw_mask", lambda: window.start_polygon(self)),
            ("annotation_add", lambda: window.annotate(self)),
            ("locate", lambda: window.locate_frame(self, self.frame_id)),
            ("analyse", lambda: window.infer_face(self, self.face_id)),
        ):
            menu.addAction(T[key], action)
        menu.addAction("Ausrichtungspunkte festlegen…", lambda: window.select_alignment(self))
        menu.addSeparator()
        menu.addAction(T["fit"], self.viewer.fit)
        menu.addAction(T["actual"], self.viewer.actual)
        menu.addAction(T["original"], self.show_original)
        menu.addAction(T["edited"], self.show_edited)
        menu.addAction(T["reset"], self.reset_view)
        self.tools.setMenu(menu)
        self.viewer.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.viewer.customContextMenuRequested.connect(lambda point: menu.exec(self.viewer.viewport().mapToGlobal(point)))
        overlays = menu.addMenu("Überlagerungen")
        self.overlays = {}
        for key in ("rectangles", "mask", "landmarks", "annotations"):
            widget = overlays.addAction(T[key])
            widget.setCheckable(True)
            widget.setChecked(key in {"rectangles", "annotations"})
            widget.toggled.connect(lambda: window.render_material(self))
            self.overlays[key] = widget

        controls = QGridLayout()
        self.sliders = {}
        self.values = {}
        self._loading_adjustments = False
        locale = swiss_locale()
        for i, (key, low, high, default) in enumerate((
            ("brightness", -100, 100, 0), ("contrast", -100, 100, 0),
            ("gamma", 20, 500, 100), ("rotation", -180, 180, 0),
            ("saturation", -100, 100, 0),
        )):
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setObjectName(role + "_" + key)
            slider.setRange(low, high)
            slider.setValue(default)
            label = QLabel(T[key])
            label.setBuddy(slider)
            slider.setAccessibleName(T[key])
            value = QLabel(locale.toString(default / 100, "f", 2) if key == "gamma" else locale.toString(default))

            def changed(v, name=key, indicator=value):
                indicator.setText(locale.toString(v / 100, "f", 2) if name == "gamma" else locale.toString(v))
                self.update_adjustments()

            slider.valueChanged.connect(changed)
            slider.sliderPressed.connect(lambda: self.view_timer.stop())
            slider.sliderReleased.connect(lambda: self.view_timer.start())
            self.sliders[key] = slider
            self.values[key] = value
            controls.addWidget(label, i // 2, (i % 2) * 3)
            controls.addWidget(slider, i // 2, (i % 2) * 3 + 1)
            controls.addWidget(value, i // 2, (i % 2) * 3 + 2)
        layout.addLayout(controls)
        self.grayscale = menu.addAction(T["grayscale"])
        self.mirror = menu.addAction(T["mirror"])
        for checkbox in (self.grayscale, self.mirror):
            checkbox.setCheckable(True)
            checkbox.toggled.connect(self.update_adjustments)
        menu.addAction(T["save_view"], lambda: window.commit_view(self))
        self.view_timer = QTimer(self, singleShot=True, interval=380)
        self.view_timer.timeout.connect(lambda: window.commit_view(self))
        self.render_timer = QTimer(self, singleShot=True, interval=45)
        self.render_timer.timeout.connect(lambda: window.render_material(self))
        self.seek_timer = QTimer(self, singleShot=True, interval=45)
        self.seek_timer.timeout.connect(lambda: window.seek_video(self, seconds=self.slider.value() / 1000))

    def _slider_moved(self):
        self.stop_video()
        self.seek_timer.start()

    def _toggle_play(self):
        if self.play_timer.isActive():
            self.stop_video()
        else:
            self.play.setText(T["pause"])
            self.play_timer.start()

    def stop_video(self):
        self.play_timer.stop()
        self.play.setText(T["play"])

    def set_timeline(self, seconds, duration=None):
        blocker = QSignalBlocker(self.slider)
        if duration is not None:
            self.slider.setMaximum(min(int(duration * 1000), 2_147_483_647))
        if seconds is not None:
            self.slider.setValue(min(int(max(seconds, 0) * 1000), self.slider.maximum()))
            formatted = swiss_locale().toString(float(seconds), "f", 3)
            self.video_info.setText(T["duration"].format(seconds=formatted))
        del blocker

    def show_original(self):
        self.original_mode = True
        self.window.render_material(self)

    def show_edited(self):
        self.original_mode = False
        self.window.render_material(self)

    def update_adjustments(self):
        self.original_mode = False
        self.adjustments = {key: slider.value() for key, slider in self.sliders.items()}
        self.adjustments["gamma"] /= 100
        self.adjustments["grayscale"] = self.grayscale.isChecked()
        self.adjustments["mirror"] = self.mirror.isChecked()
        self.render_timer.start()
        if not self._loading_adjustments and not any(slider.isSliderDown() for slider in self.sliders.values()):
            self.view_timer.start()

    def reset_adjustments(self, values=None):
        values = values or {}
        self._loading_adjustments = True
        try:
            for key, slider in self.sliders.items():
                value = int(round(values.get(key, 1) * 100)) if key == "gamma" else int(values.get(key, 0))
                slider.setValue(value)
            self.grayscale.setChecked(bool(values.get("grayscale", False)))
            self.mirror.setChecked(bool(values.get("mirror", False)))
            self.update_adjustments()
        finally:
            self._loading_adjustments = False

    def reset_view(self):
        self.reset_adjustments()
        self.view_timer.start()
