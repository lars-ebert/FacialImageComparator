"""Gemeinsame Bildnavigation und Regionsbaum."""

from copy import deepcopy
from functools import partial
from math import dist

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QHBoxLayout, QInputDialog, QLabel, QMenu, QSplitter, QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .alignment import common_reference, eye_angle
from .ui_material import ROLES, active_region, region_identity, render_crop_picture

NODE = Qt.ItemDataRole.UserRole


class Workspace:
    def setup_workspace(self):
        self.editing = False
        self.edit_role = "trace"
        self.loupe_role = None
        self._detail_serial = 0
        self._last_view = {}
        self._pair_keys = {}
        self._tree_key = None
        self._tree_stamp = None
        self.synchronizers = []

        page = QWidget()
        layout = QVBoxLayout(page)
        commands = QHBoxLayout()
        self.edit_toggle = self.make_toggle("Bearbeiten", "edit_images", self.set_editing)
        commands.addWidget(self.edit_toggle)
        commands.addWidget(self.make_synchronizer())
        self.tree_toggle = self.make_toggle("Regionsbaum", "toggle_regions", lambda value: self.tree.setVisible(value))
        commands.addWidget(self.tree_toggle)
        self.alignment_status = QLabel()
        commands.addWidget(self.alignment_status, 1)
        layout.addLayout(commands)

        self.tree = QTreeWidget()
        self.tree_toggle.setChecked(True)
        self.tree.setObjectName("region_tree")
        self.tree.setHeaderHidden(True)
        self.tree.setMinimumWidth(160)
        self.tree.itemClicked.connect(self.tree_clicked)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.tree_menu)
        self.workspace_split = QSplitter()
        self.workspace_split.addWidget(self.tree)
        for pane in self.panes.values():
            self.workspace_split.addWidget(pane)
            pane.viewer.gesture.connect(partial(self.show_detail, pane))
            pane.viewer.edit_exit.connect(lambda: self.set_editing(False))
            pane.viewer.alignment.connect(partial(self.save_alignment, pane))
        self.workspace_split.setStretchFactor(1, 1)
        self.workspace_split.setStretchFactor(2, 1)
        self.workspace_split.setSizes([215, 560, 560])
        layout.addWidget(self.workspace_split, 1)
        return page

    def connect_image_pairs(self):
        self.image_pairs = {
            "preparation": {key: pane.viewer for key, pane in self.panes.items()},
            "findings": {key: pane.picture for key, pane in self.findings_page.panes.items()},
        }
        for page, views in self.image_pairs.items():
            for role, view in views.items():
                view.navigation.connect(partial(self.navigate_pair, page, role))
                view.navigation_done.connect(partial(self.store_navigation, page, role))
                view.picture_changed.connect(partial(self.configure_pair, page))
                view.activated.connect(partial(self._last_view.__setitem__, page, role))

    def make_toggle(self, title, name, action):
        button = QToolButton()
        button.setCheckable(True)
        button.setText(title)
        button.setObjectName(name)
        button.toggled.connect(action)
        return button

    def make_synchronizer(self):
        button = self.make_toggle("Synchronisieren", "synchronize_images", self.change_synchronization)
        self.synchronizers.append(button)
        return button

    def refresh_synchronization(self):
        enabled = bool(self.case and self.case.data["settings"].get("synchronized"))
        for button in self.synchronizers:
            with QSignalBlocker(button):
                button.setChecked(enabled)
                button.setEnabled(self.case is not None)

    def change_synchronization(self, enabled):
        if not self.case or self._swapping:
            return
        page = "findings" if self.tabs.currentIndex() == 1 else "preparation"
        role = self._last_view.get(page, "trace")
        settings = deepcopy(self.case.data["settings"])
        settings["synchronized"] = enabled
        self.case.update_case(settings=settings, action="synchronization")
        self.refresh_synchronization()
        if enabled:
            self.navigate_pair(page, role)

    def view_context(self, page, role):
        if not self.case:
            return None, None
        if page == "preparation":
            pane = self.panes[role]
            return pane.frame_id, pane.face_id
        context = self.findings_page.panes[role].context or {}
        return (context.get("frame") or {}).get("id"), (context.get("region") or {}).get("face_id")

    def configure_pair(self, page, *, force=False):
        if not getattr(self, "image_pairs", None) or (page == "preparation" and self.loupe_role):
            return
        views = self.image_pairs[page]
        contexts = [self.view_context(page, role) for role in ROLES]
        data = self.case.data if self.case else {}
        points = [data.get("faces", {}).get(face, {}).get("alignment") for _, face in contexts]
        available = [view._image is not None and not view._image.isNull() for view in views.values()]
        reference = common_reference(*points) if all(available) else None
        stamp = (contexts, points, available, tuple((view._image_rect, view._transform) for view in views.values()))
        changed = self._pair_keys.get(page) != stamp
        self._pair_keys[page] = stamp
        for index, view in enumerate(views.values()):
            if reference and page == "findings":
                _, length = reference[1][index]
                inverse, _ = view._transform.inverted()
                point = inverse.map(view._image_rect.center())
                view.set_reference((point.x(), point.y()), length)
            else:
                view.set_reference(*(reference[1][index] if reference else ()))
        if page == "preparation":
            self.alignment_status.setText(
                "Massstab Auge–Kinn" if reference and reference[0] == "chin" else
                "Massstab Augenabstand" if reference else "Relative Navigation · Bezugspunkte fehlen")
        if not changed and not force:
            return
        saved = data.get("settings", {}).get("navigation", {}).get(page, {})
        zoom = min((view.bookmark() or {}).get("zoom", float("inf")) for view in views.values())
        if reference and page == "findings":
            zoom = min(0.9 * view.viewport().devicePixelRatioF() * length * min(
                view.viewport().width() / view._image_rect.width(),
                view.viewport().height() / view._image_rect.height())
                for view, (_, length) in zip(views.values(), reference[1]))
        for role, view in views.items():
            frame, face = self.view_context(page, role)
            entry = saved.get(role, {})
            if frame and entry.get("frame") == frame and entry.get("face") == face:
                view.apply_bookmark(entry)
            elif reference:
                view.apply_bookmark({"x": 0, "y": 0, "zoom": zoom})
        if self.case and data["settings"].get("synchronized"):
            self.navigate_pair(page, self._last_view.get(page, "trace"))

    def navigate_pair(self, page, role):
        self._last_view[page] = role
        if not self.case or self.loupe_role or not self.case.data["settings"].get("synchronized"):
            return
        other = "reference" if role == "trace" else "trace"
        views = self.image_pairs[page]
        if page == "findings" and self.findings_page.panes[other].isHidden():
            return
        views[other].apply_bookmark(views[role].bookmark())

    def store_navigation(self, page, role):
        if not self.case or self._swapping or self.loupe_role:
            return
        settings = deepcopy(self.case.data["settings"])
        stored = settings.setdefault("navigation", {}).setdefault(page, {})
        roles = ROLES if settings.get("synchronized") else (role,)
        for key in roles:
            frame, face = self.view_context(page, key)
            bookmark = self.image_pairs[page][key].bookmark()
            if frame and bookmark:
                stored[key] = {**bookmark, "frame": frame, "face": face}
        self.case.update_case(settings=settings, action="navigation")

    def refresh_tree(self, *, force=False):
        data = self.case.data if self.case else {}
        stamp = (id(self.case), data.get("revision"))
        if stamp == self._tree_stamp and not force:
            return
        self._tree_stamp = stamp
        expanded = set()
        for key, item in getattr(self, "_nodes", {}).items():
            if item.isExpanded():
                expanded.add(key)
        self.tree.clear()
        self._nodes = {}
        hidden = data.get("settings", {}).get("hidden_regions", {})

        def insert(parent, key, caption, muted=False):
            node = QTreeWidgetItem(parent, [caption])
            node.setData(0, NODE, key)
            if muted:
                node.setForeground(0, QColor("#657789"))
            role, kind, identifier = key
            pane = self.panes[role]
            current = {"material": pane.material_id, "frame": pane.frame_id, "face": pane.face_id}
            node.setExpanded(parent is self.tree or key in expanded or
                             (identifier and kind in current and identifier == current[kind]))
            self._nodes[key] = node
            return node

        for role in ROLES:
            root = insert(self.tree, (role, "role", role), "Spurenmaterial" if role == "trace" else "Referenzmaterial")
            for material in data.get("materials", {}).values():
                if material["role"] != role:
                    continue
                media = insert(root, (role, "material", material["id"]), material["name"])
                for frame in data["frames"].values():
                    if frame["material_id"] != material["id"]:
                        continue
                    image = insert(media, (role, "frame", frame["id"]), self.frame_position(frame))
                    faces = [face for face in data["faces"].values() if face["frame_id"] == frame["id"]]
                    for index, face in enumerate([None, *faces]):
                        face_id = face["id"] if face else None
                        parent = image if face is None else insert(image, (role, "face", face_id), f"Gesicht {index}")
                        for definition in data["catalog"]["regions"]:
                            region = active_region(data, frame["id"], definition["id"], face_id)
                            if region is not None:
                                logical = region_identity(data, region)
                                node = insert(parent, (role, "region", logical),
                                              region.get("name") or definition["label"], bool(hidden.get(logical)))
                                node.setData(0, NODE + 1, region["id"])
                            elif self.panes[role].frame_id == frame["id"] and self.panes[role].face_id == face_id:
                                node = insert(parent, (role, "undetermined", f"{frame['id']}:{face_id}:{definition['id']}"),
                                              definition["label"] + " · unbestimmt", True)
                                node.setData(0, NODE + 2, (frame["id"], face_id, definition["id"]))
        self.mark_tree(self._tree_key)

    def mark_tree(self, key, *, remember=False):
        self._tree_key = key
        node = getattr(self, "_nodes", {}).get(key)
        if node is not None:
            self.tree.setCurrentItem(node)
            parent = node.parent()
            while parent:
                parent.setExpanded(True)
                parent = parent.parent()
            if remember and self.case:
                settings = deepcopy(self.case.data["settings"])
                settings["selected_node"] = list(key)
                region = self.panes[key[0]].region.currentData()
                settings.setdefault("selected_regions", {})[key[0]] = region
                self.case.update_case(settings=settings, action="selection")

    def tree_clicked(self, item, _column=0):
        if not self.case:
            return
        key = item.data(0, NODE)
        role, kind, identifier = key
        pane, data = self.panes[role], self.case.data
        region = data["regions"].get(item.data(0, NODE + 1))
        unresolved = item.data(0, NODE + 2)
        face = data["faces"].get(identifier) if kind == "face" else None
        frame = identifier if kind == "frame" else (unresolved[0] if unresolved else (region or face or {}).get("frame_id"))
        material = identifier if kind == "material" else data["frames"].get(frame, {}).get("material_id")
        if self.editing and role != self.edit_role:
            self.leave_detail()
            self.edit_role = role
        with QSignalBlocker(pane.source):
            if material and material != pane.material_id:
                pane.source.setCurrentIndex(pane.source.findData(material))
                self.change_material(pane, material, frame_id=frame)
            elif frame and frame != pane.frame_id:
                self.change_frame(pane, frame)
        if face:
            self.select_face(pane, face["id"])
        if region:
            if region.get("face_id") and pane.face_id != region["face_id"]:
                self.select_face(pane, region["face_id"])
            pane.region.setCurrentIndex(pane.region.findData(region["region_id"]))
            self.prepare_region_changed(pane)
        elif unresolved:
            if unresolved[1] and pane.face_id != unresolved[1]:
                self.select_face(pane, unresolved[1])
            pane.region.setCurrentIndex(pane.region.findData(unresolved[2]))
            self.prepare_region_changed(pane)
        self.mark_tree(key, remember=True)
        self.update_edit_geometry(pane)

    def tree_menu(self, point):
        item = self.tree.itemAt(point)
        if item is None or not self.case:
            return
        role, kind, key = item.data(0, NODE)
        self.tree_clicked(item)
        menu = QMenu(self)
        pane = self.panes[role]
        if kind == "region":
            menu.addAction("Umbenennen…", lambda: self.rename_region(pane))
            menu.addAction("Sichtbarkeit wechseln", lambda: self.toggle_region_visibility(key))
            menu.addAction("Entfernen", lambda: self.revise_region(pane, deleted=True))
        elif kind == "undetermined":
            menu.addAction("Manuell festlegen…", lambda: self.start_rectangle(pane, "region"))
        else:
            menu.addAction("Dateien hinzufügen…", lambda: self.select_files(role))
        menu.exec(self.tree.viewport().mapToGlobal(point))

    def rename_region(self, pane):
        row = self.case.data["regions"].get(pane.versions.currentData())
        if row:
            name, ok = QInputDialog.getText(self, "Region umbenennen", "Bezeichnung",
                                           text=row.get("name") or self.region(row["region_id"])["label"])
            if ok and name.strip():
                self.revise_region(pane, name=name.strip())

    def toggle_region_visibility(self, identifier):
        settings = deepcopy(self.case.data["settings"])
        hidden = settings.setdefault("hidden_regions", {})
        hidden[identifier] = not hidden.get(identifier)
        self.case.update_case(settings=settings, action="tree_visibility")
        self.refresh_tree()
        for pane in self.panes.values():
            self.render_material(pane)

    def set_editing(self, enabled):
        self.editing = bool(enabled and self.case)
        with QSignalBlocker(self.edit_toggle):
            self.edit_toggle.setChecked(self.editing)
        if not self.editing:
            self.leave_detail()
            for pane in self.panes.values():
                pane.draw_action = None
                pane.viewer.edit(None)
        else:
            self.update_edit_geometry(self.panes[self.edit_role])

    def update_edit_geometry(self, pane):
        if not self.editing or self.edit_role != pane.role:
            return
        row = self.case.data["regions"].get(pane.versions.currentData())
        geometry = (row.get("quad") or row.get("rect")) if row and not row.get("deleted") else None
        if pane.viewer._start is None and pane.viewer._mode not in {"polygon", "alignment"}:
            pane.viewer.edit("workspace", geometry)
        if geometry:
            self.show_detail(pane, geometry if row.get("quad") else [list(p.toTuple()) for p in pane.viewer.geometry_points(geometry)])

    def leave_detail(self, *, redraw=True):
        if self.loupe_role is None:
            return
        original = self.loupe_role
        self.loupe_role = None
        self._detail_serial += 1
        pane = self.panes[original]
        pane.heading.setText("Spurenmaterial" if original == "trace" else "Referenzmaterial")
        pane.source.setEnabled(True)
        pane.frames.setEnabled(True)
        pane.video_panel.setEnabled(True)
        pane.viewer._fit = True
        if redraw and pane.detail_picture:
            image, affine, dimensions, overlays = pane.detail_picture
            pane.viewer.set_picture(image, affine, dimensions, **overlays)
            if pane.detail_return:
                pane.viewer.apply_bookmark(pane.detail_return)
        pane.detail_picture = None
        if redraw and self.case:
            self.render_material(pane)

    def show_detail(self, pane, geometry):
        if not self.editing or self.edit_role != pane.role or not pane.frame_id:
            return
        frame = self.case.data["frames"].get(pane.frame_id)
        if not frame:
            return
        if geometry is None:
            row = self.case.data["regions"].get(pane.versions.currentData())
            if not row or not row.get("rect"):
                self.leave_detail()
                return
            geometry = row.get("quad") or [list(p.toTuple()) for p in pane.viewer.geometry_points(row["rect"])]
        height = dist(geometry[0], geometry[3])
        width = dist(geometry[0], geometry[1])
        if min(width, height) < 2:
            return
        opposite = "reference" if pane.role == "trace" else "trace"
        other = self.panes[opposite]
        if self.loupe_role != opposite:
            other.detail_return = other.viewer.bookmark()
            other.detail_picture = other.viewer.presentation
            other.source.setEnabled(False)
            other.frames.setEnabled(False)
            other.video_panel.setEnabled(False)
        self.loupe_role = opposite
        other.viewer.edit(None)
        region = self.region(pane.region.currentData())
        source_role = "Spurenmaterial" if pane.role == "trace" else "Referenzmaterial"
        other.heading.setText(f"Detailansicht aus {source_role} – {region['label'] if region else 'Auswahl'}")
        self._detail_serial += 1
        serial = self._detail_serial
        adjustments = {**pane.adjustments, "rotation": 0, "mirror": False}

        def install(image):
            if self.loupe_role == opposite and self._detail_serial == serial:
                other.viewer._fit = True
                other.viewer.set_picture(image)
        self.run_job(render_crop_picture, (self.path(frame["asset_id"]), adjustments, geometry),
                     done=install, key=("detail", opposite))

    def select_alignment(self, pane):
        if pane.face_id:
            self.edit_role = pane.role
            self.set_editing(True)
            pane.viewer.edit("alignment")
            self.message("Klicken Sie auf beide Augenmitten und das Kinn. Ohne Kinnpunkt mit Enter abschliessen.")

    def save_alignment(self, pane, points):
        if not self.case or not pane.face_id:
            return
        face = self.case.data["faces"][pane.face_id]
        alignment = {"eyes": points[:2], "method": "manual"}
        if len(points) > 2:
            alignment["chin"] = points[2]
        angle = eye_angle(alignment)
        if angle is None:
            self.message("Die Augenpositionen erlauben keine Ausrichtung.")
            return
        pane.native_token += 1
        self.case.put("faces", {**face, "alignment": alignment}, "alignment_points")
        pane.sliders["rotation"].setValue(round(-angle if pane.adjustments.get("mirror") else angle))
        self.commit_view(pane)
